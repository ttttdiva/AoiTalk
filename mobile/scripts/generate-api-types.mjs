#!/usr/bin/env node
/**
 * Generate the legacy client comparison types from the shared OpenAPI artifact.
 *
 * The backend schema is deliberately read from contracts/openapi rather than
 * copied from frontend/openapi.json.  This keeps native and web clients on one
 * backend contract while allowing each client to own its generated output.
 */
import { readFileSync, writeFileSync, existsSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const mobileRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = resolve(mobileRoot, "..");
const args = process.argv.slice(2);

function option(name, fallback) {
  const index = args.indexOf(name);
  if (index < 0) return fallback;
  const value = args[index + 1];
  if (!value || value.startsWith("--")) {
    throw new Error(`${name} requires a value`);
  }
  return value;
}

const input = resolve(repoRoot, option("--input", "contracts/openapi/fastapi.json"));
const output = resolve(mobileRoot, option("--output", "src/types/api-types.gen.ts"));
// An isolated checkout can reuse the same installed generator without
// installing a second legacy application or altering its inputs and outputs.
const packageEntry = resolve(
  option("--tool-root", repoRoot),
  "frontend/node_modules/openapi-typescript/dist/index.mjs",
);

if (!existsSync(input)) {
  throw new Error(
    `OpenAPI source not found: ${input}. Run scripts/generate_openapi.py --canonical-only first.`,
  );
}
if (!existsSync(packageEntry)) {
  throw new Error(
    `openapi-typescript is not installed at ${packageEntry}; install frontend dependencies first.`,
  );
}

const schema = JSON.parse(readFileSync(input, "utf8"));
// 任意モジュール(個人版の機能・会話の担当)の経路と型は共有契約に無いので、照合用の型には足し戻す。
// 全量を一度に生成した場合と同じ並びにする。
const sorted = (value) => Object.fromEntries(Object.entries(value).sort(([a], [b]) => (a < b ? -1 : 1)));
for (const name of ["personal-features.json", "characters.json"]) {
  const extra = resolve(dirname(input), name);
  if (!existsSync(extra)) continue;
  const part = JSON.parse(readFileSync(extra, "utf8"));
  for (const [path, item] of Object.entries(part.paths)) {
    schema.paths[path] = sorted({ ...schema.paths[path], ...item });
  }
  schema.paths = sorted(schema.paths);
  schema.components.schemas = sorted({ ...schema.components.schemas, ...part.components.schemas });
}
const { default: openapiTS, astToString } = await import(pathToFileURL(packageEntry));
const ast = await openapiTS(schema, { silent: true });
const generated = astToString(ast);
const header = `/**
 * =====================================================================
 * 自動生成ファイル — 手編集禁止
 * ---------------------------------------------------------------------
 * contracts/openapi/fastapi.json から openapi-typescript により生成された
 * 旧 Mobile との照合用の型定義です。API 型を変更する場合は backend の
 * Pydantic/OpenAPI と共有正本を更新し、このスクリプトを再実行してください。
 *
 * 再生成: cd mobile && npm run api:typegen
 * =====================================================================
 */
`;

writeFileSync(output, `${header}${generated.trimEnd()}\n`, "utf8");
console.log(`Mobile API types written to ${output}`);
