import { describe, expect, it, vi } from "vitest";
import type { ConversationMessage } from "@/lib/chat-api";
import { activeRun, countTimelineIndexBuilds, createTimelineStore } from "./index";
import * as timestamps from "@/lib/server-timestamp";

const message = (id: string, role: ConversationMessage["role"], createdAt: string, metadata: ConversationMessage["metadata"] = {}): ConversationMessage => ({
  id, role, session_id: "s", content: id, created_at: createdAt, metadata,
  branch_index: 0, is_active_branch: true,
});
const serverTime = "2026-11-11T00:00:00.000Z";

describe("timeline store", () => {
  it("publishes a local row synchronously and preserves its key through session binding and hydration", () => {
    const store = createTimelineStore();
    const subscriber = vi.fn();
    store.subscribe(subscriber);
    const local = { ...message("temp-user", "user", "2099-01-01T00:00:00Z", { client_message_id: "c" }), session_id: "temporary" };
    store.dispatch({ type: "localSend", message: local });
    expect(subscriber).toHaveBeenCalledOnce();
    const key = store.getState().rows[0].key;
    store.dispatch({ type: "rebindSession", fromSessionId: "temporary", toSessionId: "s" });
    for (const type of ["applyDelta", "applySnapshot", "applyOlderPage"] as const) {
      store.dispatch({ type, sessionId: "s", messages: [message("server", "user", serverTime, { client_message_id: "c" })] });
      expect(store.getState().rows).toHaveLength(1);
      expect(store.getState().rows[0]).toMatchObject({ key, confirmed: true, message: { id: "server", created_at: serverTime } });
    }
    store.dispatch({ type: "branchSwitch", sessionId: "s", messages: [message("server", "user", serverTime, { client_message_id: "c" })] });
    expect(store.getState().rows[0].key).toBe(key);
  });

  it("anchors pending rows independently of the device clock and follows a moved anchor", () => {
    const run = (clock: string) => {
      const store = createTimelineStore();
      store.dispatch({ type: "applySnapshot", sessionId: "s", messages: [message("a", "assistant", "2026-11-11T00:01:00Z")] });
      store.dispatch({ type: "localSend", message: message("temp-user", "user", clock, { client_message_id: "c" }) });
      store.dispatch({ type: "sendRejected", sessionId: "s", clientMessageId: "c" });
      store.dispatch({ type: "localMessage", message: message("temp-answer", "assistant", clock, { agent_run_id: "r" }) });
      store.dispatch({ type: "applyDelta", sessionId: "s", messages: [message("b", "assistant", "2026-11-11T00:03:00Z")] });
      expect(store.getState().rows.map((row) => row.message.id)).toEqual(["a", "temp-user", "temp-answer", "b"]);
      store.dispatch({ type: "applyEvent", message: message("user", "user", "2026-11-11T00:04:00Z", { client_message_id: "c" }) });
      return store.getState().rows.map((row) => row.message.id);
    };
    expect(run("2026-11-11T00:10:00Z")).toEqual(["a", "b", "user", "temp-answer"]);
    expect(run("2026-11-10T23:50:00Z")).toEqual(["a", "b", "user", "temp-answer"]);
  });

  it("sorts server pages identically in either arrival order and keeps distinct assistant messages", () => {
    const a = message("a", "assistant", serverTime, { agent_run_id: "r" });
    const b = message("b", "assistant", serverTime, { agent_run_id: "r" });
    const orders = [[a, b], [b, a]].map((items) => {
      const store = createTimelineStore();
      items.forEach((item) => store.dispatch({ type: "applyEvent", message: item }));
      return store.getState().rows.map((row) => [row.key, row.message.id]);
    });
    expect(orders[0]).toEqual(orders[1]);
    expect(orders[0]).toEqual([["assistant:a", "a"], ["assistant:b", "b"]]);
  });

  it("does not turn a known accepted send into a failure when a later request fails", () => {
    const store = createTimelineStore();
    store.dispatch({ type: "localSend", message: message("temp-user", "user", serverTime, { client_message_id: "c" }) });
    store.dispatch({ type: "sendAccepted", sessionId: "s", clientMessageId: "c" });
    store.dispatch({ type: "sendRejected", sessionId: "s", clientMessageId: "c" });
    expect(store.getState().rows[0].sendStatus).toBe("accepted");
  });

  it("keeps a pre-saved first row retryable until dispatch itself is accepted", () => {
    const store = createTimelineStore();
    store.dispatch({ type: "localSend", message: message("temp-user", "user", serverTime, { client_message_id: "c" }) });
    store.dispatch({ type: "dispatchPending", sessionId: "s", clientMessageId: "c" });
    store.dispatch({ type: "applyEvent", message: message("server-user", "user", serverTime, { client_message_id: "c" }) });
    store.dispatch({ type: "sendAccepted", sessionId: "s", clientMessageId: "c" });
    store.dispatch({ type: "sendRejected", sessionId: "s", clientMessageId: "c" });
    expect(store.getState().rows[0]).toMatchObject({ confirmed: true, sendStatus: "rejected" });
    store.dispatch({ type: "sendRetry", sessionId: "s", clientMessageId: "c" });
    store.dispatch({ type: "dispatchAccepted", sessionId: "s", clientMessageId: "c" });
    expect(store.getState().rows[0]).toMatchObject({ confirmed: true, sendStatus: "accepted" });
  });

  it("keeps streamed content per session and applies tokens in order", () => {
    const store = createTimelineStore();
    store.dispatch({ type: "startRun", sessionId: "s", runId: "r" });
    store.dispatch({ type: "streamToken", sessionId: "s", runId: "r", content: "A" });
    store.dispatch({ type: "streamToken", sessionId: "s", runId: "r", content: "B" });
    store.dispatch({ type: "startRun", sessionId: "other", runId: "r" });
    store.dispatch({ type: "clearRun", sessionId: "other" });
    expect(activeRun(store.getState(), "s")?.content).toBe("AB");
    expect(activeRun(store.getState(), "other")).toBeUndefined();
  });

  it("replaces the snapshot and removes inactive delta rows without removing local sends", () => {
    const store = createTimelineStore();
    const a = message("a", "assistant", serverTime);
    const b = message("b", "assistant", serverTime);
    store.dispatch({ type: "applySnapshot", sessionId: "s", messages: [a, b] });
    store.dispatch({ type: "localSend", message: message("temp-u", "user", serverTime, { client_message_id: "c" }) });
    store.dispatch({ type: "applySnapshot", sessionId: "s", messages: [b] });
    expect(store.getState().rows.map((row) => row.message.id)).toEqual(["b", "temp-u"]);
    store.dispatch({ type: "applyDelta", sessionId: "s", messages: [{ ...b, is_active_branch: false }] });
    expect(store.getState().rows.map((row) => row.message.id)).toEqual(["temp-u"]);
  });

  it("preserves rows confirmed after a snapshot started", () => {
    const store = createTimelineStore();
    store.dispatch({ type: "localMessage", message: message("temp-a", "assistant", serverTime, { agent_run_id: "r" }) });
    const startedAtRevision = store.getState().revision;
    store.dispatch({ type: "applyEvent", message: message("a", "assistant", serverTime, { agent_run_id: "r" }) });
    store.dispatch({ type: "applySnapshot", sessionId: "s", messages: [], startedAtRevision });
    expect(store.getState().rows.map((row) => row.message.id)).toEqual(["a"]);
  });

  it("removes a previously confirmed user row absent from a later snapshot", () => {
    const store = createTimelineStore();
    store.dispatch({ type: "localSend", message: message("temp-u", "user", serverTime, { client_message_id: "c" }) });
    store.dispatch({ type: "applyEvent", message: message("u", "user", serverTime, { client_message_id: "c" }) });
    const startedAtRevision = store.getState().revision;
    store.dispatch({ type: "applySnapshot", sessionId: "s", messages: [], startedAtRevision });
    expect(store.getState().rows).toEqual([]);
  });
});

it("parses timezone-free server times as UTC before ordering", () => {
  const store = createTimelineStore();
  store.dispatch({ type: "applyDelta", sessionId: "s", messages: [message("later", "assistant", "2026-11-11T05:29:00Z"), message("earlier", "assistant", "2026-11-11T05:28:21.240000")] });
  expect(store.getState().rows.map((row) => row.message.id)).toEqual(["earlier", "later"]);
  expect(store.getState().rows[0].timestampMs).toBe(Date.parse("2026-11-11T05:28:21.240Z"));
});

it("drops unmatched local greetings in a full snapshot but keeps sends in progress", () => {
  const store = createTimelineStore();
  store.dispatch({ type: "localMessage", message: message("group-init-1", "assistant", serverTime), replaceOnSnapshot: true });
  store.dispatch({ type: "localSend", message: message("temp-u", "user", serverTime, { client_message_id: "c" }) });
  store.dispatch({ type: "applySnapshot", sessionId: "s", messages: [message("greeting", "assistant", serverTime)] });
  expect(store.getState().rows.map((row) => row.message.id)).toEqual(["greeting", "temp-u"]);
});

it("clears a rejected status immediately when a local resend begins", () => {
  const store = createTimelineStore();
  const local = message("temp-u", "user", serverTime, { client_message_id: "c" });
  store.dispatch({ type: "localSend", message: local });
  store.dispatch({ type: "sendRejected", sessionId: "s", clientMessageId: "c" });
  store.dispatch({ type: "localSend", message: local });
  expect(store.getState().rows[0].sendStatus).toBe("sending");
});

it("parses only the changed rows when applying a delta to differently sized histories", () => {
  const parse = vi.spyOn(timestamps, "parseServerTimestamp");
  const count = (size: number) => {
    const store = createTimelineStore();
    const initial = Array.from({ length: size }, (_, i) => message(`id-${i}`, "assistant", new Date(Date.UTC(2026, 10, 11, 0, 0, i)).toISOString()));
    store.dispatch({ type: "applySnapshot", sessionId: "s", messages: initial });
    parse.mockClear();
    store.dispatch({ type: "applyDelta", sessionId: "s", messages: initial.slice(0, 200).map((row) => ({ ...row, content: "updated" })) });
    expect(store.getState().rows).toHaveLength(size);
    return parse.mock.calls.length;
  };
  const small = count(500);
  const large = count(5000);
  expect(small).toBe(200);
  expect(large).toBe(200);
  parse.mockRestore();
});

it("builds the matching index once per 200-row delta regardless of history size", () => {
  for (const size of [5_000, 50_000]) {
    const store = createTimelineStore();
    const initial = Array.from({ length: size }, (_, i) => message(`id-${i}`, "assistant", new Date(Date.UTC(2026, 10, 11, 0, 0, 0, i)).toISOString(), { agent_run_id: `r-${i}` }));
    store.dispatch({ type: "applySnapshot", sessionId: "s", messages: initial });
    const before = countTimelineIndexBuilds();
    store.dispatch({ type: "applyDelta", sessionId: "s", messages: [
      ...Array.from({ length: 100 }, (_, i) => ({ ...initial[Math.floor((i * size) / 100)], content: "updated" })),
      ...Array.from({ length: 100 }, (_, i) => message(`new-${i}`, "assistant", new Date(Date.UTC(2026, 10, 12, 0, 0, 0, i)).toISOString())),
    ] });
    expect(countTimelineIndexBuilds() - before).toBe(1);
    expect(store.getState().rows).toHaveLength(size + 100);
    expect(store.getState().rows.filter((row) => row.message.content === "updated")).toHaveLength(100);
  }
});

it("applies deltas in near-linear time instead of searching the history per row", () => {
  // History and delta grow 10x together. With one index per batch the cost is
  // O(n log n + k) (~12x); a per-row search over the history is O(n * k)
  // (~100x). 30x leaves room for sorting and timer noise.
  const build = (size: number, deltaSize: number) => {
    const store = createTimelineStore();
    const initial = Array.from({ length: size }, (_, i) => message(`id-${i}`, i % 2 ? "assistant" : "user", new Date(Date.UTC(2026, 10, 11, 0, 0, 0, i)).toISOString(), { client_message_id: `c-${i}`, agent_run_id: `r-${i}` }));
    store.dispatch({ type: "applySnapshot", sessionId: "s", messages: initial });
    // Half of the delta updates rows spread over the history, half is new.
    const half = deltaSize / 2;
    const delta = [
      ...Array.from({ length: half }, (_, i) => ({ ...initial[Math.floor((i * size) / half)], content: "updated" })),
      ...Array.from({ length: half }, (_, i) => message(`new-${i}`, "assistant", new Date(Date.UTC(2026, 10, 12, 0, 0, 0, i)).toISOString(), { agent_run_id: `new-r-${i}` })),
    ];
    return { store, delta };
  };
  const measure = (size: number, deltaSize: number) => {
    let best = Infinity;
    for (let attempt = 0; attempt < 3; attempt++) {
      const { store, delta } = build(size, deltaSize);
      const started = performance.now();
      store.dispatch({ type: "applyDelta", sessionId: "s", messages: delta });
      best = Math.min(best, performance.now() - started);
      expect(store.getState().rows).toHaveLength(size + deltaSize / 2);
    }
    return best;
  };
  measure(5_000, 200); // warm up the JIT before measuring
  const small = Math.max(measure(5_000, 200), 0.5);
  const large = measure(50_000, 2_000);
  expect(large / small).toBeLessThan(30);
}, 60_000);

it("keeps an unpersisted response through snapshots and matches its server id", () => {
  const store = createTimelineStore();
  store.dispatch({ type: "localMessage", message: message("server-response", "assistant", serverTime) });
  const key = store.getState().rows[0].key;
  store.dispatch({ type: "applySnapshot", sessionId: "s", messages: [] });
  expect(store.getState().rows).toHaveLength(1);
  store.dispatch({ type: "applyDelta", sessionId: "s", messages: [message("server-response", "assistant", serverTime)] });
  expect(store.getState().rows).toMatchObject([{ key, confirmed: true }]);
});

it("cleans abandoned dispatch tracking while retaining sends that are still pending", () => {
  const store = createTimelineStore();
  store.dispatch({ type: "trackDispatch", sessionId: "s", clientMessageId: "abandoned" });
  store.dispatch({ type: "localSend", message: message("temp-pending", "user", serverTime, { client_message_id: "pending" }) });
  store.dispatch({ type: "trackDispatch", sessionId: "s", clientMessageId: "pending" });
  store.dispatch({ type: "switchSession", sessionId: "other" });
  expect(Object.keys(store.getState().trackedDispatches)).toEqual([JSON.stringify(["s", "pending"])]);
});

it("does not carry text from a different run into the next run", () => {
  const store = createTimelineStore();
  store.dispatch({ type: "streamToken", sessionId: "s", runId: "r1", content: "old" });
  store.dispatch({ type: "streamToken", sessionId: "s", runId: "r2", content: "new" });
  expect(activeRun(store.getState(), "s")?.content).toBe("new");
});

it("discards other sessions on activation while keeping pending sends", () => {
  const store = createTimelineStore();
  store.dispatch({ type: "applyEvent", message: message("old", "assistant", serverTime) });
  store.dispatch({ type: "localSend", message: message("temp", "user", serverTime, { client_message_id: "pending" }) });
  store.dispatch({ type: "startRun", sessionId: "s", runId: "old-run" });
  store.dispatch({ type: "switchSession", sessionId: "other" });
  expect(store.getState().rows.map((row) => row.message.id)).toEqual(["temp"]);
  expect(activeRun(store.getState(), "s")).toBeUndefined();
});

it("keeps keys and order across all arrival orders of binding and server updates", () => {
  const permutations = <T,>(items: T[]): T[][] => items.length === 0 ? [[]] : items.flatMap((item, i) => permutations(items.filter((_, j) => i !== j)).map((tail) => [item, ...tail]));
  for (const order of permutations(["bind", "delta", "snapshot", "event"] as const)) {
    const store = createTimelineStore();
    let sessionId = "temporary";
    const local = { ...message("temp-u", "user", serverTime, { client_message_id: "c" }), session_id: sessionId };
    store.dispatch({ type: "localSend", message: local });
    const key = store.getState().rows[0].key;
    for (const step of order) {
      const user = { ...message("u", "user", "2026-11-11T05:28:21Z", { client_message_id: "c" }), session_id: sessionId };
      const answer = { ...message("a", "assistant", "2026-11-11T05:28:22Z"), session_id: sessionId };
      if (step === "bind") {
        store.dispatch({ type: "rebindSession", fromSessionId: sessionId, toSessionId: "s" });
        sessionId = "s";
      } else if (step === "event") store.dispatch({ type: "applyEvent", message: user });
      else store.dispatch({ type: step === "delta" ? "applyDelta" : "applySnapshot", sessionId, messages: [user, answer] });
      expect(store.getState().rows.find((row) => row.key === key)?.message.content).toBeDefined();
    }
    expect(store.getState().rows.map((row) => [row.key, row.message.id])).toEqual([[key, "u"], ["assistant:a", "a"]]);
  }
});
