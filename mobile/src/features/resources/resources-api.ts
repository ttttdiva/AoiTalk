import { fetchApiAtServerFingerprint } from "../../lib/api-client";
import type { components, paths } from "../../types/api-types.gen";
export type Hold = components["schemas"]["Hold"];
export type Resource = components["schemas"]["ResourceView"];
export type ResourceList = paths["/api/resources"]["get"]["responses"][200]["content"]["application/json"];
export type ResourceHistory = paths["/api/resources/{resource_id}/history"]["get"]["responses"][200]["content"]["application/json"][number];
const path = (id: string) => `/api/resources/${encodeURIComponent(id)}`;
export const resourcesApi = {
  list: (server: string, signal?: AbortSignal) =>
    fetchApiAtServerFingerprint<ResourceList>(server, "/api/resources", {
      signal,
    }),
  history: (server: string, id: string, signal?: AbortSignal) =>
    fetchApiAtServerFingerprint<ResourceHistory[]>(
      server,
      `${path(id)}/history?hours=24`,
      { signal },
    ),
  forceRelease: (
    server: string,
    id: string,
    holdId: string,
    operationId: string,
  ) =>
    fetchApiAtServerFingerprint<unknown>(
      server,
      `${path(id)}/holds/${encodeURIComponent(holdId)}/force-release`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          operation_id: operationId,
          reason: "管理者による強制返却",
        }),
      },
    ),
};
