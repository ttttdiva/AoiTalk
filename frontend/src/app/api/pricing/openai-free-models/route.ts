import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { NextResponse } from "next/server";
import { getSession } from "@/lib/auth";
import { parseOpenAiFreeModels } from "@/lib/openai-free-models";

/**
 * The OpenAI models the free quota (data-sharing incentive) covers: every id in `free_incentive_groups` of
 * `config/pricing_catalog.json`, the file the backend checks each free send against
 * (`complimentary_model_group`, exact id match). The backend API does not return the list, so it is read here
 * from the same file. Anything unreadable is an error: the pickers then offer no OpenAI 無料枠 route at all.
 */
function catalogPaths(): string[] {
  return Array.from(new Set([
    process.env.AOITALK_PRICING_CATALOG_PATH,
    resolve(/* turbopackIgnore: true */ process.cwd(), "../config/pricing_catalog.json"),
    resolve(/* turbopackIgnore: true */ process.cwd(), "config/pricing_catalog.json"),
  ].filter((item): item is string => Boolean(item))));
}

export async function GET() {
  const user = await getSession();
  if (!user) return NextResponse.json({ detail: "認証が必要です" }, { status: 401 });
  for (const path of catalogPaths()) {
    let raw: string;
    try {
      raw = await readFile(path, "utf8");
    } catch {
      continue;
    }
    try {
      const doc = JSON.parse(raw) as { version?: unknown; free_incentive_groups?: unknown };
      const models = parseOpenAiFreeModels(doc.free_incentive_groups);
      if (!models) break;
      return NextResponse.json(
        { models, catalog_version: typeof doc.version === "string" ? doc.version : null },
        { headers: { "Cache-Control": "no-store" } },
      );
    } catch {
      break;
    }
  }
  return NextResponse.json({ detail: "料金カタログの無料枠の対象を読み込めませんでした" }, { status: 503 });
}
