import { fetchApi } from "./api-client";
import type { components } from "../types/api-types.gen";
export type CampaignStatus = components["schemas"]["CampaignStatus"];
export type CampaignUpdate = components["schemas"]["CampaignUpdate"];
export const hiapiApi = {
  get: () => fetchApi<CampaignStatus>("/api/llm/hiapi-campaign"),
  update: (body: CampaignUpdate) => fetchApi<CampaignStatus>("/api/llm/hiapi-campaign", { method: "PUT", body: JSON.stringify(body) }),
  saveKey: (apiKey: string) => fetchApi<unknown>("/api/llm/provider-settings", { method: "POST", body: JSON.stringify({ provider: "hiapi", api_key: apiKey }) }),
};
