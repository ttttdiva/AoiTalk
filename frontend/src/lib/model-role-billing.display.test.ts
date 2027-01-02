import { describe, expect, it } from "vitest";
import { OPENAI_FREE_INELIGIBLE_REASON, OPENAI_FREE_UNKNOWN_REASON, setOpenAiFreeModelsForTesting } from "@/lib/openai-free-models";
import { buildBillingContext, modelRouteDisplayClass } from "@/lib/model-role-billing";

describe("modelRouteDisplayClass", () => {
  it("OpenAI / OpenRouter は経路の印に従い、許可が無い従量課金は選べない", () => {
    expect(modelRouteDisplayClass({ kind: "llm", provider: "openai", model: "gpt-5.6-sol" }, { permissions: {} })).toMatchObject({ id: "free", label: "無料枠", allowed: true });
    expect(modelRouteDisplayClass({ kind: "llm", provider: "openai", model: "gpt-5.6-sol", billing: "paid" }, { permissions: {} })).toMatchObject({ id: "paid", allowed: false });
    expect(modelRouteDisplayClass({ kind: "llm", provider: "openai", model: "gpt-5.6-sol", billing: "paid" }, { permissions: { openai: "paid" } })).toMatchObject({ id: "paid", allowed: true });
  });
  it("OpenAI の無料枠の経路は、無料枠の対象でないモデル・対象を確認できない間は理由つきで選べない（保存済みでも壊さない）", () => {
    setOpenAiFreeModelsForTesting(["gpt-5.6-sol"]);
    expect(modelRouteDisplayClass({ kind: "llm", provider: "openai", model: "gpt-6.1-sol" }, { permissions: { openai: "paid" } })).toMatchObject({ id: "free", label: "無料枠", allowed: false, reason: OPENAI_FREE_INELIGIBLE_REASON });
    expect(modelRouteDisplayClass({ kind: "llm", provider: "openai", model: "gpt-6.1-sol" }, { permissions: null })).toMatchObject({ allowed: false, reason: OPENAI_FREE_INELIGIBLE_REASON });
    expect(modelRouteDisplayClass({ kind: "llm", provider: "openai", model: "gpt-6.1-sol", billing: "paid" }, { permissions: { openai: "paid" } })).toMatchObject({ id: "paid", allowed: true });
    setOpenAiFreeModelsForTesting("error");
    expect(modelRouteDisplayClass({ kind: "llm", provider: "openai", model: "gpt-5.6-sol" }, { permissions: {} })).toMatchObject({ allowed: false, reason: OPENAI_FREE_UNKNOWN_REASON });
  });
  it("Gemini など無料枠を持たない提供元は 許可が要る提供元 で、許可が無ければ選べない", () => {
    const route = { kind: "llm", provider: "gemini", model: "gemini-2.5-flash" };
    expect(modelRouteDisplayClass(route, { permissions: {} })).toMatchObject({ id: "gated", label: "許可が要る提供元", allowed: false });
    expect(modelRouteDisplayClass(route, { permissions: { gemini: "paid" } })).toMatchObject({ id: "gated", allowed: true });
    expect(modelRouteDisplayClass(route, { permissions: null })).toMatchObject({ id: "gated", allowed: true });
  });
  it("Free Team の資格情報が無料なら 無料枠（言語モデルのページと同じ）", () => {
    const context = buildBillingContext([{ id: "c", billing_mode: "free_tier" }], [{ id: "x", provider: "gemini", model: "gemini-2.5-flash", credential_profile_id: "c" }], []);
    expect(modelRouteDisplayClass({ kind: "llm", provider: "gemini", model: "gemini-2.5-flash" }, { permissions: {}, context })).toMatchObject({ id: "free", allowed: true });
  });
  it("ローカル・サブスク・pool", () => {
    expect(modelRouteDisplayClass({ kind: "llm", provider: "ollama", model: "x" }).id).toBe("local");
    expect(modelRouteDisplayClass({ kind: "llm", provider: "codex-cli", model: "x" }).id).toBe("subscription");
    expect(modelRouteDisplayClass({ kind: "pool", pool_id: "p" }).id).toBe("free");
  });
});
