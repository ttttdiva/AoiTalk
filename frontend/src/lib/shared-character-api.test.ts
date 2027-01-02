import { afterEach, expect, it, vi } from "vitest";
import { sharedCharacterApi } from "./shared-character-api";
afterEach(() => { vi.restoreAllMocks(); sharedCharacterApi.resetContext(); });
const response = (data: unknown, owner: string) => new Response(JSON.stringify(data), { headers: { "x-shared-character-owner-id": owner } });
it("context と応答の所有者が一致する場合のみ返す", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response({ owner_user_id: "owner" }, "owner")).mockResolvedValueOnce(response({ revision: {} }, "owner"));
  const result = await sharedCharacterApi.revision("a/b"); expect(result.ownerUserId).toBe("owner");
  expect(fetcher.mock.calls[1][0]).toBe("/api/python-proxy/shared-characters/revisions/a%2Fb");
});
it("異なる所有者の応答を拒否する", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response({ owner_user_id: "owner" }, "owner")).mockResolvedValueOnce(response({}, "other"));
  await expect(sharedCharacterApi.list()).rejects.toThrow("所有者が一致しません");
});
it("所有者ヘッダーがない場合は拒否する", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}")); await expect(sharedCharacterApi.context()).rejects.toThrow("所有者ヘッダー");
});

it("一覧と複数操作で context は一度だけ取得する", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response({ owner_user_id: "owner" }, "owner")).mockImplementation(async () => response({}, "owner"));
  await Promise.all([sharedCharacterApi.list(), sharedCharacterApi.list(), sharedCharacterApi.revision("a")]);
  expect(fetcher).toHaveBeenCalledTimes(4);
  expect(fetcher.mock.calls.filter(([url]) => String(url).endsWith("/context"))).toHaveLength(1);
});
it("競合を日本語で表示する", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response({ owner_user_id: "owner" }, "owner")).mockResolvedValueOnce(new Response(JSON.stringify({ detail: "expected_revision mismatch" }), { status: 409 }));
  await expect(sharedCharacterApi.withdraw("a")).rejects.toThrow("他で更新されています。再読込してから編集してください");
});
it("別ユーザーの共有リンク操作の403は、日本語の案内だけを示して英語やステータス名を出さない", async () => {
  const guidance = "この共有キャラクターは別のユーザーが管理しています。";
  vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response(JSON.stringify({ detail: guidance }), { status: 403 }));
  await expect(sharedCharacterApi.unlink("char")).rejects.toThrow(new Error(guidance));
  vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response(JSON.stringify({ detail: "Forbidden" }), { status: 403 }));
  await expect(sharedCharacterApi.apply("char", "rev")).rejects.toThrow(new Error("この操作を行う権限がありません"));
});
