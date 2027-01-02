import { defineConfig } from "@playwright/test";
import { resolve } from "node:path";

/**
 * ユーザー別初回操作ガイドの実ブラウザ（Chromium）検証用 Playwright 設定。
 * 本番・検証 DB を変更せず、本番クライアント実装をバンドルしたフィクスチャ上で
 * DOM 計測・スポットライト操作・複数タブ同期・別端末同期を実測する。
 */
export default defineConfig({
  testDir: "./e2e",
  testMatch: "onboarding-guide.spec.ts",
  outputDir: resolve(__dirname, "test-results/onboarding-guide"),
  reporter: "line",
  workers: 1,
  use: {
    browserName: "chromium",
    headless: true,
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
  },
});
