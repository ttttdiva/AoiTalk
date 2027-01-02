/**
 * Which OpenAI models the free quota (無料枠) covers. Only these get an OpenAI 無料枠 route; the backend refuses a
 * free send of any other model (`complimentary_model_unverified`). Ids are compared exactly, as the backend does
 * (the catalog mixes dated ids and aliases; no prefix matching).
 *
 * A small external store, so the pure billing rules (`routeBillingVariants`) can read it synchronously. Until the
 * list is read, or when it cannot be, the set is null and no OpenAI model is offered as 無料枠 (the safe side).
 */
export const OPENAI_FREE_MODELS_URL = "/api/pricing/openai-free-models";
export const OPENAI_FREE_UNKNOWN_REASON = "無料枠の対象を確認できません";
export const OPENAI_FREE_INELIGIBLE_REASON = "このモデルは OpenAI の無料枠の対象ではありません";

export type OpenAiFreeModelsState = {
  status: "idle" | "loading" | "ready" | "error";
  /** The covered model ids; null unless `ready`. */
  models: ReadonlySet<string> | null;
};

const RETRY_AFTER_MS = 30_000;
let state: OpenAiFreeModelsState = { status: "idle", models: null };
let inflight: Promise<void> | null = null;
let failedAt = 0;
const listeners = new Set<() => void>();

function setState(next: OpenAiFreeModelsState) {
  state = next;
  for (const listener of [...listeners]) listener();
}

/** `free_incentive_groups` (`{ group: [model ids] }`) → the model ids; null when it is not that shape. */
export function parseOpenAiFreeModels(groups: unknown): string[] | null {
  if (!groups || typeof groups !== "object" || Array.isArray(groups)) return null;
  const models = new Set<string>();
  for (const list of Object.values(groups as Record<string, unknown>)) {
    if (!Array.isArray(list)) return null;
    for (const item of list) if (typeof item === "string" && item.trim()) models.add(item.trim());
  }
  return [...models];
}

export function openAiFreeModelsState(): OpenAiFreeModelsState {
  return state;
}

/** The covered model ids, or null while unknown (loading / failed). */
export function openAiFreeModels(): ReadonlySet<string> | null {
  return state.status === "ready" ? state.models : null;
}

export function subscribeOpenAiFreeModels(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Reads the list once (again after a failure, at most every 30 seconds). */
export function loadOpenAiFreeModels(): Promise<void> {
  if (state.status === "ready") return Promise.resolve();
  if (inflight) return inflight;
  if (state.status === "error" && Date.now() - failedAt < RETRY_AFTER_MS) return Promise.resolve();
  if (typeof fetch !== "function") return Promise.resolve();
  setState({ status: "loading", models: null });
  inflight = (async () => {
    try {
      const response = await fetch(OPENAI_FREE_MODELS_URL, { credentials: "include" });
      if (!response.ok) throw new Error(String(response.status));
      const body = (await response.json()) as { models?: unknown };
      if (!Array.isArray(body.models)) throw new Error("invalid");
      setState({ status: "ready", models: new Set(body.models.filter((item): item is string => typeof item === "string")) });
    } catch {
      failedAt = Date.now();
      setState({ status: "error", models: null });
    } finally {
      inflight = null;
    }
  })();
  return inflight;
}

/** Tests: a known list (array), still unknown (null) or a failed read ("error"). */
export function setOpenAiFreeModelsForTesting(models: string[] | null | "error") {
  inflight = null;
  failedAt = models === "error" ? Date.now() : 0;
  setState(
    models === "error"
      ? { status: "error", models: null }
      : models === null
        ? { status: "loading", models: null }
        : { status: "ready", models: new Set(models) },
  );
}
