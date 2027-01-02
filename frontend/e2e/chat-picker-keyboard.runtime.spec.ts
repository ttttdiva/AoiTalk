import { expect, test } from "@playwright/test";
import { addAuthCookie, mockAuthenticatedApis } from "./support/auth";

/**
 * The unified picker window, keyboard only: ←→↑↓ and Enter change the
 * character, provider, model and effort of a new chat, and the
 * choices survive a reload (§10.3 の実ブラウザ版).
 */
test("キャラクター・モデル・effort をキー操作だけで変え、再読み込み後も残る", async ({
  page,
}) => {
  await addAuthCookie(page);
  await mockAuthenticatedApis(page);

  let currentCharacter = "aoi";
  await page.route("**/api/python-proxy/health", async (route) => {
    await route.fulfill({ json: { ok: true } });
  });
  await page.route("**/api/python-proxy/characters", async (route) => {
    if (route.request().method() === "POST") {
      const body = route.request().postDataJSON() as { slug?: string; character?: string };
      currentCharacter = body.slug ?? body.character ?? currentCharacter;
    }
    await route.fulfill({
      json: {
        current: currentCharacter,
        characters: [
          { slug: "aoi", name: "Aoi" },
          { slug: "writer", name: "Writer" },
        ],
        character_options: [
          { slug: "aoi", name: "Aoi" },
          { slug: "writer", name: "Writer" },
        ],
      },
    });
  });
  await page.route("**/api/python-proxy/llm/engine", async (route) => {
    await route.fulfill({
      json: {
        provider: "openai",
        model: "gpt-5.6-sol",
        available: [
          {
            provider: "openai",
            model: "gpt-5.6-sol",
            label: "GPT-5.6 Sol",
            reasoning_effort_options: ["medium", "high", "xhigh"],
          },
          {
            provider: "openai",
            model: "gpt-5.6-luna",
            label: "GPT-5.6 Luna",
            reasoning_effort_options: ["medium", "high", "max"],
          },
        ],
      },
    });
  });
  await page.route("**/api/python-proxy/llm/models", async (route) => {
    await route.fulfill({
      json: {
        current: { provider: "openai", model: "gpt-5.6-sol" },
        providers: [
          {
            id: "openai",
            label: "OpenAI",
            models: [
              {
                id: "gpt-5.6-sol",
                label: "GPT-5.6 Sol",
                reasoning_effort_options: ["medium", "high", "xhigh"],
              },
              {
                id: "gpt-5.6-luna",
                label: "GPT-5.6 Luna",
                reasoning_effort_options: ["medium", "high", "max"],
              },
            ],
          },
        ],
      },
    });
  });
  await page.route("**/api/python-proxy/llm/mode", async (route) => {
    await route.fulfill({
      json: { mode: "high", available_modes: ["medium", "high", "xhigh"] },
    });
  });
  await page.route("**/api/python-proxy/llm/new-chat-defaults", async (route) => {
    const main = { provider: "openai", model: "gpt-5.6-sol", effort: "high" };
    await route.fulfill({ json: { last_used_main: main, effective_main: main } });
  });
  await page.goto("/chat");
  const chip = page.getByTestId("chat-model-picker-chip");
  await expect(chip).toBeVisible({ timeout: 15_000 });
  await expect(chip).toContainText("GPT-5.6 Sol");

  // Ctrl+Shift+M で開く。最初のフォーカスはモデル列の選択中の行。
  await page.keyboard.press("Control+Shift+m");
  const panel = page.getByTestId("chat-model-picker-panel");
  await expect(panel).toBeVisible();
  await expect(
    panel.locator('[data-picker-row="openai/gpt-5.6-sol"]'),
  ).toBeFocused();

  // キャラクター: ←← でモデル列から移動する。Agent列は存在しない。
  await expect(panel.locator('[data-picker-col="agent"]')).toHaveCount(0);
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(
    panel.locator('[data-picker-col="character"] [aria-selected="true"]'),
  ).toContainText("Writer");

  // モデル: フォーカスはモデル列。↓ で Luna、Enter で決めて effort 列へ。
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(chip).toContainText("GPT-5.6 Luna");

  // effort: ↑ で medium、Enter で決めて閉じる。
  await page.keyboard.press("ArrowUp");
  await page.keyboard.press("Enter");
  await expect(panel).toHaveCount(0);
  await expect(chip).toContainText("medium");
  // 閉じたらフォーカスは入力欄へ戻る。
  await expect(page.getByRole("textbox", { name: /メッセージ/ })).toBeFocused();

  // 再読み込みしても選択内容が残る。
  await page.reload();
  await expect(chip).toBeVisible({ timeout: 15_000 });
  await expect(chip).toContainText("GPT-5.6 Luna");
  await expect(chip).toContainText("medium");
  await expect(chip).toHaveAttribute("title", /Writer/);
  await page.keyboard.press("Control+Shift+m");
  await expect(panel).toBeVisible();
  await expect(panel.locator('[data-picker-col="agent"]')).toHaveCount(0);
  await expect(panel.locator('[data-picker-col="character"] [aria-selected="true"]')).toContainText("Writer");
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
});

test("effort を選べないモデルでは effort 列が空で、モデルから右へ移らない", async ({
  page,
}) => {
  await addAuthCookie(page);
  await mockAuthenticatedApis(page);

  await page.route("**/api/python-proxy/health", async (route) => {
    await route.fulfill({ json: { ok: true } });
  });
  await page.route("**/api/python-proxy/characters", async (route) => {
    await route.fulfill({
      json: {
        current: "aoi",
        characters: [{ slug: "aoi", name: "Aoi" }],
        character_options: [{ slug: "aoi", name: "Aoi" }],
      },
    });
  });
  await page.route("**/api/python-proxy/llm/engine", async (route) => {
    await route.fulfill({
      json: {
        provider: "openai_compatible_local",
        model: "melody1437-26b-a4b-v2.0",
        available: [
          {
            provider: "openai_compatible_local",
            model: "melody1437-26b-a4b-v2.0",
            label: "Melody1437-26B-A4B v2.0 Q8_0",
            supports_reasoning: false,
          },
        ],
      },
    });
  });
  await page.route("**/api/python-proxy/llm/models", async (route) => {
    await route.fulfill({
      json: {
        current: {
          provider: "openai_compatible_local",
          model: "melody1437-26b-a4b-v2.0",
        },
        providers: [
          {
            id: "openai_compatible_local",
            label: "ローカルLLM",
            chat_models: [
              {
                id: "melody1437-26b-a4b-v2.0",
                label: "Melody1437-26B-A4B v2.0 Q8_0",
                supports_reasoning: false,
              },
            ],
          },
        ],
      },
    });
  });
  await page.route("**/api/python-proxy/llm/mode", async (route) => {
    await route.fulfill({
      json: { mode: "fast", available_modes: ["fast", "thinking"] },
    });
  });
  await page.route("**/api/python-proxy/llm/new-chat-defaults", async (route) => {
    const main = { provider: "openai_compatible_local", model: "melody1437-26b-a4b-v2.0" };
    await route.fulfill({ json: { last_used_main: main, effective_main: main } });
  });

  await page.goto("/chat");
  const chip = page.getByTestId("chat-model-picker-chip");
  await expect(chip).toBeVisible({ timeout: 15_000 });
  await page.keyboard.press("Control+Shift+m");
  const panel = page.getByTestId("chat-model-picker-panel");
  await expect(panel).toBeVisible();
  await expect(page.getByTestId("chat-effort-unsupported")).toHaveText(
    "このモデルは effort を選べません",
  );
  const modelRow = panel.locator(
    '[data-picker-row="openai_compatible_local/melody1437-26b-a4b-v2.0"]',
  );
  await expect(modelRow).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(modelRow).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
});
