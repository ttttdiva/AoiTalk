/**
 * Free-only cloud LLM gateways. The ids mirror src/llm/free_cloud_providers.py (PROVIDER_IDS); a backend test
 * keeps the two lists identical. Keyless gateways need no API key; keyed ones are unavailable until the key
 * has been verified by a real request (POST /api/llm/free-cloud/{provider}/verify).
 */
export const FREE_CLOUD_KEYLESS_PROVIDERS = ["kilo", "blockrun", "ovh"] as const;
export const FREE_CLOUD_KEYED_PROVIDERS = [
  "groq",
  "zai",
  "cloudflare",
  "nvidia-nim",
  "vercel-gateway",
  "vercel-credits",
  "cohere",
  "requesty",
] as const;
export const FREE_CLOUD_PROVIDERS = [...FREE_CLOUD_KEYLESS_PROVIDERS, ...FREE_CLOUD_KEYED_PROVIDERS] as const;

export const FREE_CLOUD_PROVIDER_SET: ReadonlySet<string> = new Set(FREE_CLOUD_PROVIDERS);
export const FREE_CLOUD_KEYED_PROVIDER_SET: ReadonlySet<string> = new Set(FREE_CLOUD_KEYED_PROVIDERS);

export function isFreeCloudProvider(id: string | null | undefined): boolean {
  return FREE_CLOUD_PROVIDER_SET.has(String(id ?? "").trim().toLowerCase());
}
