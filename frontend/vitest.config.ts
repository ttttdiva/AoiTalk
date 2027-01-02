import path from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// 親プロセスから継承された公開ベースパス（例: "/at"）が既定状態の単体テストへ干渉しないよう初期化する。
// ベースパス付きの挙動を検証するテストは各テスト内で vi.stubEnv("NEXT_PUBLIC_BASE_PATH", ...) を使用する。
delete process.env.NEXT_PUBLIC_BASE_PATH;
delete process.env.AOITALK_PUBLIC_BASE_PATH;

export default defineConfig({
  plugins: [react()],
  test: {
    // 既定は既存の node 環境ユニットテスト（src/**/__tests__/**/*.test.ts）。
    // コンポーネントの描画テスト（*.test.tsx）は各ファイル先頭の
    // `// @vitest-environment jsdom` コメントで個別に jsdom を選択する。
    environment: "node",
    // 800 超のファイルを並列実行すると jsdom の描画テストが既定の 5 秒を超えて偶発的に失敗する
    // （単体実行では全通過）。検証経路ごとの結果の揺れを避けるため上限だけを広げる。
    testTimeout: 20_000,
    setupFiles: ["src/__tests__/setup-component-tests.ts"],
    include: [
      "src/**/__tests__/**/*.test.ts",
      "src/**/__tests__/**/*.test.tsx",
      // Keep focused feature tests next to their implementation while also
      // retaining the historical __tests__ convention.
      "src/**/*.test.ts",
      "src/**/*.test.tsx",
    ],
  },
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "src"),
    },
  },
});
