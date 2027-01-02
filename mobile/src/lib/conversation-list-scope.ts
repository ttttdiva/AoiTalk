import { getAuthScopeRevision, getCachedToken, getToken, getTokenAuthScope } from "./auth";
import { getConfiguredApiServerFingerprint } from "./api-client";
import { getNetworkEndpointRoutingRevision } from "./connection-routing";

/** Fence a multi-page history fetch and its eventual SQLite commit to its actor. */
export async function captureConversationListScope() {
  const revision = getAuthScopeRevision();
  const routingRevision = getNetworkEndpointRoutingRevision();
  const token = await getToken();
  const actor = getTokenAuthScope(token);
  const server = await getConfiguredApiServerFingerprint();
  const assertSync = () => {
    if (getAuthScopeRevision() !== revision || getNetworkEndpointRoutingRevision() !== routingRevision || getTokenAuthScope(getCachedToken()) !== actor) {
      throw new Error("会話一覧の取得中にアカウントまたは接続先が変わりました。");
    }
  };
  const assertCurrent = async () => {
    assertSync();
    const currentToken = await getToken();
    const currentServer = await getConfiguredApiServerFingerprint();
    assertSync();
    if (getTokenAuthScope(currentToken) !== actor || currentServer !== server) {
      throw new Error("会話一覧の取得中にアカウントまたは接続先が変わりました。");
    }
  };
  assertSync();
  return { assertCurrent, assertSync };
}
