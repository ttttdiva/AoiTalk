import { expect, test, type Page } from "@playwright/test";

import { addAuthCookie, mockAuthenticatedApis } from "./support/auth";

async function mockSettingsFeatures(page: Page) {
  await page.route("**/api/python-proxy/runtime/features*", (route) =>
    route.fulfill({
      json: {
        features: {},
        application_features: { entertainment: true },
      },
    }),
  );
  await page.route("**/api/pets", (route) =>
    route.fulfill({ json: { pet: null } }),
  );
}

test.describe("設定検索とカテゴリナビゲーション", () => {
  test.beforeEach(async ({ page }) => {
    await addAuthCookie(page);
    await mockAuthenticatedApis(page);
    await page.route("**/api/python-proxy/health", (route) =>
      route.fulfill({ json: { ok: true } }),
    );
    await mockSettingsFeatures(page);
  });

  test("上部は検索を主導線にし、重複した概要UIを表示しない", async ({
    page,
  }) => {
    await page.goto("/settings");

    await expect(
      page.getByRole("heading", { name: "会話・AI応答", level: 1 }),
    ).toBeVisible();
    await expect(
      page.getByRole("combobox", { name: "設定を検索" }),
    ).toBeVisible();
    await expect(page.getByText("よく使う設定", { exact: true })).toHaveCount(
      0,
    );
    await expect(page.locator("[data-settings-overview]")).toHaveCount(0);
    await expect(page.locator('[aria-label="設定カテゴリ一覧"]')).toHaveCount(
      0,
    );
    await expect(page.getByText(/^Settings$/i)).toHaveCount(0);
    await expect(
      page.getByText("Settings / Admin", { exact: true }),
    ).toHaveCount(0);

    await expect(page.locator('[data-settings-group="conversation"]')).toBeVisible();
    await expect(page.locator('[data-settings-group="appearance"]')).toBeHidden();
    await expect(page.locator('[data-settings-group]:visible')).toHaveCount(1);
  });

  test("未接続時は案内を一つ表示し、復帰後に選択したカテゴリーを開く", async ({ page }) => {
    let connected = false;
    await page.route("**/api/python-proxy/health", (route) =>
      route.fulfill({ status: connected ? 200 : 503, json: { ok: connected } }),
    );
    await page.goto("/settings");
    await expect(page.getByText("サーバーに接続しています", { exact: true })).toHaveCount(1);
    await expect(page.locator('[data-settings-group]')).toHaveCount(0);
    await page.getByRole("navigation", { name: "設定カテゴリ", exact: true })
      .locator('[data-settings-target="knowledge"]').click();
    await expect(page.getByRole("heading", { name: "ナレッジ・検索", level: 1 })).toBeVisible();
    connected = true;
    await expect(page.locator('[data-settings-group="knowledge"]')).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText("サーバーに接続しています", { exact: true })).toHaveCount(0);
  });

  test("ペット検索は表示・外観へ移動してDisclosureを展開する", async ({
    page,
  }) => {
    await page.goto("/settings");

    const petDisclosure = page.locator(
      '[data-settings-disclosure="true"][data-settings-target="pet"]',
    );
    await expect(petDisclosure).toBeHidden();
    const search = page.getByRole("combobox", { name: "設定を検索" });
    await search.fill("ペット");
    const option = page
      .locator('[data-settings-search-result="target"]')
      .filter({ hasText: "ペット" })
      .first();
    await expect(option).toContainText("表示・外観");
    await search.press("Enter");

    await expect(page).toHaveURL(/\/settings#pet$/);
    const trigger = petDisclosure.locator("button[aria-expanded]");
    await expect(trigger).toHaveAttribute("aria-expanded", "true");
    await expect(trigger).toBeFocused();
    await expect(
      page.getByRole("region", { name: "ペットの設定", exact: true }),
    ).toBeVisible();
    await expect(
      page
        .getByRole("navigation", { name: "設定カテゴリ" })
        .locator('[data-settings-target="appearance"]'),
    ).toHaveAttribute("aria-current", "location");
    await expect(page.locator('[data-settings-group="appearance"]')).toBeVisible();
    await expect(page.locator('[data-settings-group]:visible')).toHaveCount(1);
  });

  test("検索プロバイダ検索と左ナビのカテゴリ移動を維持する", async ({
    page,
  }) => {
    await page.goto("/settings");

    await expect(
      page
        .getByRole("navigation", { name: "設定カテゴリ" })
        .locator('[data-settings-target="admin"]'),
    ).toBeVisible();
    const search = page.getByRole("combobox", { name: "設定を検索" });
    await search.fill("検索プロバイダ");
    const option = page
      .locator('[data-settings-search-result="target"]')
      .filter({ hasText: "検索プロバイダ" })
      .first();
    await expect(option).toContainText("ナレッジ・検索");
    await search.press("Enter");

    await expect(page).toHaveURL(/\/settings#search-provider$/);
    const providerTarget = page.locator(
      '[data-settings-page] [data-settings-target="search-provider"]',
    );
    const providerTrigger = providerTarget.locator(
      'button[aria-controls]',
    );
    await expect(providerTrigger).toHaveAttribute("aria-expanded", "true");
    await expect(providerTrigger).toBeFocused();
    await expect(page.locator("#search-provider-content")).toBeVisible();
    await expect(
      page
        .getByRole("navigation", { name: "設定カテゴリ" })
        .locator('[data-settings-target="knowledge"]'),
    ).toHaveAttribute("aria-current", "location");
    await expect(page.locator('[data-settings-group="knowledge"]')).toBeVisible();
    await expect(page.locator('[data-settings-group]:visible')).toHaveCount(1);

    const navigation = page.getByRole("navigation", { name: "設定カテゴリ" });
    const account = navigation.locator('[data-settings-target="account"]');
    await account.click({ force: true });
    await expect(page).toHaveURL(/\/settings#account$/);
    await expect(account).toHaveAttribute("aria-current", "location");
    await expect(
      page.locator("[data-settings-category-heading]"),
    ).toBeFocused();
  });
});
