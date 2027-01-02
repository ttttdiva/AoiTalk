import { agentRequest } from "@/lib/agents-api";
import type { components } from "@/lib/api-types.gen";
export type Person = components["schemas"]["Person"];
export type Named = components["schemas"]["Named"];
export type Step = components["schemas"]["Step"];
export type Hold = components["schemas"]["Hold"];
export type QueueItem = components["schemas"]["Waiter"];
export type Resource = components["schemas"]["ResourceView"];
export type ResourceList = components["schemas"]["ResourceList"];
export type ResourceHistory = components["schemas"]["HistoryEntry"];
const path = (id: string) => `/api/resources/${encodeURIComponent(id)}`;
export const resourcesApi = {
  list: () => agentRequest<ResourceList>("/api/resources"),
  history: (id: string) =>
    agentRequest<ResourceHistory[]>(`${path(id)}/history?hours=24`),
  forceRelease: (id: string, holdId: string, operationId: string) =>
    agentRequest<{ state: string }>(
      `${path(id)}/holds/${encodeURIComponent(holdId)}/force-release`,
      "POST",
      { operation_id: operationId, reason: "管理者による強制返却" },
    ),
};
