import { appsApiFetch } from "./apps-api";
import type { components } from "./api-types.gen";

// 既存のレスポンスには予備審査の設定が含まれないことがある。
type IntegrationFallbackSettings = {
  integration_fallback_agent_id?: string | null;
  integration_fallback_after_minutes?: number;
};
export type Repository = Omit<
  components["schemas"]["RepositoryResponse"],
  keyof IntegrationFallbackSettings
> & IntegrationFallbackSettings;
export type RepositoryUpdate = components["schemas"]["RepositoryUpdate"] &
  IntegrationFallbackSettings;
type IntegrationReviewer = { id: string; name: string };

export type RepositoryDashboard = components["schemas"]["Dashboard"];
export type RepositoryWork = components["schemas"]["RepositoryWork"];
export type RepositoryChild = components["schemas"]["ChildResponse"];
export const REPOSITORIES_KEY = "/apps/repositories";
export const REPOSITORIES_DASHBOARD_KEY = "/apps/repositories/dashboard";
export const repositoriesApi = {
  list: () => appsApiFetch<Repository[]>(REPOSITORIES_KEY),
  create: (body: components["schemas"]["RepositoryCreate"]) =>
    appsApiFetch<Repository>(REPOSITORIES_KEY, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  update: (id: string, body: RepositoryUpdate) =>
    appsApiFetch<Repository>(`${REPOSITORIES_KEY}/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  integrationReviewers: (id: string) =>
    appsApiFetch<IntegrationReviewer[]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/integration-reviewers`,
      { cache: "no-store" },
    ),
  remove: (id: string) =>
    appsApiFetch<{ success: boolean }>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}`,
      { method: "DELETE" },
    ),
  rescan: (id: string) =>
    appsApiFetch<Repository>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/rescan`,
      { method: "POST" },
    ),
  children: (parentId: string) =>
    appsApiFetch<RepositoryChild[]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(parentId)}/children`,
    ),
  updateChild: (parentId: string, childId: string, excluded: boolean) =>
    appsApiFetch<RepositoryChild>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(parentId)}/children/${encodeURIComponent(childId)}`,
      {
        method: "PATCH",
        body: JSON.stringify({
          excluded,
        } satisfies components["schemas"]["ChildUpdate"]),
      },
    ),
  dashboard: () =>
    appsApiFetch<RepositoryDashboard>(REPOSITORIES_DASHBOARD_KEY),
  get: (id: string) =>
    appsApiFetch<Repository>(`${REPOSITORIES_KEY}/${encodeURIComponent(id)}`),
  detail: (id: string) =>
    appsApiFetch<RepositoryWork>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/work-items`,
    ),
  branches: (id: string) =>
    appsApiFetch<components["schemas"]["ExternalWorkResult"][]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/branches`,
    ),
  externalWork: (id: string) =>
    appsApiFetch<components["schemas"]["ExternalWorkResult"][]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/external-work`,
    ),
  reportWork: (id: string, body: components["schemas"]["ExternalWorkReport"]) =>
    appsApiFetch<components["schemas"]["ExternalWorkResult"]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/external-work`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  linkWork: (id: string, workId: string, taskId: string | null) =>
    appsApiFetch<components["schemas"]["ExternalWorkResult"]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/external-work/${encodeURIComponent(workId)}/link`,
      { method: "POST", body: JSON.stringify({ task_id: taskId }) },
    ),
  externalAction: (
    id: string,
    workId: string,
    action: "integrate" | "cleanup",
  ) =>
    appsApiFetch<components["schemas"]["OperationResult"]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/external-work/${encodeURIComponent(workId)}/${action}`,
      { method: "POST" },
    ),
  closeExternal: (id: string, workId: string, body: components["schemas"]["CloseRequest"]) =>
    appsApiFetch<components["schemas"]["OperationResult"]>(`${REPOSITORIES_KEY}/${encodeURIComponent(id)}/external-work/${encodeURIComponent(workId)}/close`, { method: "POST", body: JSON.stringify(body) }),
  overview: (id: string) =>
    appsApiFetch<components["schemas"]["Overview"]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/overview`,
    ),
  document: (id: string, path: string) =>
    appsApiFetch<components["schemas"]["Content"]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/document?path=${encodeURIComponent(path)}`,
    ),
  log: (id: string, path: string) =>
    appsApiFetch<components["schemas"]["Content"]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/log?path=${encodeURIComponent(path)}`,
    ),
  preview: (id: string) =>
    appsApiFetch<components["schemas"]["Preview"]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/standard/preview`,
      { method: "POST" },
    ),
  apply: (id: string, body: components["schemas"]["ApplyRequest"]) =>
    appsApiFetch<components["schemas"]["ApplyResult"]>(
      `${REPOSITORIES_KEY}/${encodeURIComponent(id)}/standard/apply`,
      { method: "POST", body: JSON.stringify(body) },
    ),
};
