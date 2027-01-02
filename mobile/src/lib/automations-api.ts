import {
  fetchApiForAuthScopeAtServer,
  getConfiguredApiServerFingerprint,
  getCredentialIdentityRevision,
} from "./api-client";
import { getTokenAuthScope, getTokenSnapshot } from "./auth";
import { hasAoiTalkNetworkPath } from "../stores/network";

import type { components } from "../types/api-types.gen";

export type AutomationInput = components["schemas"]["AutomationInput"];
export type Automation = components["schemas"]["AutomationView"];
export type Run = components["schemas"]["AutomationRunView"];
export type Trigger = AutomationInput["trigger"];
export type AutomationList = components["schemas"]["AutomationListResponse"];
export type AutomationHistory =
  components["schemas"]["AutomationHistoryResponse"];
type Scope = { server: string; auth: string; revision: string };
export async function captureAutomationScope(): Promise<Scope> {
  const [server, snapshot, revision] = await Promise.all([
    getConfiguredApiServerFingerprint(),
    getTokenSnapshot(),
    getCredentialIdentityRevision(),
  ]);
  return { server, auth: getTokenAuthScope(snapshot.token), revision };
}
async function check(scope: Scope) {
  if (!hasAoiTalkNetworkPath())
    throw new Error("オフラインです。接続後に再試行してください。");
  const current = await captureAutomationScope();
  if (
    current.server !== scope.server ||
    current.auth !== scope.auth ||
    current.revision !== scope.revision
  )
    throw new Error(
      "接続先またはログイン状態が変更されました。再読み込みしてください。",
    );
}
export async function automationRequest<T>(
  scope: Scope,
  path: string,
  options: RequestInit = {},
): Promise<T> {
  await check(scope);
  const result = await fetchApiForAuthScopeAtServer<T>(
    scope.auth,
    scope.server,
    `/api/automations${path}`,
    options,
  );
  await check(scope);
  return result;
}
export function jsonRequest(method: string, data?: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    ...(data === undefined ? {} : { body: JSON.stringify(data) }),
  };
}
