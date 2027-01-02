import { expect, test, type WebSocketRoute } from "@playwright/test";
import { addAuthCookie, mockAuthenticatedApis } from "./support/auth";

const sessionId = "session-e2e";
const runId = "slow-network-run";
const epoch = "slow-network-epoch";

test("全APIが遅い新規チャットでも送信行を応答完了まで同じノードで保つ", async ({ page }) => {
  test.setTimeout(90_000);
  const sockets: WebSocketRoute[] = [];
  let dispatchId = "";
  let dispatchedSession = "";
  await addAuthCookie(page);
  await mockAuthenticatedApis(page);
  await page.route("**/api/python-proxy/characters", (route) => route.fulfill({ json: { characters: ["aoi"], current: "aoi" } }));
  await page.routeWebSocket(/\/ws(?:\?|$)/, (socket) => {
    sockets.push(socket);
    const id = new URL(socket.url()).searchParams.get("session_id");
    socket.send(JSON.stringify({ type: "stream_resume", session_id: id, stream_epoch: epoch,
      session_seq: 0, status: "fresh", replayed: 0 }));
  });
  await page.route("**/api/python-proxy/llm/new-chat-defaults", (route) => route.fulfill({ json: {
    last_used_main: { provider: "mock", model: "mock-model" }, effective_main: { provider: "mock", model: "mock-model" },
  } }));
  await page.route("**/api/python-proxy/llm/session-settings*", (route) => route.fulfill({ json: {
    settings: { main_route: { provider: "mock", model: "mock-model" } }, effective_main: { provider: "mock", model: "mock-model" },
  } }));
  await page.route("**/api/conversations", (route) => {
    if (route.request().method() !== "POST") return route.fulfill({ json: { conversations: [], total: 0 } });
    const body = route.request().postDataJSON();
    return route.fulfill({ json: { session: { id: body.client_session_id ?? "slow-new-session", character_name: "aoi", title: "遅延テスト", is_active: true, message_count: 0 } } });
  });
  await page.route("**/api/conversations/*/resume**", (route) => route.fulfill({ json: {
    session: { id: new URL(route.request().url()).pathname.split("/")[3], character_name: "aoi", is_active: true }, messages: [],
  } }));
  await page.route("**/api/conversations/*/messages**", (route) => route.fulfill({ json: { messages: [] } }));
  await page.route("**/api/python-proxy/conversations/*/dispatch", (route) => {
    dispatchId = route.request().postDataJSON().client_message_id;
    dispatchedSession = new URL(route.request().url()).pathname.split("/")[4];
    return route.fulfill({ json: { success: true, queued: false, session_id: dispatchedSession, agent_run_id: runId } });
  });
  // Register last so every API route, including the shared mocks, is delayed.
  await page.route("**/api/**", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 1_500));
    await route.fallback();
  });
  const authStatus = page.waitForResponse((response) => response.url().includes("/api/auth/status") && response.request().method() === "GET");
  await page.goto("/chat");
  await authStatus;
  await page.waitForTimeout(50);
  const input = page.getByRole("textbox", { name: "メッセージ入力", exact: true });
  await expect(input).toBeVisible({ timeout: 30_000 });
  await input.fill("遅延中も残る送信行");
  await page.evaluate(() => {
    const observation: { element: Element | null; removed: boolean; loading: boolean } = { element: null, removed: false, loading: false };
    (window as unknown as { slowObservation: typeof observation }).slowObservation = observation;
    new MutationObserver((records) => {
      for (const record of records) {
        for (const node of Array.from(record.addedNodes)) {
          if (!(node instanceof Element) || observation.element) continue;
          const candidates = [node, ...node.querySelectorAll('[data-chat-message-own="true"]')];
          observation.element = candidates.find((candidate) => candidate.matches('[data-chat-message-own="true"]') && candidate.textContent?.includes("遅延中も残る送信行")) ?? null;
        }
        for (const node of Array.from(record.removedNodes)) {
          if (observation.element && (node === observation.element || node.contains(observation.element))) observation.removed = true;
        }
      }
      if (document.body.textContent?.includes("メッセージを読み込み中...")) observation.loading = true;
    }).observe(document.body, { subtree: true, childList: true, characterData: true });
  });
  await input.press("Enter");
  const row = page.locator('[data-chat-message-own="true"]').filter({ hasText: "遅延中も残る送信行" });
  await expect(row).toBeVisible({ timeout: 1_000 });
  await expect.poll(() => dispatchId, { timeout: 30_000 }).not.toBe("");
  await expect.poll(() => sockets.length, { timeout: 15_000 }).toBeGreaterThan(0);
  const send = (seq: number, type: string, extra: object = {}) => sockets.at(-1)!.send(JSON.stringify({
    type, session_id: dispatchedSession, agent_run_id: runId, client_message_id: dispatchId,
    stream_epoch: epoch, session_seq: seq, event_id: `slow-new-${seq}`, ...extra,
  }));
  send(1, "conversation_persisted", { role: "user", message_id: "slow-new-user", created_at: "2026-11-11T00:00:00Z" });
  send(2, "stream_start");
  send(3, "stream_token", { content: "遅延完了の応答" });
  send(4, "stream_end", { content: "遅延完了の応答", message_id: "slow-new-answer" });
  await expect(page.getByText("遅延完了の応答", { exact: false }).first()).toBeVisible({ timeout: 15_000 });
  expect(await page.evaluate(() => {
    const observed = (window as unknown as { slowObservation: { element: Element | null; removed: boolean; loading: boolean } }).slowObservation;
    return { removed: observed.removed, loading: observed.loading, connected: observed.element?.isConnected ?? false };
  })).toEqual({ removed: false, loading: false, connected: true });
});

for (const mode of ["replayed", "reset"] as const) {
  test(`切断後 ${mode} で本文を欠落・重複なく復元する`, async ({ page }) => {
    const sockets: WebSocketRoute[] = [];
    let clientId = "";
    let recoveryStarted = false;
    let releaseStatus!: () => void;
    const statusGate = new Promise<void>((resolve) => { releaseStatus = resolve; });
    await addAuthCookie(page);
    await mockAuthenticatedApis(page);
    await page.routeWebSocket(/\/ws(?:\?|$)/, (socket) => {
      sockets.push(socket);
      socket.send(JSON.stringify({ type: "stream_resume", session_id: sessionId, stream_epoch: epoch,
        session_seq: sockets.length === 1 ? 0 : 3,
        status: sockets.length === 1 ? "fresh" : mode, replayed: sockets.length > 1 && mode === "replayed" ? 1 : 0 }));
    });
    await page.route(`**/api/python-proxy/conversations/${sessionId}/dispatch`, async (route) => {
      clientId = route.request().postDataJSON().client_message_id;
      await route.fulfill({ json: { success: true, queued: false, session_id: sessionId, agent_run_id: runId } });
    });
    await page.route(`**/api/python-proxy/conversations/${sessionId}/generation/status*`, async (route) => {
      if (recoveryStarted && mode === "reset") await statusGate;
      await route.fulfill({ json: { session_id: sessionId, running: Boolean(clientId), status: clientId ? "generating" : "idle",
        agent_run_id: clientId ? runId : null,
        stream_snapshot: recoveryStarted ? { [runId]: { agent_run_id: runId, response_content: "前半中間", stream_epoch: epoch, session_seq: 3 } } : {} } });
    });
    await page.route("**/api/python-proxy/llm/session-settings*", (route) => route.fulfill({ json: {
      settings: { main_route: { provider: "mock", model: "mock-model" } }, effective_main: { provider: "mock", model: "mock-model" },
    } }));
    await page.goto(`/chat?s=${sessionId}`);
    await expect.poll(() => sockets.length).toBeGreaterThan(0);
    await page.getByRole("textbox", { name: "メッセージ入力", exact: true }).fill("再開の確認");
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expect.poll(() => clientId).not.toBe("");
    const send = (seq: number, type: string, content?: string) => sockets.at(-1)!.send(JSON.stringify({
      type, session_id: sessionId, agent_run_id: runId, client_message_id: clientId,
      stream_epoch: epoch, session_seq: seq, event_id: `slow-${seq}`, ...(content === undefined ? {} : { content }),
    }));
    try {
      send(1, "stream_start");
      send(2, "stream_token", "前半");
      await expect(page.getByText("前半", { exact: false }).first()).toBeVisible();
      recoveryStarted = true;
      sockets.at(-1)!.close();
      await expect.poll(() => sockets.length, { timeout: 15_000 }).toBeGreaterThan(1);
      if (mode === "replayed") send(3, "stream_token", "中間");
      send(4, "stream_token", "後半");
      if (mode === "reset") {
        // The live suffix must paint before the deliberately delayed status response.
        await expect(page.getByText("前半後半", { exact: false }).first()).toBeVisible();
        releaseStatus();
      }
      await expect(page.getByText("前半中間後半", { exact: false }).first()).toBeVisible({ timeout: 15_000 });
      send(5, "stream_end", "前半中間後半");
      await expect(page.getByText("前半中間後半", { exact: false }).first()).toBeVisible();
      await expect(page.getByText("前半中間後半後半", { exact: false })).toHaveCount(0);
    } finally {
      releaseStatus();
    }
  });
}

test("HTTP受付が20秒遅れてもWS受付済みの送信を失敗扱いしない", async ({ page }) => {
  test.setTimeout(60_000);
  const sockets: WebSocketRoute[] = [];
  const clientIds: string[] = [];
  await addAuthCookie(page);
  await mockAuthenticatedApis(page);
  await page.routeWebSocket(/\/ws(?:\?|$)/, (socket) => {
    sockets.push(socket);
    socket.send(JSON.stringify({ type: "stream_resume", session_id: sessionId, stream_epoch: epoch,
      session_seq: 0, status: "fresh", replayed: 0 }));
  });
  await page.route(`**/api/python-proxy/conversations/${sessionId}/dispatch`, async (route) => {
    clientIds.push(route.request().postDataJSON().client_message_id);
    await new Promise((resolve) => setTimeout(resolve, 21_000));
    await route.fulfill({ json: { success: true, queued: false, session_id: sessionId, agent_run_id: runId } }).catch(() => {});
  });
  await page.route("**/api/python-proxy/llm/session-settings*", (route) => route.fulfill({ json: {
    settings: { main_route: { provider: "mock", model: "mock-model" } }, effective_main: { provider: "mock", model: "mock-model" },
  } }));
  await page.goto(`/chat?s=${sessionId}`);
  await expect.poll(() => sockets.length).toBeGreaterThan(0);
  await page.evaluate(() => {
    const state = { failure: false };
    (window as unknown as { failureObservation: typeof state }).failureObservation = state;
    new MutationObserver(() => {
      if (/応答生成を開始できませんでした|送信できませんでした/.test(document.body.textContent ?? "")) state.failure = true;
    }).observe(document.body, { subtree: true, childList: true, characterData: true });
  });
  await page.getByRole("textbox", { name: "メッセージ入力", exact: true }).fill("遅い受付の確認");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await expect.poll(() => clientIds.length).toBeGreaterThan(0);
  const send = (seq: number, type: string, extra: object = {}) => sockets.at(-1)!.send(JSON.stringify({
    type, session_id: sessionId, agent_run_id: runId, client_message_id: clientIds[0],
    stream_epoch: epoch, session_seq: seq, event_id: `accept-${seq}`, ...extra,
  }));
  send(1, "conversation_persisted", { role: "user", message_id: "slow-user", created_at: "2026-11-11T00:00:00Z" });
  send(2, "ai_state", { state: "stream_started" });
  send(3, "stream_start");
  send(4, "stream_token", { content: "遅延中の応答" });
  send(5, "stream_end", { content: "遅延中の応答", message_id: "slow-answer" });
  await expect(page.getByText("遅延中の応答", { exact: false }).first()).toBeVisible();
  await page.waitForTimeout(21_000);
  expect(new Set(clientIds).size).toBe(1);
  expect(await page.evaluate(() => (window as unknown as { failureObservation: { failure: boolean } }).failureObservation.failure)).toBe(false);
});

test("端末時計が10分進んでも2往復の順序を再読込後まで保つ", async ({ page }) => {
  const sockets: WebSocketRoute[] = [];
  const requests: Array<{ client_message_id: string }> = [];
  const messages: Array<Record<string, unknown>> = [];
  await page.clock.setSystemTime(new Date(Date.now() + 600_000));
  await addAuthCookie(page);
  await mockAuthenticatedApis(page);
  await page.routeWebSocket(/\/ws(?:\?|$)/, (socket) => {
    sockets.push(socket);
    socket.send(JSON.stringify({ type: "stream_resume", session_id: sessionId, stream_epoch: epoch,
      session_seq: 0, status: "fresh", replayed: 0 }));
  });
  await page.route(`**/api/conversations/${sessionId}/messages*`, (route) => route.fulfill({ json: { messages } }));
  await page.route(`**/api/python-proxy/conversations/${sessionId}/dispatch`, (route) => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({ json: { success: true, queued: false, session_id: sessionId, agent_run_id: `run-${requests.length}` } });
  });
  await page.route("**/api/python-proxy/llm/session-settings*", (route) => route.fulfill({ json: {
    settings: { main_route: { provider: "mock", model: "mock-model" } }, effective_main: { provider: "mock", model: "mock-model" },
  } }));
  await page.goto(`/chat?s=${sessionId}`);
  await expect.poll(() => sockets.length).toBeGreaterThan(0);
  let sequence = 0;
  for (const turn of [1, 2]) {
    const input = page.getByRole("textbox", { name: "メッセージ入力", exact: true });
    await input.fill(`質問${turn}`);
    await page.getByRole("button", { name: "送信", exact: true }).click();
    await expect.poll(() => requests.length).toBe(turn);
    const clientId = requests[turn - 1].client_message_id;
    const currentRun = `run-${turn}`;
    const send = (type: string, extra: object = {}) => sockets.at(-1)!.send(JSON.stringify({
      type, session_id: sessionId, agent_run_id: currentRun, client_message_id: clientId,
      stream_epoch: epoch, session_seq: ++sequence, event_id: `ordered-${sequence}`, ...extra,
    }));
    const createdAt = `2026-11-11T00:00:0${turn * 2 - 1}Z`;
    const answerAt = `2026-11-11T00:00:0${turn * 2}`; // timezone-less server timestamp
    messages.push({ id: `user-${turn}`, session_id: sessionId, role: "user", content: `質問${turn}`,
      client_message_id: clientId, created_at: createdAt, metadata: {}, branch_index: 0, is_active_branch: true });
    send("conversation_persisted", { role: "user", message_id: `user-${turn}`, created_at: createdAt });
    send("stream_start");
    send("stream_token", { content: `回答${turn}` });
    messages.push({ id: `answer-${turn}`, session_id: sessionId, role: "assistant", content: `回答${turn}`,
      created_at: answerAt, metadata: { agent_run_id: currentRun }, branch_index: 0, is_active_branch: true });
    send("stream_end", { content: `回答${turn}`, message_id: `answer-${turn}` });
    await expect(page.getByText(`回答${turn}`, { exact: false }).first()).toBeVisible();
  }
  const displayed = async () => page.locator("[data-chat-message-id]").evaluateAll((rows) => rows.map((row) => row.textContent ?? "").filter((text) => /質問[12]|回答[12]/.test(text)).map((text) => text.match(/質問[12]|回答[12]/)?.[0]));
  await expect.poll(displayed).toEqual(["質問1", "回答1", "質問2", "回答2"]);
  await page.reload();
  await expect.poll(displayed).toEqual(["質問1", "回答1", "質問2", "回答2"]);
});

test("ストリームを伴わない完了（保存通知だけ）で停止ボタンと生成中が即座に消える", async ({ page }) => {
  // Production gemini / chat profile sequence (2026-11-11): no stream_* and no
  // terminal ai_state; the assistant conversation_persisted is the end signal.
  const sockets: WebSocketRoute[] = [];
  const requests: Array<{ client_message_id: string }> = [];
  const messages: Array<Record<string, unknown>> = [];
  let statusRequests = 0;
  await addAuthCookie(page);
  await mockAuthenticatedApis(page);
  await page.routeWebSocket(/\/ws(?:\?|$)/, (socket) => {
    sockets.push(socket);
    socket.send(JSON.stringify({ type: "stream_resume", session_id: sessionId, stream_epoch: epoch,
      session_seq: 0, status: "fresh", replayed: 0 }));
  });
  await page.route(`**/api/conversations/${sessionId}/messages*`, (route) => route.fulfill({ json: { messages } }));
  await page.route(`**/api/python-proxy/conversations/${sessionId}/generation/status`, (route) => {
    statusRequests += 1;
    return route.fallback();
  });
  await page.route(`**/api/python-proxy/conversations/${sessionId}/dispatch`, (route) => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({ json: { success: true, queued: false, session_id: sessionId, agent_run_id: runId } });
  });
  await page.route("**/api/python-proxy/llm/session-settings*", (route) => route.fulfill({ json: {
    settings: { main_route: { provider: "mock", model: "mock-model" } }, effective_main: { provider: "mock", model: "mock-model" },
  } }));
  await page.goto(`/chat?s=${sessionId}`);
  await expect.poll(() => sockets.length).toBeGreaterThan(0);
  await page.getByRole("textbox", { name: "メッセージ入力", exact: true }).fill("1+1は？一言で。");
  await page.getByRole("button", { name: "送信", exact: true }).click();
  await expect.poll(() => requests.length).toBe(1);
  const clientId = requests[0].client_message_id;
  const stop = page.getByRole("button", { name: "応答生成を停止" });
  await expect(stop).toBeVisible();
  statusRequests = 0; // page hydration may read the status once before the send
  let seq = 0;
  const send = (type: string, extra: object = {}) => sockets.at(-1)!.send(JSON.stringify({
    type, session_id: sessionId, stream_epoch: epoch, session_seq: ++seq, event_id: `nostream-${seq}`, ...extra,
  }));
  messages.push({ id: "nostream-user", session_id: sessionId, role: "user", content: "1+1は？一言で。",
    client_message_id: clientId, created_at: "2026-11-11T09:43:55Z", metadata: {}, branch_index: 0, is_active_branch: true });
  send("conversation_persisted", { role: "user", sender_type: "user", client_message_id: clientId, message_id: "nostream-user", created_at: "2026-11-11T09:43:55Z" });
  send("ai_state", { agent_run_id: runId, state: "queued" });
  send("new_message", { data: { type: "user", message: "1+1は？一言で。", session_id: sessionId } });
  send("conversation_persisted", { role: "user", client_message_id: clientId, message_id: "nostream-user", created_at: "2026-11-11T09:43:55Z" });
  await expect(stop).toBeVisible();
  messages.push({ id: "nostream-answer", session_id: sessionId, role: "assistant", content: "2",
    created_at: "2026-11-11T09:43:58Z", metadata: { agent_run_id: runId }, branch_index: 0, is_active_branch: true });
  const persistedAt = Date.now();
  send("conversation_persisted", { role: "assistant", agent_run_id: runId, client_message_id: clientId, message_id: "nostream-answer", created_at: "2026-11-11T09:43:58Z" });
  send("new_message", { data: { type: "assistant", message: "2", session_id: sessionId, agent_run_id: runId } });
  await expect(stop).toBeHidden({ timeout: 2_000 });
  await expect(page.getByRole("status").filter({ hasText: "生成中" })).toHaveCount(0);
  expect(Date.now() - persistedAt).toBeLessThan(2_000);
  await expect(page.locator('[data-chat-message-id="nostream-answer"]')).toBeVisible();
  // The 15 s generation/status safety net must not be what ended the run.
  expect(statusRequests).toBe(0);
});
