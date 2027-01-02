const preset = require("jest-expo/jest-preset");

const transform = { ...preset.transform };
const babelKey = "\\.[jt]sx?$";
const babelOptions = Array.isArray(transform[babelKey])
  ? transform[babelKey][1]
  : {};
transform["^.+\\.mjs$"] = ["babel-jest", { ...babelOptions }];

module.exports = {
  ...preset,
  rootDir: __dirname,
  transform,
  // 画面全体を描画する統合試験が多く、全件の直列実行では既定の 5000ms 近くかかる
  // 試験がある。実行ホストが混むと中身が正しくても時間切れになるため余裕を持たせる。
  // 期待値が満たされない場合は waitFor 側の時間切れで従来どおり早く失敗する。
  testTimeout: 30_000,
  setupFiles: [...(preset.setupFiles || []), "<rootDir>/jest.setup.js"],
  testMatch: [
    "**/__tests__/**/*.test.ts",
    "**/__tests__/**/*.test.tsx",
  ],
  modulePaths: ["<rootDir>/node_modules"],
  moduleNameMapper: {
    ...(preset.moduleNameMapper || {}),
    "^@aoi-talk/mobile-gateway-auth$":
      "<rootDir>/vendor/mobile-gateway/index.mjs",
    "^@babel/runtime/(.*)$": "<rootDir>/node_modules/@babel/runtime/$1",
  },
};
