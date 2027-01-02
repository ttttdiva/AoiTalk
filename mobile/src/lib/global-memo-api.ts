import { fetchApiForAuthScopeAtServer, getConfiguredApiServerFingerprint } from "./api-client";

const MEMO_PATH = "/api/explorer/memo";

/** WebUI と同じユーザー単位のメモ。編集中に接続先やアカウントを切り替えない。 */
export async function openGlobalMemo(userId: string, serverFingerprint?: string | null) {
  const scope = `auth:${userId}`;
  const server = serverFingerprint ?? await getConfiguredApiServerFingerprint();
  const result = await fetchApiForAuthScopeAtServer<{ success: boolean; content: string }>(
    scope, server, MEMO_PATH,
  );
  if (!result.success || typeof result.content !== "string") {
    throw new Error("メモを読み込めませんでした。");
  }
  return {
    content: result.content,
    async save(content: string) {
      const response = await fetchApiForAuthScopeAtServer<{ success: boolean }>(
        scope, server, MEMO_PATH, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content }),
        },
      );
      if (!response.success) throw new Error("メモを保存できませんでした。");
    },
  };
}
