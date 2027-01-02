import { expect, test } from "@playwright/test";
import { addAuthCookie, E2E_USER_ID } from "./support/auth";

const LAST_SESSION_KEY = "aoitalk_last_session_id";

async function mockCommonApis(page: import("@playwright/test").Page) {
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());

    if (url.pathname === "/api/auth/status") {
      await route.fulfill({
        json: {
          authenticated: true,
          user: { id: E2E_USER_ID, username: "tester", role: "admin" },
        },
      });
      return;
    }

    if (url.pathname === "/api/projects") {
      await route.fulfill({ json: { projects: [], total: 0 } });
      return;
    }

    if (url.pathname === "/api/spaces") {
      await route.fulfill({ json: { spaces: [], total: 0 } });
      return;
    }

    if (url.pathname === "/api/conversations") {
      await route.fulfill({ json: { conversations: [], total: 0 } });
      return;
    }

    if (url.pathname === "/api/conversations/session-normal/resume") {
      await route.fulfill({
        json: {
          session: {
            id: "session-normal",
            user_id: E2E_USER_ID,
            title: "通常チャット",
            character_name: "aoi",
            message_count: 0,
            is_active: true,
            is_group_chat: false,
            group_character_names: [],
          },
          messages: [],
        },
      });
      return;
    }

    await route.fulfill({ json: {} });
  });
}

test.describe("チャットの最終セッション復元", () => {
  test.beforeEach(async ({ page }) => {
    await addAuthCookie(page);
    await mockCommonApis(page);
  });

  test("保存済み最終セッションが通常チャットの場合は復元する", async ({
    page,
  }) => {
    await page.addInitScript((key) => {
      localStorage.setItem(key, "session-normal");
    }, LAST_SESSION_KEY);

    await page.goto("/chat");
    await expect(page).toHaveURL(/\/chat\?s=session-normal$/);
  });
});
