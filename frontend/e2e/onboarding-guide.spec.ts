import { resolve } from "node:path";
import * as esbuild from "esbuild";
import { expect, test, type BrowserContext, type Page } from "@playwright/test";
import { ONBOARDING_GUIDE_SYNC_STORAGE_KEY } from "../src/lib/onboarding-guide/sync";

const FIXTURE_ORIGIN = "http://onboarding-fixture.test";

type GuideState = {
  version: number;
  completed: boolean;
  skipped: boolean;
  current_step: number;
  updated_at: string | null;
};

type UserRecord = {
  id: string;
  username: string;
  password_reset_required: boolean;
  guide: GuideState;
};

function defaultGuide(): GuideState {
  return {
    version: 1,
    completed: false,
    skipped: false,
    current_step: 0,
    updated_at: null,
  };
}

let appBundle = "";

test.beforeAll(async () => {
  const frontendDir = resolve(__dirname, "..");
  const entry = resolve(__dirname, "fixtures/onboarding-guide-entry.tsx");
  const result = await esbuild.build({
    entryPoints: [entry],
    bundle: true,
    write: false,
    format: "esm",
    platform: "browser",
    target: "es2022",
    jsx: "automatic",
    alias: { "@": resolve(frontendDir, "src") },
    define: {
      "process.env.NODE_ENV": '"production"',
      "process.env.NEXT_PUBLIC_BASE_PATH": '""',
    },
  });
  appBundle = result.outputFiles[0]?.text ?? "";
  expect(appBundle.length).toBeGreaterThan(0);
});

function fixtureHtml(): string {
  return `<!doctype html>
<html lang="ja">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>AoiTalk Onboarding Guide Fixture</title>
  <style>
    :root { --primary: #3b82f6; }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { background: #0f172a; color: #f8fafc; font-family: system-ui, sans-serif; }
    .pointer-events-none { pointer-events: none; }
    .pointer-events-auto { pointer-events: auto; }
    .fixed { position: fixed; }
    .inset-0 { top: 0; right: 0; bottom: 0; left: 0; }
    .h-full { height: 100%; }
    .w-full { width: 100%; }
    .z-\\[45\\] { z-index: 45; }
    .z-\\[46\\] { z-index: 46; }
    .z-50 { z-index: 50; }
    .bg-card { background: #1e293b; }
    .bg-popover { background: #1e293b; }
    .text-card-foreground { color: #f8fafc; }
    .text-popover-foreground { color: #f8fafc; }
    .text-foreground { color: #f8fafc; }
    .text-muted-foreground { color: #cbd5e1; }
    .border { border: 1px solid #334155; }
    .rounded-xl { border-radius: 12px; }
    .rounded-\\[10px\\] { border-radius: 10px; }
    .border-2 { border: 2px solid #3b82f6; }
    .w-\\[min\\(340px\\,calc\\(100vw-24px\\)\\)\\] { width: min(340px, calc(100vw - 24px)); }
    .flex { display: flex; }
    .items-center { align-items: center; }
    .items-start { align-items: flex-start; }
    .justify-between { justify-content: space-between; }
    .gap-2 { gap: 8px; }
    .gap-1\\.5 { gap: 6px; }
    .px-4 { padding-left: 16px; padding-right: 16px; }
    .py-3 { padding-top: 12px; padding-bottom: 12px; }
    .py-2\\.5 { padding-top: 10px; padding-bottom: 10px; }
    .space-y-3 > * + * { margin-top: 12px; }
    .space-y-1 > * + * { margin-top: 4px; }
    .h-7 { height: 28px; }
    .size-7 { width: 28px; height: 28px; }
    .px-2 { padding-left: 8px; padding-right: 8px; }
    .px-2\\.5 { padding-left: 10px; padding-right: 10px; }
    .px-3 { padding-left: 12px; padding-right: 12px; }
    button { font: inherit; }
  </style>
</head>
<body>
  <div id="root"></div>
  <script type="module" src="/app.js"></script>
</body>
</html>`;
}

/**
 * サーバー側ユーザー設定（/api/users/me/settings）のインメモリ正本。
 * 複数の BrowserContext（別端末相当）および同一 BrowserContext の複数タブで共有する。
 */
function createMockBackend(initialUsers: UserRecord[]) {
  const users = new Map<string, UserRecord>(
    initialUsers.map((u) => [u.id, { ...u, guide: { ...u.guide } }]),
  );
  const patchHistory: Array<{ userId: string; payload: Record<string, unknown> }> = [];
  let stampCounter = 0;

  async function attachContext(context: BrowserContext, initialUserId: string | null) {
    let activeUserId = initialUserId;

    await context.route("**/*", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.hostname !== "onboarding-fixture.test") {
        await route.abort("blockedbyclient");
        return;
      }

      if (url.pathname === "/" || url.pathname === "/chat") {
        await route.fulfill({
          contentType: "text/html; charset=utf-8",
          body: fixtureHtml(),
        });
        return;
      }

      if (url.pathname === "/app.js") {
        await route.fulfill({
          contentType: "text/javascript; charset=utf-8",
          body: appBundle,
        });
        return;
      }

      if (url.pathname === "/api/auth/status") {
        const user = activeUserId ? users.get(activeUserId) ?? null : null;
        await route.fulfill({
          json: user
            ? {
                authenticated: true,
                user: {
                  id: user.id,
                  username: user.username,
                  password_reset_required: user.password_reset_required,
                },
              }
            : { authenticated: false, user: null },
        });
        return;
      }

      if (url.pathname === "/api/auth/logout" && request.method() === "POST") {
        activeUserId = null;
        await route.fulfill({
          json: { local_session_cleared: true, global_revocation: true },
        });
        return;
      }

      if (url.pathname === "/api/users/me/settings") {
        const user = activeUserId ? users.get(activeUserId) ?? null : null;
        if (!user) {
          await route.fulfill({ status: 401, json: { detail: "認証が必要です" } });
          return;
        }
        if (request.method() === "GET") {
          const settings =
            user.guide.updated_at !== null
              ? { onboarding_guide: { ...user.guide } }
              : {};
          await route.fulfill({
            headers: { "cache-control": "no-store" },
            json: {
              settings,
              onboarding_guide: { ...user.guide },
            },
          });
          return;
        }
        if (request.method() === "PATCH") {
          const body = request.postDataJSON() as Record<string, unknown>;
          patchHistory.push({ userId: user.id, payload: body });
          const incoming = body.onboarding_guide as Record<string, unknown> | undefined;
          if (incoming && typeof incoming === "object") {
            if ("updated_at" in incoming) {
              await route.fulfill({
                status: 422,
                json: { detail: "onboarding_guide has unsupported fields: updated_at" },
              });
              return;
            }
            stampCounter += 1;
            user.guide = {
              version:
                typeof incoming.version === "number"
                  ? incoming.version
                  : user.guide.version,
              completed:
                typeof incoming.completed === "boolean"
                  ? incoming.completed
                  : user.guide.completed,
              skipped:
                typeof incoming.skipped === "boolean"
                  ? incoming.skipped
                  : user.guide.skipped,
              current_step:
                typeof incoming.current_step === "number"
                  ? incoming.current_step
                  : user.guide.current_step,
              updated_at: `2026-12-06T12:00:${String(stampCounter).padStart(2, "0")}Z`,
            };
          }
          await route.fulfill({
            headers: { "cache-control": "no-store" },
            json: {
              settings: { onboarding_guide: { ...user.guide } },
              onboarding_guide: { ...user.guide },
            },
          });
          return;
        }
      }

      await route.fulfill({ status: 404, body: "not found" });
    });

    return {
      setActiveUser(userId: string | null) {
        activeUserId = userId;
      },
    };
  }

  return {
    users,
    patchHistory,
    attachContext,
  };
}

async function openFixture(page: Page) {
  await page.goto(`${FIXTURE_ORIGIN}/chat`, { waitUntil: "domcontentloaded" });
}

test.describe("Web初回操作ガイド（実ブラウザ検証）", () => {
  test("初回表示・暗幕と強調領域の実操作・前後移動・永続完了を検証する", async ({
    browser,
  }) => {
    const backend = createMockBackend([
      {
        id: "user-alpha",
        username: "alpha",
        password_reset_required: false,
        guide: defaultGuide(),
      },
    ]);

    const context = await browser.newContext({
      viewport: { width: 1280, height: 720 },
    });
    await backend.attachContext(context, "user-alpha");
    const page = await context.newPage();

    try {
      await openFixture(page);

      const card = page.getByTestId("onboarding-guide-card");
      await expect(card).toBeVisible();
      await expect(page.getByTestId("onboarding-guide-backdrop")).toBeVisible();
      await expect(page.getByTestId("onboarding-guide-spotlight")).toBeVisible();
      await expect(page.getByTestId("onboarding-guide-progress")).toHaveText("1 / 4");
      await expect(card.getByRole("button", { name: "戻る" })).toBeDisabled();

      // Step 1: 強調されたワークスペースナビをガイド表示中にそのままクリックできる
      await page.getByRole("button", { name: "タスク", exact: true }).click();
      await expect(page.getByTestId("active-workspace")).toContainText("タスク");
      await expect(card).toBeVisible();

      // Step 2: 次へ -> 検索ボタンを実操作してコマンドパレットを開閉できる
      await card.getByRole("button", { name: "次へ" }).click();
      await expect(page.getByTestId("onboarding-guide-progress")).toHaveText("2 / 4");
      await page.getByRole("button", { name: "検索・コマンドパレットを開く" }).click();
      await expect(page.getByTestId("command-palette-dialog")).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(page.getByTestId("command-palette-dialog")).toBeHidden();
      // 別ダイアログの Escape 後にガイド自体は開いたまま
      await expect(card).toBeVisible();

      // 戻るで Step 1 へ戻れる
      await card.getByRole("button", { name: "戻る" }).click();
      await expect(page.getByTestId("onboarding-guide-progress")).toHaveText("1 / 4");

      // Step 2 -> Step 3: AoiDots ボタンを実操作できる
      await card.getByRole("button", { name: "次へ" }).click();
      await expect(page.getByTestId("onboarding-guide-progress")).toHaveText("2 / 4");
      await card.getByRole("button", { name: "次へ" }).click();
      await expect(page.getByTestId("onboarding-guide-progress")).toHaveText("3 / 4");
      await page.getByTestId("aoidots-toggle").click();
      await expect(page.getByTestId("aoidots-toggle")).toHaveAttribute(
        "data-aoidots-open",
        "true",
      );
      await expect(page.getByTestId("aoidots-panel")).toBeVisible();

      // Step 4: 完了で永続化され、再読み込みしても再表示されない
      await card.getByRole("button", { name: "次へ" }).click();
      await expect(page.getByTestId("onboarding-guide-progress")).toHaveText("4 / 4");
      await card.getByRole("button", { name: "完了" }).click();
      await expect(card).toHaveCount(0);

      expect(backend.users.get("user-alpha")?.guide.completed).toBe(true);
      expect(backend.users.get("user-alpha")?.guide.skipped).toBe(false);

      await page.reload({ waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("fixture-shell")).toBeVisible();
      await expect(card).toHaveCount(0);
    } finally {
      await context.close();
    }
  });

  test("閉じるは一時非表示で再開し、スキップは永続的に非表示にする", async ({
    browser,
  }) => {
    const backend = createMockBackend([
      {
        id: "user-beta",
        username: "beta",
        password_reset_required: false,
        guide: defaultGuide(),
      },
    ]);

    const context = await browser.newContext({
      viewport: { width: 1280, height: 720 },
    });
    await backend.attachContext(context, "user-beta");
    const page = await context.newPage();

    try {
      await openFixture(page);
      const card = page.getByTestId("onboarding-guide-card");
      await expect(card).toBeVisible();

      // Step 2 へ進めてから、閉じるボタンの aria-label と「？」ヘルプを確認し「閉じる」
      await card.getByRole("button", { name: "次へ" }).click();
      await expect(page.getByTestId("onboarding-guide-progress")).toHaveText("2 / 4");
      const closeButton = card.getByRole("button", {
        name: "閉じる（今だけ非表示・次回ログイン時にまた表示）",
      });
      await expect(closeButton).toBeVisible();
      expect(await closeButton.getAttribute("title")).toBeNull();
      await card.getByRole("button", { name: "ガイドの操作の説明" }).click();
      await expect(
        page.getByText(/再読み込みや次回ログインで続きから表示します/),
      ).toBeVisible();
      await closeButton.click();
      await expect(card).toHaveCount(0);

      expect(backend.users.get("user-beta")?.guide.completed).toBe(false);
      expect(backend.users.get("user-beta")?.guide.skipped).toBe(false);
      expect(backend.users.get("user-beta")?.guide.current_step).toBe(1);

      // 再読み込みすると保存済みステップ（2 / 4）から再開する
      await page.reload({ waitUntil: "domcontentloaded" });
      await expect(card).toBeVisible();
      await expect(page.getByTestId("onboarding-guide-progress")).toHaveText("2 / 4");

      // 「スキップ」でサーバーへ skipped:true を永続化する
      await card.getByRole("button", { name: "スキップ" }).click();
      await expect(card).toHaveCount(0);
      expect(backend.users.get("user-beta")?.guide.skipped).toBe(true);

      await page.reload({ waitUntil: "domcontentloaded" });
      await expect(page.getByTestId("fixture-shell")).toBeVisible();
      await expect(card).toHaveCount(0);
    } finally {
      await context.close();
    }
  });

  test("初期パスワード変更必須時は干渉せず、別ユーザー切替・ログアウトで状態が分離される", async ({
    browser,
  }) => {
    const backend = createMockBackend([
      {
        id: "user-reset",
        username: "resetuser",
        password_reset_required: true,
        guide: defaultGuide(),
      },
      {
        id: "user-one",
        username: "userone",
        password_reset_required: false,
        guide: defaultGuide(),
      },
      {
        id: "user-two",
        username: "usertwo",
        password_reset_required: false,
        guide: defaultGuide(),
      },
    ]);

    const context = await browser.newContext({
      viewport: { width: 1280, height: 720 },
    });
    const session = await backend.attachContext(context, "user-reset");
    const page = await context.newPage();

    try {
      // 1. 初期パスワード変更必須中は操作ガイドを出さない
      await openFixture(page);
      await expect(page.getByTestId("password-reset-banner")).toBeVisible();
      await expect(page.getByTestId("onboarding-guide-card")).toHaveCount(0);

      // 2. ユーザー1がスキップしてログアウト
      session.setActiveUser("user-one");
      await openFixture(page);
      const card = page.getByTestId("onboarding-guide-card");
      await expect(card).toBeVisible();
      await card.getByRole("button", { name: "スキップ" }).click();
      await expect(card).toHaveCount(0);

      // localStorage に完了・スキップの共有フラグが残っていないこと
      const storageDump = await page.evaluate((key) => {
        const result: Record<string, string> = {};
        for (let i = 0; i < localStorage.length; i += 1) {
          const k = localStorage.key(i);
          if (k) result[k] = localStorage.getItem(k) ?? "";
        }
        return { all: result, syncKey: key };
      }, ONBOARDING_GUIDE_SYNC_STORAGE_KEY);
      expect(JSON.stringify(storageDump.all)).not.toContain("completed");
      expect(JSON.stringify(storageDump.all)).not.toContain("skipped");

      // ユーザーメニューからログアウト
      await page.getByRole("button", { name: "ユーザーメニューを開く" }).click();
      await page.getByRole("menuitem", { name: "ログアウト" }).click();
      await expect(page.getByTestId("fixture-login-screen")).toBeVisible();

      // 3. 同一ブラウザで別ユーザー2がログイン -> ユーザー2には初回ガイドが表示される
      session.setActiveUser("user-two");
      await openFixture(page);
      await expect(card).toBeVisible();
      await expect(page.getByTestId("onboarding-guide-progress")).toHaveText("1 / 4");
    } finally {
      await context.close();
    }
  });

  test("同時タブ同期と別端末相当のサーバー状態同期、および狭幅ビューポート配置を検証する", async ({
    browser,
  }) => {
    const backend = createMockBackend([
      {
        id: "user-multi",
        username: "multi",
        password_reset_required: false,
        guide: defaultGuide(),
      },
      {
        id: "user-device",
        username: "device",
        password_reset_required: false,
        guide: defaultGuide(),
      },
    ]);

    // 1. 同時タブ（同一 BrowserContext の 2 タブ）
    const sharedContext = await browser.newContext({
      viewport: { width: 1280, height: 720 },
    });
    await backend.attachContext(sharedContext, "user-multi");
    const tab1 = await sharedContext.newPage();
    const tab2 = await sharedContext.newPage();

    // 2. 別端末相当（独立した 2 つの BrowserContext）
    const device1Context = await browser.newContext({
      viewport: { width: 390, height: 844 },
    });
    const device2Context = await browser.newContext({
      viewport: { width: 1280, height: 720 },
    });
    await backend.attachContext(device1Context, "user-device");
    await backend.attachContext(device2Context, "user-device");
    const device1Page = await device1Context.newPage();
    const device2Page = await device2Context.newPage();

    try {
      await openFixture(tab1);
      await openFixture(tab2);
      await expect(tab1.getByTestId("onboarding-guide-progress")).toHaveText("1 / 4");
      await expect(tab2.getByTestId("onboarding-guide-progress")).toHaveText("1 / 4");

      // Tab 1 で次へ -> Tab 2 もサーバー再取得して 2 / 4 へ同期される
      await tab1.getByTestId("onboarding-guide-card").getByRole("button", { name: "次へ" }).click();
      await expect(tab1.getByTestId("onboarding-guide-progress")).toHaveText("2 / 4");
      await expect(tab2.getByTestId("onboarding-guide-progress")).toHaveText("2 / 4");

      // Tab 1 でスキップ -> Tab 2 も自動的に閉じる
      await tab1.getByTestId("onboarding-guide-card").getByRole("button", { name: "スキップ" }).click();
      await expect(tab1.getByTestId("onboarding-guide-card")).toHaveCount(0);
      await expect(tab2.getByTestId("onboarding-guide-card")).toHaveCount(0);

      // 別端末1（狭幅 390x844）で表示位置が画面外にはみ出さないことを確認
      await openFixture(device1Page);
      const mobileCard = device1Page.getByTestId("onboarding-guide-card");
      await expect(mobileCard).toBeVisible();
      const box = await mobileCard.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.y).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(390);
      expect(box!.y + box!.height).toBeLessThanOrEqual(844);

      // 別端末2 でガイドをスキップ -> 端末1 でタブ復帰イベント時にサーバー正本を再取得して閉じる
      await openFixture(device2Page);
      await device2Page.getByTestId("onboarding-guide-card").getByRole("button", { name: "スキップ" }).click();
      await expect(device2Page.getByTestId("onboarding-guide-card")).toHaveCount(0);

      await device1Page.evaluate(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await expect(mobileCard).toHaveCount(0);
    } finally {
      await sharedContext.close();
      await device1Context.close();
      await device2Context.close();
    }
  });
});
