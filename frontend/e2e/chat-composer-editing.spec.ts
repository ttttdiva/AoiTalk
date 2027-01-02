import { expect, test, type Page, type Request as PlaywrightRequest } from "@playwright/test";
import { addAuthCookie, mockAuthenticatedApis } from "./support/auth";

const E2E_SNIPPET = {
  prefix: "E2E_SNIPPET",
  body: "const expandedSnippet = true;",
  description: "composer E2E snippet",
};

const BASE_FENCED_MESSAGE = [
  "前置テキスト",
  "```typescript",
  "const result = /slash @mention # heading;",
  "```",
  "後置テキスト",
].join("\n");

type BrowserEvidence = {
  consoleErrors: string[];
  expectedConsoleErrors: string[];
  pageErrors: string[];
  requestFailures: string[];
  expectedRequestFailures: string[];
  httpErrors: string[];
};

const evidenceByPage = new WeakMap<Page, BrowserEvidence>();

function collectBrowserEvidence(page: Page) {
  const evidence: BrowserEvidence = {
    consoleErrors: [],
    expectedConsoleErrors: [],
    pageErrors: [],
    requestFailures: [],
    expectedRequestFailures: [],
    httpErrors: [],
  };
  evidenceByPage.set(page, evidence);

  page.on("console", (message) => {
    if (message.type() !== "error") return;
    const text = message.text();
    // The shared fixture intentionally reports Python health as unavailable;
    // retain that console observation separately from unexpected UI errors.
    const isExpectedMockedWebSocketHandshake =
      text.includes("WebSocket connection to") &&
      text.includes(
        "ws://127.0.0.1:3000/ws?session_id=session-e2e",
      ) &&
      text.includes("Unexpected response code: 403");
    if (
      text.includes("status of 503 (Service Unavailable)") ||
      isExpectedMockedWebSocketHandshake
    ) {
      evidence.expectedConsoleErrors.push(text);
    } else {
      evidence.consoleErrors.push(text);
    }
  });
  page.on("pageerror", (error) => {
    evidence.pageErrors.push(error.stack || error.message);
  });
  page.on("requestfailed", (request) => {
    const url = request.url();
    // The Python/WebSocket runtime is intentionally unavailable in this
    // fixture. Keep those expected connection failures as evidence, but do
    // not treat them as composer regressions.
    if (url.startsWith("ws:") || url.startsWith("wss:")) return;
    // Next App Router cancels speculative RSC prefetches during the sidebar
    // navigation. They are expected browser events, not failed API calls.
    if (
      request.failure()?.errorText === "net::ERR_ABORTED" &&
      (!url.includes("/api/") ||
        new URL(url).pathname === "/api/python-proxy/health")
    ) {
      evidence.expectedRequestFailures.push(`${request.method()} ${url}: net::ERR_ABORTED`);
      return;
    }
    evidence.requestFailures.push(`${request.method()} ${url}: ${request.failure()?.errorText ?? "unknown"}`);
  });
  page.on("response", (response) => {
    const url = response.url();
    if (response.status() >= 500 && !url.includes("/api/python-proxy/health")) {
      evidence.httpErrors.push(`${response.status()} ${url}`);
    }
  });
}

async function installComposerFixtures(page: Page) {
  // `mockAuthenticatedApis` provides the common authenticated shell routes;
  // this route only adds a deterministic snippet so code-block suppression is
  // tested even when the real settings store is empty.
  await page.route("**/api/users/me/settings", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({
        json: {
          settings: {
            snippets: [E2E_SNIPPET],
          },
        },
      });
      return;
    }
    await route.fulfill({ json: { settings: { snippets: [E2E_SNIPPET] } } });
  });

  // The sidebar's regular new-chat path is fail-closed unless the current
  // character and an authoritative Provider/Model route are available.
  await page.route("**/api/python-proxy/characters", async (route) => {
    await route.fulfill({ json: { characters: ["aoi"], current: "aoi" } });
  });
  await page.route("**/api/python-proxy/llm/new-chat-defaults", async (route) => {
    await route.fulfill({
      json: {
        last_used_main: { provider: "mock", model: "mock-model" },
        effective_main: { provider: "mock", model: "mock-model" },
      },
    });
  });
  await page.route("**/api/python-proxy/llm/session-settings", async (route) => {
    await route.fulfill({
      json: {
        settings: { main_route: { provider: "mock", model: "mock-model" } },
        effective_main: { provider: "mock", model: "mock-model" },
      },
    });
  });
  await page.route(
    "**/api/python-proxy/conversations/session-e2e/generation/status",
    async (route) => {
      await route.fulfill({
        json: {
          session_id: "session-e2e",
          running: false,
          status: "idle",
          updated_at: "2026-08-23T00:00:00.000Z",
        },
      });
    },
  );
}

async function openNewComposer(page: Page) {
  collectBrowserEvidence(page);
  await addAuthCookie(page);
  await mockAuthenticatedApis(page);
  await installComposerFixtures(page);

  const settingsResponse = page.waitForResponse(
    (response) =>
      response.url().includes("/api/users/me/settings") &&
      response.request().method() === "GET",
  );
  await page.goto("/chat");
  await settingsResponse;

  const resumeResponse = page.waitForResponse(
    (response) => response.url().includes("/api/conversations/session-e2e/resume"),
  );
  await page.getByRole("button", { name: "新規会話", exact: true }).click();
  await expect(page).toHaveURL(/\/chat\?s=session-e2e$/);
  await resumeResponse;

  const input = page.getByRole("textbox", { name: "メッセージ入力" });
  await expect(input).toBeVisible();
  await expect(page.locator('[data-chat-composer-editor="true"] textarea')).toHaveCount(1);
  await input.evaluate((element) => {
    element.setAttribute("data-e2e-input-identity", "stable");
  });
  return input;
}

async function putCaretAt(input: ReturnType<Page["getByRole"]>, position: number) {
  await input.evaluate((element, nextPosition) => {
    const textarea = element as HTMLTextAreaElement;
    textarea.focus();
    textarea.setSelectionRange(nextPosition, nextPosition);
    textarea.dispatchEvent(new Event("select", { bubbles: true }));
  }, position);
}

async function expectStableComposerInput(
  input: ReturnType<Page["getByRole"]>,
) {
  await expect(input).toHaveAttribute("data-e2e-input-identity", "stable");
  await expect(input).toBeFocused();
}

function composerPopups(page: Page) {
  // Both slash and mention menus are rendered as an absolute bottom-full
  // sibling of the native textarea editor.
  return page
    .locator('[data-chat-composer-editor="true"]')
    .locator("xpath=..")
    .locator("div.absolute.bottom-full");
}

for (const width of [1280, 375]) {
  test(`統合検索で以前のqueryへ戻しても旧引用URLを復活させない (${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 812 });
    await openNewComposer(page);
    const unit = '11111111-1111-4111-8111-111111111111';
    let reads = 0;
    await page.route('**/api/python-proxy/search/media**', async (route) => {
      if (route.request().method() === 'POST') {
        const body = route.request().postDataJSON() as { plan: { instruction: string } };
        await route.fulfill({ json: {
          version: 1, results: [{ target_kind: 'media', locator: { kind: 'docs_attachment', id: unit },
            unit_id: unit, source_kind: 'docs_attachment', source_id: unit, modality: 'image',
            title: `結果: ${body.plan.instruction}`, text: '根拠の候補', score: 1,
            page_number: 3, citation: { page_number: 3 }, matched_query_sources: [] }],
          query_sources: [], lane_status: ['docs', 'knowledge', 'conversation', 'media'].map((target_kind) => ({
            target_kind, status: 'complete', partitions: [], warnings: [] })), complete: true, warnings: [],
        } });
      } else {
        reads += 1;
        await route.fulfill({ json: { result: { unit_id: unit, source_kind: 'docs_attachment', source_id: unit,
          title: '現在readerの資料', modality: 'image', text: '旧認可の引用',
          original_url: `/api/search/media/${unit}/content#page=3`, page_number: 3 } } });
      }
    });
    await page.keyboard.press('Control+f');
    await page.getByRole('tab', { name: '添付・統合検索' }).click();
    const query = page.getByPlaceholder('画像・音声・資料などを検索...');
    await query.fill('first');
    await expect(page.getByText('結果: first', { exact: true })).toBeVisible();
    await page.getByRole('button', { name: '資料を確認', exact: true }).click();
    await expect(page.getByRole('link', { name: '原本を開く' })).toBeVisible();
    await query.fill('second');
    await expect(page.getByText('結果: second', { exact: true })).toBeVisible();
    await query.fill('first');
    await expect(page.getByText('結果: first', { exact: true })).toBeVisible();
    await expect(page.getByRole('link', { name: '原本を開く' })).toHaveCount(0);
    await expect(page.getByText('旧認可の引用', { exact: true })).toHaveCount(0);
    expect(reads).toBe(1);
    const box = await page.getByRole('dialog').boundingBox();
    expect(box).not.toBeNull();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(width);
    expect(box!.y + box!.height).toBeLessThanOrEqual(812);
    await page.getByRole('button', { name: '資料を確認', exact: true }).click();
    await expect(page.getByRole('link', { name: '原本を開く' })).toBeVisible();
    expect(reads).toBe(2);
  });
}

test.afterEach(async ({ page }, testInfo) => {
  const evidence = evidenceByPage.get(page);
  if (!evidence) return;

  const summary = JSON.stringify(evidence, null, 2);
  await testInfo.attach("browser-evidence.json", {
    body: Buffer.from(summary, "utf8"),
    contentType: "application/json",
  });
  // Keep the observed console/network evidence visible in list/CI output.
  console.log(`[chat-composer-editing evidence] ${summary}`);

  expect(evidence.pageErrors, "ブラウザ pageerror").toEqual([]);
  expect(evidence.consoleErrors, "予期しないBrowser Console error").toEqual([]);
  expect(evidence.requestFailures, "失敗したHTTPリクエスト").toEqual([]);
  expect(evidence.httpErrors, "HTTP 5xx（意図したhealth除外）").toEqual([]);
});

test.describe("chat composer fenced editing", () => {
  test("keeps the complete fenced draft in one native textarea and preserves editing focus", async ({ page }) => {
    const input = await openNewComposer(page);
    await input.fill(BASE_FENCED_MESSAGE);
    await expect(input).toHaveValue(BASE_FENCED_MESSAGE);

    await input.press("Control+Home");
    expect(await input.evaluate((element: HTMLTextAreaElement) => [element.selectionStart, element.selectionEnd])).toEqual([0, 0]);
    await input.press("Control+End");
    expect(await input.evaluate((element: HTMLTextAreaElement) => [element.selectionStart, element.selectionEnd])).toEqual([
      BASE_FENCED_MESSAGE.length,
      BASE_FENCED_MESSAGE.length,
    ]);

    const codePosition = BASE_FENCED_MESSAGE.indexOf("const result");
    await putCaretAt(input, codePosition);
    const textareaValueBeforeArrows = await input.inputValue();
    await input.press("ArrowDown");
    await input.press("ArrowUp");
    await expectStableComposerInput(input);
    await expect(input).toHaveValue(textareaValueBeforeArrows);

    await input.press("Control+A");
    expect(await input.evaluate((element: HTMLTextAreaElement) => [element.selectionStart, element.selectionEnd])).toEqual([
      0,
      BASE_FENCED_MESSAGE.length,
    ]);

    await input.press("End");
    await input.pressSequentially("!");
    await expect(input).toHaveValue(`${BASE_FENCED_MESSAGE}!`);
    await input.press("Control+z");
    await expect(input).toHaveValue(BASE_FENCED_MESSAGE);
    await expectStableComposerInput(input);

    await input.press("Control+End");
    await input.press("Shift+Enter");
    await expect(input).toHaveValue(`${BASE_FENCED_MESSAGE}\n`);
    await expectStableComposerInput(input);
  });

  test("does not activate slash, mention, snippet, or heading shortcuts inside code", async ({ page }) => {
    const input = await openNewComposer(page);
    const popups = composerPopups(page);
    await input.fill(BASE_FENCED_MESSAGE);
    const codePosition = BASE_FENCED_MESSAGE.indexOf("const result");

    await putCaretAt(input, codePosition);
    await input.pressSequentially("/");
    await expect(popups).toHaveCount(0);
    await expect(page.getByPlaceholder("コマンド検索..."))
      .toHaveCount(0);

    await input.fill(BASE_FENCED_MESSAGE);
    await putCaretAt(input, codePosition);
    await input.pressSequentially("@");
    await expect(popups).toHaveCount(0);

    await input.fill(BASE_FENCED_MESSAGE);
    await putCaretAt(input, codePosition);
    await input.pressSequentially(E2E_SNIPPET.prefix);
    await expect(page.getByText(E2E_SNIPPET.prefix, { exact: true })).toHaveCount(0);

    await input.fill(BASE_FENCED_MESSAGE);
    await putCaretAt(input, codePosition);
    const valueBeforeHeadingShortcut = await input.inputValue();
    await input.press("Control+Shift+BracketRight");
    await expect(input).toHaveValue(valueBeforeHeadingShortcut);
    await expectStableComposerInput(input);
  });

  test("retains existing outside-code menu, heading shortcut, newline, and Enter send behavior", async ({ page }) => {
    const input = await openNewComposer(page);
    const popups = composerPopups(page);
    let dispatchRequests = 0;
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        request.url().includes("/api/python-proxy/conversations/session-e2e/dispatch")
      ) {
        dispatchRequests += 1;
      }
    });

    await input.fill("/");
    await expect(page.getByPlaceholder("コマンド検索...")).toBeVisible();
    await input.press("Escape");
    await expect(page.getByPlaceholder("コマンド検索...")).toHaveCount(0);
    await expect(popups).toHaveCount(0);

    await input.fill("見出し");
    await input.press("Control+Shift+BracketRight");
    await expect(input).toHaveValue("# 見出し");

    await input.fill("Shift+Enter の本文");
    await input.press("End");
    await input.press("Shift+Enter");
    await expect(input).toHaveValue("Shift+Enter の本文\n");
    expect(dispatchRequests, "Shift+Enter は送信しない").toBe(0);

    const sentContent = "E2E plain Enter送信";
    await input.fill(sentContent);
    await expect(page.getByTitle("送信")).toBeEnabled();
    const dispatchResponse = page.waitForResponse(
      (response) =>
        response.url().includes("/api/python-proxy/conversations/session-e2e/dispatch") &&
        response.request().method() === "POST",
    );
    await input.press("Enter");
    await expect(input).toHaveValue("");
    await expect(
      page.getByTestId("chat-message-list").getByText(sentContent, { exact: true }),
    ).toBeVisible();
    await dispatchResponse;
  });

  test("clears the composer before a controlled dispatch response and preserves a newer draft", async ({ page }) => {
    const input = await openNewComposer(page);
    let signalRequestStarted: () => void = () => {};
    const requestStarted = new Promise<void>((resolve) => {
      signalRequestStarted = resolve;
    });
    let releaseDispatch: () => void = () => {};
    const dispatchReleased = new Promise<void>((resolve) => {
      releaseDispatch = resolve;
    });

    await page.route(
      "**/api/python-proxy/conversations/session-e2e/dispatch",
      async (route) => {
        if (route.request().method() !== "POST") {
          await route.continue();
          return;
        }
        signalRequestStarted();
        await dispatchReleased;
        await route.fulfill({
          json: { success: true, queued: false, session_id: "session-e2e" },
        });
      },
    );

    const sentContent = "E2E controlled unresolved immediate clear";
    const secondDraft = "E2E second draft survives settlement";
    await input.fill(sentContent);
    await expect(page.getByTitle("送信")).toBeEnabled();
    const dispatchResponse = page.waitForResponse(
      (response) =>
        response.url().includes("/api/python-proxy/conversations/session-e2e/dispatch") &&
        response.request().method() === "POST",
    );

    await input.press("Enter");
    await requestStarted;
    await expect(input).toHaveValue("");
    await expect(
      page.getByTestId("chat-message-list").getByText(sentContent, { exact: true }),
    ).toBeVisible();

    await input.fill(secondDraft);
    releaseDispatch();
    await dispatchResponse;
    await expect(input).toHaveValue(secondDraft);
  });

  test("does not resurrect the submitted draft across new-session promotion", async ({ page }) => {
    collectBrowserEvidence(page);
    await addAuthCookie(page);
    await mockAuthenticatedApis(page);
    await installComposerFixtures(page);
    await page.route("**/api/python-proxy/characters", async (route) => {
      if (route.request().method() === "GET") {
        await route.fulfill({
          json: { characters: ["aoi"], current: "aoi" },
        });
        return;
      }
      await route.continue();
    });

    const settingsResponse = page.waitForResponse(
      (response) =>
        response.url().includes("/api/users/me/settings") &&
        response.request().method() === "GET",
    );
    await page.goto("/chat");
    await settingsResponse;
    await expect(page).toHaveURL(/\/chat$/);
    const input = page.getByRole("textbox", { name: "メッセージ入力" });
    await expect(input).toBeVisible();
    await expect(page.locator('[data-chat-composer-editor="true"] textarea')).toHaveCount(1);

    let signalRequestStarted: () => void = () => {};
    const requestStarted = new Promise<void>((resolve) => {
      signalRequestStarted = resolve;
    });
    let releaseDispatch: () => void = () => {};
    const dispatchReleased = new Promise<void>((resolve) => {
      releaseDispatch = resolve;
    });
    await page.route(
      "**/api/python-proxy/conversations/session-e2e/dispatch",
      async (route) => {
        if (route.request().method() !== "POST") {
          await route.continue();
          return;
        }
        signalRequestStarted();
        await dispatchReleased;
        await route.fulfill({
          json: { success: true, queued: false, session_id: "session-e2e" },
        });
      },
    );

    const firstMessage = "NEW_SESSION_PROMOTION_BROWSER";
    const secondDraft = "NEW_SESSION_SECOND_DRAFT";
    await input.fill(firstMessage);
    const dispatchResponse = page.waitForResponse(
      (response) =>
        response.url().includes("/api/python-proxy/conversations/session-e2e/dispatch") &&
        response.request().method() === "POST",
    );
    await input.press("Enter");
    await requestStarted;
    await expect(input).toHaveValue("");
    await expect(
      page.getByTestId("chat-message-list").getByText(firstMessage, { exact: true }),
    ).toBeVisible();
    await expect(page).toHaveURL(/\/chat\?s=session-e2e$/);

    await input.fill(secondDraft);
    // The settled dispatch refreshes session-scoped panels (context snapshot,
    // generation status). Let those GETs finish so the reload below does not
    // abort them and report the test's own navigation as a failed request.
    const inFlightSessionGets = new Set<PlaywrightRequest>();
    const trackStart = (request: PlaywrightRequest) => {
      if (request.method() === "GET" && new URL(request.url()).pathname.startsWith("/api/python-proxy/conversations/session-e2e/")) inFlightSessionGets.add(request);
    };
    const trackEnd = (request: PlaywrightRequest) => { inFlightSessionGets.delete(request); };
    page.on("request", trackStart);
    page.on("requestfinished", trackEnd);
    page.on("requestfailed", trackEnd);
    const refreshedSnapshot = page.waitForResponse(
      (response) => response.url().includes("/api/python-proxy/conversations/session-e2e/context-snapshot"),
      { timeout: 5_000 },
    ).catch(() => null);
    releaseDispatch();
    await dispatchResponse;
    await expect(input).toHaveValue(secondDraft);
    await refreshedSnapshot;
    await expect.poll(() => inFlightSessionGets.size).toBe(0);
    page.off("request", trackStart);

    await page.reload();
    await expect(input).toBeVisible();
    await expect(input).not.toHaveValue(new RegExp(firstMessage));
  });
});
