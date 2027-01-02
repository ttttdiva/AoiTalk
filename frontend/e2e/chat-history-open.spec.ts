import { expect, test } from "@playwright/test";
import { addAuthCookie, E2E_USER_ID } from "./support/auth";

test("opens a conversation from sidebar history", async ({ page }) => {
  const sessionId = "session-history";
    await addAuthCookie(page);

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

    if (url.pathname === "/api/python-proxy/health") {
      await route.fulfill({ json: { status: "ok" } });
      return;
    }

    if (url.pathname === "/api/python-proxy/characters") {
      await route.fulfill({ json: { characters: [], current: "" } });
      return;
    }

    if (url.pathname === "/api/python-proxy/llm/engine") {
      await route.fulfill({
        json: { available: [], provider: "", model: "" },
      });
      return;
    }

    if (url.pathname === "/api/python-proxy/llm/mode") {
      await route.fulfill({ json: { mode: "", available_modes: [] } });
      return;
    }

    if (url.pathname === "/api/python-proxy/runtime/features") {
      await route.fulfill({
        json: {
          features: {
            local_mic: false,
            tts: false,
            discord_bot: false,
          },
        },
      });
      return;
    }

    if (url.pathname === "/api/conversations") {
      await route.fulfill({
        json: {
          conversations: [
            {
              id: sessionId,
              user_id: E2E_USER_ID,
              title: "History item",
              character_name: "aoi",
              last_activity: "2026-05-04T10:00:00.000Z",
              message_count: 2,
              is_active: true,
              is_group_chat: false,
              group_character_names: [],
            },
          ],
          total: 1,
        },
      });
      return;
    }

    if (url.pathname === `/api/conversations/${sessionId}/messages`) {
      await route.fulfill({ json: { messages: [
        { id: "msg-user", session_id: sessionId, role: "user", content: "Previous question", created_at: "2026-05-04T10:00:00Z", metadata: {}, branch_index: 0, is_active_branch: true },
        { id: "msg-assistant", session_id: sessionId, role: "assistant", content: "Previous answer", created_at: "2026-05-04T10:00:01Z", metadata: {}, branch_index: 0, is_active_branch: true },
      ] } });
      return;
    }

    if (url.pathname === `/api/conversations/${sessionId}/resume`) {
      await route.fulfill({
        json: {
          session: {
            id: sessionId,
            user_id: E2E_USER_ID,
            title: "History item",
            character_name: "aoi",
            message_count: 2,
            is_active: true,
            is_group_chat: false,
            group_character_names: [],
          },
          messages: [
            {
              id: "msg-user",
              session_id: sessionId,
              role: "user",
              content: "Previous question",
              metadata: {},
              branch_index: 0,
              is_active_branch: true,
            },
            {
              id: "msg-assistant",
              session_id: sessionId,
              role: "assistant",
              content: "Previous answer",
              metadata: {},
              branch_index: 0,
              is_active_branch: true,
            },
          ],
        },
      });
      return;
    }

    await route.fulfill({ json: {} });
  });

  await page.goto("/chat");
  await page.getByText("History item").click();

  await expect(page).toHaveURL(new RegExp(`/chat\\?s=${sessionId}$`));
  await expect(page.getByText("Previous question")).toBeVisible();
  await expect(page.getByText("Previous answer")).toBeVisible();
});
