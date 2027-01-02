import { describe, expect, it } from "vitest";
import { OPENAI_FREE_INELIGIBLE_REASON, OPENAI_FREE_UNKNOWN_REASON, setOpenAiFreeModelsForTesting } from "./openai-free-models";
import { advisorBillingClass, billingModelValue, buildBillingContext, displayRouteBilling, expandBillingChoices, freeQuotaText, hiddenPaidProviders, parseBillingModelValue, parseServerBillingClasses, quotaPoolAmount, quotaPoolNames, sortQuotaPools, openAiFreeRouteReason, routeBillingBlocked, routeBillingClass, routeBillingSuffix, routeBillingVariants, savedRouteBillingClass, serverBillingKey, withRouteBilling } from "./model-role-billing";

// Shapes and values as returned by /free-team/settings and /free-team/usage today.
const context = buildBillingContext(
  [
    { id: "codex-spark", provider: "codex-cli", billing_mode: "subscription_cli" },
    { id: "gemini-free", provider: "gemini", billing_mode: "free_tier" },
    { id: "openrouter-free", provider: "openrouter", billing_mode: "free_tier" },
  ],
  [
    { id: "openai-luna", provider: "openai", model: "gpt-5.6-luna", credential_profile_id: "openai_api_key", enabled: true, quota_pool_ids: ["openai-luna-daily"] },
    { id: "gemini-free-flash", provider: "gemini", model: "gemini-2.5-flash", credential_profile_id: "gemini-free", enabled: true, quota_pool_ids: ["gemini-free-rpd"] },
    { id: "openrouter-free-router", provider: "openrouter", model: "openrouter/free", credential_profile_id: "openrouter-free", enabled: true },
    { id: "codex-spark", provider: "codex-cli", model: "gpt-5.3-codex-spark", credential_profile_id: "codex-spark", enabled: true },
  ],
  [
    { id: "openai-luna-daily", credential_profile_id: "openai_api_key", available: 6_777_323 },
    { id: "gemini-free-rpd", credential_profile_id: "gemini-free", available: 0, stop_reason: "budget_exhausted" },
  ],
);

describe("routeBillingClass", () => {
  it("classifies by the credential that pays, not by provider", () => {
    expect(routeBillingClass("openai", "gpt-5.6-luna", context)).toBe("free");
    expect(routeBillingClass("openai", "gpt-5.6-sol", context)).toBe("paid");
    expect(routeBillingClass("openrouter", "openrouter/free", context)).toBe("free");
    expect(routeBillingClass("openrouter", "deepseek/deepseek-v4.1-flash-1017", context)).toBe("paid");
    expect(routeBillingClass("codex-cli", "gpt-5.3-codex-spark", context)).toBe("subscription");
    expect(routeBillingClass("claude-cli", "opus", context)).toBe("subscription");
    expect(routeBillingClass("ollama", "gpt-oss:20b", context)).toBe("local");
    expect(routeBillingClass("routing-profile", "free-team", context)).toBe("free");
    expect(routeBillingClass("unknown-provider", "x", context)).toBe("paid");
  });

  it("treats OpenRouter zero-price variants as free without a Free Team candidate", () => {
    const empty = buildBillingContext([], [], []);
    expect(routeBillingClass("openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free", empty)).toBe("free");
    expect(routeBillingClass("openrouter", "openrouter/free", empty)).toBe("free");
    expect(routeBillingClass("openrouter", "nvidia/nemotron-3-ultra-550b-a55b", empty)).toBe("paid");
  });

  it("shows remaining free quota and exhausted pools", () => {
    expect(freeQuotaText("openai", "gpt-5.6-luna", context)).toBe("残 6.8M");
    expect(freeQuotaText("gemini", "gemini-2.5-flash", context)).toBe("停止中");
    expect(freeQuotaText("openai", "gpt-5.6-sol", context)).toBeNull();
  });
});

describe("無料の経路と有料の経路", () => {
  const items = [["openai", "gpt-5.6-sol"], ["openrouter", "x:free"], ["openrouter", "paid-model"], ["gemini", "flash"]] as const;
  const expand = (permissions?: Record<string, "free" | "paid">) => expandBillingChoices([...items], item => item[0], item => item[1], permissions).map(({ item, billing }) => `${item[0]}/${item[1]}:${billing}`);

  it("OpenAI は無料枠と従量課金、OpenRouter は無料のモデルが無料枠・他が従量課金、他は 1 つ", () => {
    expect(routeBillingVariants("openai", "gpt-5.6-sol")).toEqual(["free", "paid"]);
    expect(routeBillingVariants("openrouter", "openrouter/free")).toEqual(["free"]);
    expect(routeBillingVariants("openrouter", "paid-model")).toEqual(["paid"]);
    expect(routeBillingVariants("gemini", "flash")).toEqual([]);
  });

  it("許可が無ければ従量課金の選択肢を出さず、許可があれば無料の後ろに並べる", () => {
    expect(expand()).toEqual(["openai/gpt-5.6-sol:free", "openrouter/x:free:free", "gemini/flash:null"]);
    expect(expand({ openai: "paid", openrouter: "paid" })).toEqual(["openai/gpt-5.6-sol:free", "openrouter/x:free:free", "gemini/flash:null", "openai/gpt-5.6-sol:paid", "openrouter/paid-model:paid"]);
    expect(hiddenPaidProviders([{ id: "openai", models: ["gpt-5.6-sol"] }, { id: "openrouter", models: ["x:free"] }], {})).toEqual(["openai"]);
  });

  it("接尾辞・止まる条件・値の往復・保存済みの経路の分類", () => {
    expect(routeBillingSuffix({ kind: "llm", provider: "openai", model: "gpt-5.6-sol" })).toBe("（無料枠）");
    expect(routeBillingSuffix({ kind: "llm", provider: "openai", model: "gpt-5.6-sol", billing: "paid" })).toBe("（従量課金）");
    expect(routeBillingSuffix({ kind: "llm", provider: "gemini", model: "flash" })).toBe("");
    expect(routeBillingBlocked({ provider: "openai", model: "gpt-5.6-sol", billing: "paid" }, {})).toBe(true);
    expect(routeBillingBlocked({ provider: "openai", model: "gpt-5.6-sol", billing: "paid" }, { openai: "paid" })).toBe(false);
    expect(routeBillingBlocked({ provider: "openrouter", model: "paid-model" }, { openrouter: "paid" })).toBe(true);
    expect(routeBillingBlocked({ provider: "openai", model: "gpt-5.6-sol" }, {})).toBe(false);
    expect(parseBillingModelValue(billingModelValue("a/b:c", "paid"))).toEqual({ model: "a/b:c", billing: "paid" });
    expect(parseBillingModelValue(billingModelValue("a/b:c", "free"))).toEqual({ model: "a/b:c" });
    expect(withRouteBilling({ provider: "gemini", model: "x" }, "paid")).toEqual({ provider: "gemini", model: "x" });
    const empty = buildBillingContext([], [], []);
    expect(savedRouteBillingClass({ kind: "llm", provider: "openai", model: "gpt-5.6-sol" }, empty)).toBe("free");
    expect(savedRouteBillingClass({ kind: "llm", provider: "openai", model: "gpt-5.6-sol", billing: "paid" }, empty)).toBe("paid");
    expect(savedRouteBillingClass({ kind: "llm", provider: "gemini", model: "x" }, empty)).toBe("paid");
  });

  it("OpenAI の無料枠は料金カタログの対象のモデル（ID の完全一致）だけ。一覧が無い間・取れないときは無料枠を出さない", () => {
    setOpenAiFreeModelsForTesting(["gpt-5.6-sol", "gpt-5.5-2026-04-23"]);
    expect(routeBillingVariants("openai", "gpt-5.6-sol")).toEqual(["free", "paid"]);
    expect(routeBillingVariants("openai", "gpt-6.1-sol")).toEqual(["paid"]);
    // 日付つきの ID と別名は別物（前方一致で広げない）
    expect(routeBillingVariants("openai", "gpt-5.5")).toEqual(["paid"]);
    expect(routeBillingVariants("openai", "gpt-5.5-2026-04-23")).toEqual(["free", "paid"]);
    expect(expandBillingChoices([["openai", "gpt-6.1-sol"]] as const, i => i[0], i => i[1], {}).map(c => c.billing)).toEqual([]);
    expect(expandBillingChoices([["openai", "gpt-6.1-sol"]] as const, i => i[0], i => i[1], { openai: "paid" }).map(c => c.billing)).toEqual(["paid"]);
    // 保存済みの対象外の無料枠の経路は止まる扱い（値は変えない）
    expect(routeBillingBlocked({ provider: "openai", model: "gpt-6.1-sol" }, { openai: "paid" })).toBe(true);
    expect(openAiFreeRouteReason("gpt-6.1-sol")).toBe(OPENAI_FREE_INELIGIBLE_REASON);
    expect(openAiFreeRouteReason("gpt-5.6-sol")).toBeNull();
    for (const unknown of [null, "error"] as const) {
      setOpenAiFreeModelsForTesting(unknown);
      expect(routeBillingVariants("openai", "gpt-5.6-sol")).toEqual(["paid"]);
      expect(routeBillingBlocked({ provider: "openai", model: "gpt-5.6-sol" }, { openai: "paid" })).toBe(true);
      expect(openAiFreeRouteReason("gpt-5.6-sol")).toBe(OPENAI_FREE_UNKNOWN_REASON);
    }
  });
});

describe("表示用の分類（サーバーの billing_classes を優先）", () => {
  const empty = buildBillingContext([], [], []);

  it("サーバーの分類があればそれを使い、無ければサーバーと同じ規則で分ける", () => {
    const server = parseServerBillingClasses({ "gemini/x": "free", "openai/sol#paid": "paid", "pool/coordinator": "free", "bad/value": "cheap", "n/a": 3 });
    expect(server).toEqual({ "gemini/x": "free", "openai/sol#paid": "paid", "pool/coordinator": "free" });
    expect(parseServerBillingClasses(null)).toEqual({});
    expect(serverBillingKey({ kind: "llm", provider: "openai", model: "sol", billing: "paid" })).toBe("openai/sol#paid");
    expect(serverBillingKey({ kind: "pool", pool_id: "coordinator" })).toBe("pool/coordinator");
    expect(displayRouteBilling({ kind: "llm", provider: "gemini", model: "x" }, empty, server)).toBe("free");
    expect(displayRouteBilling({ kind: "llm", provider: "gemini", model: "x" }, empty, {})).toBe("paid");
    expect(displayRouteBilling({ kind: "llm", provider: "openai", model: "", billing: null }, empty, {})).toBe("free");
    expect(displayRouteBilling({ kind: "llm", provider: "OpenRouter", model: "particle-ai/particle-1:free" }, empty, {})).toBe("free");
  });

  it("相談は止めていれば分類なし、OpenAI は無料枠を使わないので従量課金", () => {
    expect(advisorBillingClass({ mode: "disabled", provider: "openai", model: "" }, context)).toBeNull();
    expect(advisorBillingClass({ mode: "manual", provider: "openai", model: "gpt-5.6-luna" }, context)).toBe("paid");
    expect(advisorBillingClass({ mode: "automatic", provider: "chatgpt-web" }, context)).toBe("subscription");
    expect(advisorBillingClass({ mode: "manual", provider: "openrouter", model: "x:free" }, context)).toBe("free");
    expect(advisorBillingClass({ mode: "manual", provider: "gemini", model: "gemini-2.5-flash" }, context)).toBe("free");
  });
});

describe("無料枠のプールの表示", () => {
  it("1 モデルだけが使うプールはモデル名（無ければ提供元名とモデル ID）、共有は資格情報の名前、同名には指標を付け、名前が無ければ null", () => {
    const labelOf = (provider: string, model: string) => ({ provider: provider === "openai" ? "OpenAI API" : null, model: model === "gpt-5.6-luna" ? "GPT-5.6 Luna" : null });
    const names = quotaPoolNames(
      [{ id: "luna-daily", credential_profile_id: "x" }, { id: "or-rpm", credential_profile_id: "or", metric_type: "rpm" }, { id: "or-rpd", credential_profile_id: "or", metric_type: "rpd" }, { id: "lonely" }],
      [{ id: "or", display_name: "OpenRouter Free" }],
      [{ id: "luna", provider: "openai", model: "gpt-5.6-luna", quota_pool_ids: ["luna-daily"] }, { id: "r", provider: "openrouter", model: "openrouter/free", quota_pool_ids: ["or-rpm", "or-rpd"] }],
      labelOf,
    );
    expect(names.get("luna-daily")).toBe("OpenAI API · GPT-5.6 Luna");
    expect(names.get("or-rpm")).toBe("OpenRouter · openrouter/free（1分の回数）");
    expect(names.get("or-rpd")).toBe("OpenRouter · openrouter/free（1日の回数）");
    expect(names.get("lonely")).toBeNull();
  });

  it("残量は freeQuotaText と同じ書式", () => {
    expect(quotaPoolAmount({ id: "a", available: 9_327_900 })).toBe("残 9.3M");
    expect(quotaPoolAmount({ id: "a", available: 904_000 })).toBe("残 904k");
    expect(quotaPoolAmount({ id: "a", metric_type: "concurrency", available: 1 })).toBe("残 1 枠");
    expect(quotaPoolAmount({ id: "a", metric_type: "usd", available: 9.5 })).toBe("残 $9.5");
    expect(quotaPoolAmount({ id: "a", metric_type: "rpd", available: 809 })).toBe("残 809 回");
    expect(quotaPoolAmount({ id: "a", metric_type: "total_tokens", available: 9_327_900 })).toBe("残 9.3M トークン");
    expect(quotaPoolAmount({ id: "a", available: 3, stop_reason: "budget_exhausted" })).toBe("停止中");
    expect(quotaPoolAmount({ id: "a", available: null })).toBeNull();
  });
});

describe("プールの並び", () => {
  it("名前の順、同じ名前なら 1日 → 1分", () => {
    const names = new Map<string, string | null>([["or-rpm", "OpenRouter Free（1分の回数）"], ["or-rpd", "OpenRouter Free（1日の回数）"], ["luna", "OpenAI API · Luna"]]);
    const pools = [{ id: "or-rpm", metric_type: "rpm" }, { id: "x" }, { id: "or-rpd", metric_type: "rpd" }, { id: "luna", metric_type: "total_tokens" }];
    expect(sortQuotaPools(pools, names).map(pool => pool.id)).toEqual(["luna", "or-rpd", "or-rpm", "x"]);
  });
});
