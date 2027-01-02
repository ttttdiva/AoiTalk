import { expect, test, type Page } from "@playwright/test";

import { addAuthCookie, mockAuthenticatedApis } from "./support/auth";

const LONG_SNIPPET_PREFIX =
  "very-long-snippet-prefix-that-must-wrap-inside-the-standard-settings-card-instead-of-stretching-the-pane";
const LONG_SNIPPET_BODY =
  "body-token-without-spaces-".repeat(24);

async function mockSettingsWithLongSnippet(page: Page) {
  await page.route("**/api/users/me/settings", async (route) => {
    await route.fulfill({
      json: {
        settings: {
          snippets: [
            {
              prefix: LONG_SNIPPET_PREFIX,
              body: LONG_SNIPPET_BODY,
              description: "layout overflow probe",
              quickAccess: true,
            },
          ],
        },
      },
    });
  });
}

async function readLayout(page: Page) {
  return page.locator("[data-settings-page]").evaluate((element) => {
    const pane = element.closest<HTMLElement>(".ao-main-scroll")!;
    const measure = (selector: string) => {
      const node = element.querySelector<HTMLElement>(selector)!;
      const rect = node.getBoundingClientRect();
      return { left: rect.left, right: rect.right, width: rect.width, center: rect.left + rect.width / 2 };
    };
    return {
      paneOverflow: pane.scrollWidth - pane.clientWidth,
      documentOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      header: measure(".settings-page-header"),
      list: measure('[data-settings-group]:not([hidden]) .settings-section-stack'),
    };
  });
}

test.describe("設定コンテンツの幅と余白", () => {
  test.beforeEach(async ({ page }) => {
    await addAuthCookie(page);
    await mockAuthenticatedApis(page);
    await page.route("**/api/python-proxy/health", (route) =>
      route.fulfill({ json: { ok: true } }),
    );
    await mockSettingsWithLongSnippet(page);
  });

  for (const width of [390, 1280, 1920, 2560]) {
    test(`${width}px: 通常欄を中央に揃え、スニペット開閉でも幅を変えない`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/settings");
      await expect(page.getByRole("combobox", { name: "設定を検索" })).toBeVisible();
      const navigation = page.getByRole("navigation", { name: width < 768 ? "設定カテゴリ（一覧）" : "設定カテゴリ", exact: true });
      await expect(navigation).toBeVisible();
      await expect(page.locator('[data-settings-group]:visible')).toHaveCount(1);
      const initial = await readLayout(page);
      expect(initial.list.width).toBeCloseTo(initial.header.width, 0);
      expect(Math.abs(initial.list.center - initial.header.center)).toBeLessThan(2);
      const standardTrigger = page.locator("#custom-instructions-card button[aria-controls='custom-instructions-card-content']");
      await standardTrigger.click();
      await expect(standardTrigger).toHaveAttribute("aria-expanded", "true");
      await expect(page.locator("#custom-instructions")).toBeVisible();
      expect((await readLayout(page)).list.width).toBeCloseTo(initial.list.width, 0);
      await standardTrigger.click();
      await expect(standardTrigger).toHaveAttribute("aria-expanded", "false");

      await navigation.getByRole("link", { name: /入力・操作/ }).click();
      await expect(page.getByRole("heading", { name: "入力・操作", level: 1 })).toBeVisible();
      await expect(page.locator('[data-settings-group="conversation"]')).toBeHidden();
      await expect(page.locator('[data-settings-group]:visible')).toHaveCount(1);
      const collapsed = await readLayout(page);
      const snippetsTrigger = page.locator('[data-settings-disclosure="true"][data-settings-target="snippets"] button[aria-controls]');
      await snippetsTrigger.click();
      await expect(snippetsTrigger).toHaveAttribute("aria-expanded", "true");
      await expect(page.getByText(LONG_SNIPPET_PREFIX)).toBeVisible();
      const expanded = await readLayout(page);
      expect(expanded.list.width).toBeCloseTo(collapsed.list.width, 0);
      expect(Math.abs(expanded.list.center - expanded.header.center)).toBeLessThan(2);
      expect(expanded.paneOverflow).toBeLessThanOrEqual(1);
      expect(expanded.documentOverflow).toBeLessThanOrEqual(1);
      await snippetsTrigger.click();
      await expect(snippetsTrigger).toHaveAttribute("aria-expanded", "false");
      expect((await readLayout(page)).list.width).toBeCloseTo(collapsed.list.width, 0);
    });
  }
});
