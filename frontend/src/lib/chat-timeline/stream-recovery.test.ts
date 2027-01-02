import { describe, expect, it } from "vitest";
import { activeRun, createTimelineStore, MAX_RUN_TOKENS, type TimelineAction } from "./index";

const SESSION = "s";
const RUN = "r";
const text = (from: number, to: number) => Array.from({ length: Math.max(0, to - from + 1) }, (_, i) => `${from + i},`).join("");

function harness() {
  const store = createTimelineStore();
  const token = (seq: number, epoch = "e", content = `${seq},`) => store.dispatch({ type: "streamToken", sessionId: SESSION, runId: RUN, epoch, seq, content });
  const snapshot = (seq: number, content = text(1, seq), epoch = "e", running = true) => store.dispatch({ type: "applyStreamSnapshot", sessionId: SESSION, runId: RUN, running, snapshot: { stream_epoch: epoch, session_seq: seq, response_content: content } });
  const run = () => activeRun(store.getState(), SESSION);
  return { store, token, snapshot, run };
}

/** Every interleaving of `a` into `b` that keeps the relative order of each list. */
function interleavings<T>(a: T[], b: T[]): T[][] {
  if (!a.length) return [b];
  if (!b.length) return [a];
  return [
    ...interleavings(a.slice(1), b).map((rest) => [a[0], ...rest]),
    ...interleavings(a, b.slice(1)).map((rest) => [b[0], ...rest]),
  ];
}

describe("running-body model (base + tokens)", () => {
  it("1: a snapshot inside an applied token range neither drops nor duplicates text", () => {
    const { token, snapshot, run } = harness();
    for (let i = 1; i <= 10; i++) token(i);
    snapshot(6);
    expect(run()?.content).toBe(text(1, 10));
    expect(run()?.baseSeq).toBe(6);
    expect(run()?.tokens.map((t) => t.seq)).toEqual([7, 8, 9, 10]);
  });

  it("2: tokens already covered by an earlier snapshot are discarded", () => {
    const { token, snapshot, run } = harness();
    snapshot(6);
    for (const seq of [4, 5, 6, 7, 8]) token(seq);
    expect(run()?.content).toBe(text(1, 8));
  });

  it("3: a previous round's snapshot cannot leak into the next round", () => {
    const { store, token, snapshot, run } = harness();
    for (let i = 1; i <= 5; i++) token(i);
    store.dispatch({ type: "startRun", sessionId: SESSION, runId: RUN, epoch: "e", seq: 6 });
    token(7); token(8);
    snapshot(5);
    expect(run()?.content).toBe("7,8,");
  });

  it("4: a gap is filled from the snapshot and later tokens follow it", () => {
    const { token, snapshot, run } = harness();
    for (const seq of [8, 9, 10]) token(seq);
    snapshot(9, "SNAPSHOT-1..9|");
    expect(run()?.content).toBe("SNAPSHOT-1..9|10,");
  });

  it("5: two snapshots and the token stream converge in every arrival order", () => {
    const tokens: TimelineAction[] = Array.from({ length: 12 }, (_, i) => ({ type: "streamToken", sessionId: SESSION, runId: RUN, epoch: "e", seq: i + 1, content: `${i + 1},` }));
    const snap = (seq: number): TimelineAction => ({ type: "applyStreamSnapshot", sessionId: SESSION, runId: RUN, running: true, snapshot: { stream_epoch: "e", session_seq: seq, response_content: text(1, seq) } });
    const snapshotOrders = [[snap(5), snap(9)], [snap(9), snap(5)]];
    const results = new Set<string>();
    let patterns = 0;
    for (const snapshots of snapshotOrders) {
      for (const order of interleavings(snapshots, tokens)) {
        const store = createTimelineStore();
        order.forEach((action) => store.dispatch(action));
        results.add(activeRun(store.getState(), SESSION)?.content ?? "<none>");
        patterns++;
      }
    }
    // C(14, 2) = 91 interleavings for each of the two snapshot orders.
    expect(patterns).toBe(182);
    expect([...results]).toEqual([text(1, 12)]);
  });

  it("6: a snapshot from another epoch is ignored and an epoch change keeps the visible text", () => {
    const { token, snapshot, run } = harness();
    for (let i = 1; i <= 4; i++) token(i);
    snapshot(3, "OTHER-EPOCH", "other");
    expect(run()?.content).toBe(text(1, 4));
    // Server restart: sequence numbers restart in a new epoch.
    token(1, "e2", "a,"); token(2, "e2", "b,");
    expect(run()?.content).toBe(`${text(1, 4)}a,b,`);
    expect(run()?.epoch).toBe("e2");
    token(2, "e2", "b,");
    expect(run()?.content).toBe(`${text(1, 4)}a,b,`);
    // The old epoch's snapshot no longer applies.
    snapshot(9, "OLD", "e");
    expect(run()?.content).toBe(`${text(1, 4)}a,b,`);
  });

  it("7: a finished run is not revived by a late running status, snapshot or token", () => {
    const { store, token, snapshot, run } = harness();
    for (let i = 1; i <= 3; i++) token(i);
    store.dispatch({ type: "clearRun", sessionId: SESSION }); // stream_end
    expect(run()).toBeUndefined();
    snapshot(3);
    token(4);
    store.dispatch({ type: "streamToolResult", sessionId: SESSION, runId: RUN, result: { tool_name: "x" } as never });
    expect(run()).toBeUndefined();
    expect(store.getState().runs).toEqual({});
    // REST completion with an explicit id is recorded too.
    store.dispatch({ type: "streamToken", sessionId: SESSION, runId: "r2", epoch: "e", seq: 10, content: "x" });
    store.dispatch({ type: "clearRun", sessionId: SESSION, runId: "r2" });
    store.dispatch({ type: "applyStreamSnapshot", sessionId: SESSION, runId: "r2", running: true, snapshot: { stream_epoch: "e", session_seq: 10, response_content: "x" } });
    expect(run()).toBeUndefined();
  });

  it("8: opening a session mid-run starts from the snapshot and continues with live tokens", () => {
    const { store, token, snapshot, run } = harness();
    // Not running: a snapshot alone must not create a run.
    snapshot(4, text(1, 4), "e", false);
    expect(run()).toBeUndefined();
    snapshot(4);
    expect(run()?.content).toBe(text(1, 4));
    expect(store.getState().activeRuns[SESSION]).toBe(JSON.stringify([SESSION, RUN]));
    for (const seq of [3, 4, 5, 6]) token(seq);
    expect(run()?.content).toBe(text(1, 6));
  });

  it("9: a long answer keeps the full text while the token list stays bounded", () => {
    const { token, snapshot, run } = harness();
    const total = MAX_RUN_TOKENS * 3 + 17;
    let maxTokens = 0;
    for (let i = 1; i <= total; i++) {
      token(i);
      maxTokens = Math.max(maxTokens, run()?.tokens.length ?? 0);
    }
    expect(maxTokens).toBeLessThanOrEqual(MAX_RUN_TOKENS);
    expect(run()?.content).toBe(text(1, total));
    expect(run()?.baseContent + (run()?.tokens.map((t) => t.content).join("") ?? "")).toBe(run()?.content);
    // A snapshot older than the folded base is ignored; a newer one still merges.
    snapshot(10, "STALE");
    expect(run()?.content).toBe(text(1, total));
    snapshot(total - 3);
    token(total - 1);
    token(total + 1);
    expect(run()?.content).toBe(text(1, total + 1));
  });

  it("appends legacy tokens without a sequence number at the end", () => {
    const { store, token, run } = harness();
    token(1); token(2);
    store.dispatch({ type: "streamToken", sessionId: SESSION, runId: RUN, content: "legacy," });
    expect(run()?.content).toBe("1,2,legacy,");
    expect(run()?.baseSeq).toBe(0);
  });

  it("a live stream_start begins a new round even for a run id recorded as finished", () => {
    const { store, token, run } = harness();
    token(1);
    store.dispatch({ type: "clearRun", sessionId: SESSION });
    store.dispatch({ type: "startRun", sessionId: SESSION, runId: RUN, epoch: "e", seq: 5 });
    token(6);
    expect(run()?.content).toBe("6,");
  });
});
