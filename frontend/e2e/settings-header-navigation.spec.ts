import { expect, test } from "@playwright/test";

import { addAuthCookie, mockAuthenticatedApis } from "./support/auth";

test.describe("ヘッダーからユーザー設定へ遷移", () => {
  test.beforeEach(async ({ page }) => {
    await addAuthCookie(page);
    await mockAuthenticatedApis(page);
    await page.route("**/api/python-proxy/health", (route) =>
      route.fulfill({ json: { ok: true } }),
    );
  });

  test("実際のアバターメニュー遷移は選択カテゴリーと履歴を維持する", async ({
    page,
  }) => {
    test.setTimeout(120_000);
    const authStatusLoaded = page.waitForResponse((response) => {
      const url = new URL(response.url());
      return url.pathname === "/api/auth/status" && response.ok();
    });
    await page.goto("/chat");
    await authStatusLoaded;
    await page.evaluate(
      () =>
        new Promise<void>((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
        ),
    );

    const avatar = page.getByRole("button", { name: "ユーザーメニューを開く" });
    await expect(avatar).toBeVisible({ timeout: 15_000 });
    await avatar.click();
    const settingsItem = page.getByRole("menuitem", { name: /ユーザー設定/ });
    await expect(settingsItem).toBeVisible();
    await settingsItem.click({ force: true });

    await expect(page).toHaveURL(/\/settings#account$/);
    await expect(
      page.locator('[data-shell-region="global-context"]'),
    ).toBeVisible();
    await expect(page.locator('[data-workspace="settings"]')).toBeVisible();
    await expect(page.locator("[data-settings-page]")).toBeVisible();

    const accountCategory = page.locator('[data-settings-target="account"]');
    await expect
      .poll(() => accountCategory.getAttribute("aria-current"), {
        timeout: 20_000,
        intervals: [100, 250, 500],
      })
      .toBe("location");

    await expect(page.locator('[data-settings-group="account"]')).toBeVisible();
    await expect(page.locator('[data-settings-group]:visible')).toHaveCount(1);
    await expect(page.locator('[data-settings-category-heading]')).toHaveText("アカウント");

    const settingsNavigation = page.getByRole("navigation", {
      name: "設定カテゴリ",
    });
    const knowledgeCategory = settingsNavigation.locator(
      '[data-settings-target="knowledge"]',
    );
    await knowledgeCategory.click({ force: true });
    await expect(page).toHaveURL(/\/settings#knowledge$/);
    await expect(knowledgeCategory).toHaveAttribute("aria-current", "location");
    await expect(page.locator('[data-settings-group="knowledge"]')).toBeVisible();
    await expect(page.locator('[data-settings-group="account"]')).toBeHidden();
    await expect(page.locator('[data-settings-category-heading]')).toHaveText("ナレッジ・検索");

    await page.goBack();
    await expect(page).toHaveURL(/\/settings#account$/);
    await expect(accountCategory).toHaveAttribute("aria-current", "location");
    await expect(page.locator('[data-settings-group="account"]')).toBeVisible();
    await page.goForward();
    await expect(page).toHaveURL(/\/settings#knowledge$/);
    await expect(knowledgeCategory).toHaveAttribute("aria-current", "location");
    await expect(page.locator('[data-settings-group="knowledge"]')).toBeVisible();

    // The header transition itself must remain a normal history entry: going
    // back twice leaves Settings for the originating shell route, and going
    // forward twice restores the hash navigation sequence.
    await page.goBack();
    await expect(page).toHaveURL(/\/settings#account$/);
    await expect(accountCategory).toHaveAttribute("aria-current", "location");
    await page.goBack();
    await expect(page).toHaveURL(/\/chat(?:$|[?#])/);
    await expect(
      page.locator('[data-shell-region="global-context"]'),
    ).toBeVisible();

    await page.goForward();
    await expect(page).toHaveURL(/\/settings#account$/);
    await expect(accountCategory).toHaveAttribute("aria-current", "location");
    await page.goForward();
    await expect(page).toHaveURL(/\/settings#knowledge$/);
    await expect(knowledgeCategory).toHaveAttribute("aria-current", "location");
    await expect(page.locator('[data-workspace="settings"]')).toBeVisible();
    await expect(
      page.locator('[data-shell-region="global-context"]'),
    ).toBeVisible();
  });
});
