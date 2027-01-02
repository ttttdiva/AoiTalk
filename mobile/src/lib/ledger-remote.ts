import { fetchApiForAuthScopeAtServer, getBaseUrl, getConfiguredApiServerFingerprint, getCredentialIdentityRevision } from "./api-client";
import { getTokenAuthScope, getTokenSnapshot } from "./auth";
import { nativeMultipartUpload, type NativeMultipartFile } from "./native-multipart";
import { sendWithTransportAuth } from "./transport-auth";
import type { components } from "../types/api-types.gen";

export async function captureLedgerScope() {
  const [snapshot, server, revision] = await Promise.all([getTokenSnapshot(), getConfiguredApiServerFingerprint(), getCredentialIdentityRevision()]);
  if (!snapshot.token) throw new Error("ログインが必要です");
  return { server, auth: getTokenAuthScope(snapshot.token), revision };
}
export type LedgerScope = Awaited<ReturnType<typeof captureLedgerScope>>;

async function assertScope(scope: LedgerScope, signal?: AbortSignal) {
  const current = await captureLedgerScope();
  if (signal?.aborted || current.server !== scope.server || current.auth !== scope.auth || current.revision !== scope.revision) {
    throw new Error("接続先またはログイン状態が変更されました");
  }
}

export async function saveLedgerAccent(scope: LedgerScope, accent_color: string, signal?: AbortSignal) {
  await assertScope(scope, signal);
  const data = await fetchApiForAuthScopeAtServer<components["schemas"]["LedgerPreferences"]>(
    scope.auth, scope.server, "/api/docs/supertag-apps/ledger/preferences",
    { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ accent_color }), signal },
  );
  await assertScope(scope, signal);
  return data.accent_color;
}

export async function uploadLedgerReceipt(scope: LedgerScope, entryId: string, file: NativeMultipartFile, signal?: AbortSignal) {
  await assertScope(scope, signal);
  const base = await getBaseUrl();
  await assertScope(scope, signal);
  const url = base + "/api/docs/supertag-apps/ledger/entries/" + encodeURIComponent(entryId) + "/receipts";
  const response = await sendWithTransportAuth(url, { primaryBaseUrl: scope.server, targetBaseUrl: base, signal },
    (headers) => nativeMultipartUpload({ url, headers, file, signal }));
  await assertScope(scope, signal);
  if (!response.ok) throw new Error("レシートを保存できませんでした (" + response.status + ")。未同期の明細は同期後にお試しください。");
}
