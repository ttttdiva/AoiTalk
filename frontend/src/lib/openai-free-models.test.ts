import { afterEach, describe, expect, it, vi } from "vitest";
import {
  OPENAI_FREE_MODELS_URL,
  loadOpenAiFreeModels,
  openAiFreeModels,
  openAiFreeModelsState,
  parseOpenAiFreeModels,
  setOpenAiFreeModelsForTesting,
} from "./openai-free-models";

afterEach(() => vi.unstubAllGlobals());

describe("OpenAI の無料枠の対象のモデル", () => {
  it("料金カタログの free_incentive_groups から ID を集める（形が違えば null）", () => {
    expect(parseOpenAiFreeModels({ "1m": ["gpt-6-sol", "gpt-5.5-2026-04-23"], "10m": ["gpt-5.6-luna", "gpt-6-sol"] })).toEqual([
      "gpt-6-sol",
      "gpt-5.5-2026-04-23",
      "gpt-5.6-luna",
    ]);
    expect(parseOpenAiFreeModels(null)).toBeNull();
    expect(parseOpenAiFreeModels(["gpt-6-sol"])).toBeNull();
    expect(parseOpenAiFreeModels({ "1m": "gpt-6-sol" })).toBeNull();
  });

  it("読めたら対象の集合、読めない間・失敗したら null（無料枠を出さない）", async () => {
    setOpenAiFreeModelsForTesting(null);
    expect(openAiFreeModels()).toBeNull();
    // A fresh state that may read again.
    setOpenAiFreeModelsForTesting("error");
    vi.useFakeTimers({ now: Date.now() + 60_000 });
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({ models: ["gpt-6-sol"] }) }) as Response);
    vi.stubGlobal("fetch", fetchMock);
    await loadOpenAiFreeModels();
    vi.useRealTimers();
    expect(fetchMock).toHaveBeenCalledWith(OPENAI_FREE_MODELS_URL, { credentials: "include" });
    expect(openAiFreeModelsState().status).toBe("ready");
    expect([...(openAiFreeModels() ?? [])]).toEqual(["gpt-6-sol"]);

    setOpenAiFreeModelsForTesting("error");
    vi.useFakeTimers({ now: Date.now() + 60_000 });
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) }) as Response));
    await loadOpenAiFreeModels();
    vi.useRealTimers();
    expect(openAiFreeModelsState().status).toBe("error");
    expect(openAiFreeModels()).toBeNull();
  });
});
