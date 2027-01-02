/** @vitest-environment jsdom */
import { beforeEach, describe, expect, it } from "vitest";
import { setOpenAiFreeModelsForTesting } from "./openai-free-models";
import {
  NO_MODELS_REASON,
  PAID_LOADING_REASON,
  RECENT_LIMIT,
  pickerProviders,
  providerRows,
  readRecentRoutes,
  recentRows,
  recordRecentRoute,
  searchRows,
  shortcutRows,
  withRecentRoute,
} from "./chat-model-picker";

const openai = { id: "openai", label: "OpenAI API" };
const openrouter = { id: "openrouter", label: "OpenRouter" };
const codex = { id: "codex-cli", label: "Codex CLI" };
const deepseek = { id: "deepseek", label: "DeepSeek API" };
const local = { id: "openai_compatible_local", label: "ローカルLLM" };

describe("providerRows", () => {
  it("offers an OpenAI model as its 無料枠 route and, disabled while 課金 is 「無料枠だけ」, its 従量課金 route", () => {
    const rows = providerRows(openai, [{ id: "gpt-5.6-luna", label: "GPT-5.6 Luna" }], { permissions: {} });
    expect(rows.map((row) => [row.value, row.display.label, row.disabled, row.reason])).toEqual([
      ["gpt-5.6-luna", "無料枠", false, null],
      ["gpt-5.6-luna#paid", "従量課金", true, "課金が「無料枠だけ」のため使えません"],
    ]);
  });

  it("offers OpenAI 無料枠 only for models the free quota covers, and none while that list is unknown", () => {
    setOpenAiFreeModelsForTesting(["gpt-5.6-luna"]);
    const models = [{ id: "gpt-5.6-luna" }, { id: "gpt-6.1-sol" }];
    expect(providerRows(openai, models, { permissions: { openai: "paid" } }).map((row) => [row.value, row.disabled])).toEqual([
      ["gpt-5.6-luna", false],
      ["gpt-5.6-luna#paid", false],
      ["gpt-6.1-sol#paid", false],
    ]);
    // Not covered and 課金 「無料枠だけ」: only the disabled 従量課金 row, with its reason.
    expect(providerRows(openai, [{ id: "gpt-6.1-sol" }], { permissions: {} }).map((row) => [row.value, row.disabled, row.reason])).toEqual([
      ["gpt-6.1-sol#paid", true, "課金が「無料枠だけ」のため使えません"],
    ]);
    setOpenAiFreeModelsForTesting("error");
    expect(providerRows(openai, models, { permissions: { openai: "paid" } }).map((row) => row.value)).toEqual(["gpt-5.6-luna#paid", "gpt-6.1-sol#paid"]);
  });

  it("lets the 従量課金 route be chosen once the provider allows it", () => {
    const rows = providerRows(openai, [{ id: "gpt-5.6-luna" }], { permissions: { openai: "paid" } });
    expect(rows.find((row) => row.billing === "paid")).toMatchObject({ disabled: false, reason: null });
  });

  it("keeps 従量課金 closed while the permission is still unknown", () => {
    const rows = providerRows(openai, [{ id: "gpt-5.6-luna" }], { permissions: null });
    expect(rows.find((row) => row.billing === "paid")).toMatchObject({ disabled: true, reason: PAID_LOADING_REASON });
  });

  it("offers OpenRouter's free models as 無料枠 and its other models only as 従量課金, usable rows first", () => {
    const rows = providerRows(openrouter, [{ id: "google/gemini-4-neon" }, { id: "nvidia/nemotron-3-ultra:free" }], { permissions: {} });
    expect(rows.map((row) => [row.value, row.disabled])).toEqual([
      ["nvidia/nemotron-3-ultra:free", false],
      ["google/gemini-4-neon#paid", true],
    ]);
  });

  it("classes CLI, local and gated providers with the shared rule", () => {
    expect(providerRows(codex, [{ id: "gpt-6-luna" }])[0].display).toMatchObject({ id: "subscription", label: "サブスク", allowed: true });
    expect(providerRows(local, [{ id: "qwen" }])[0].display).toMatchObject({ id: "local", label: "ローカル" });
    const gated = providerRows(deepseek, [{ id: "deepseek-v4" }], { permissions: {} })[0];
    expect(gated).toMatchObject({ disabled: true, reason: "この提供元の課金が「無料枠だけ」のため使えません" });
  });

  it("gives every row of a provider that cannot chat the provider's own reason", () => {
    const rows = providerRows({ id: "gpt-dots", label: "GPT dots", chat_status: { selectable: false, message: "Slack の接続がありません" } }, [{ id: "dots" }]);
    expect(rows[0]).toMatchObject({ disabled: true, reason: "Slack の接続がありません" });
  });
});

describe("pickerProviders", () => {
  it("puts providers with a choosable model first and says why the others cannot be used", () => {
    const providers = [deepseek, { id: "ollama", label: "Ollama" }, codex, { id: "gpt-dots", label: "GPT dots", chat_status: { selectable: false, label: "未接続" } }];
    const models: Record<string, { id: string }[]> = { deepseek: [{ id: "deepseek-v4" }], ollama: [], "codex-cli": [{ id: "gpt-6-luna" }], "gpt-dots": [{ id: "dots" }] };
    const entries = pickerProviders(providers, (provider) => providerRows(provider, models[provider.id], { permissions: {} }));
    expect(entries.map((entry) => [entry.id, entry.usable, entry.reason])).toEqual([
      ["codex-cli", true, null],
      ["deepseek", false, "この提供元の課金が「無料枠だけ」のため使えません"],
      ["ollama", false, NO_MODELS_REASON],
      ["gpt-dots", false, "未接続"],
    ]);
  });
});

describe("search and shortcuts", () => {
  const rows = [
    ...providerRows(openai, [{ id: "gpt-5.6-luna", label: "GPT-5.6 Luna" }, { id: "gpt-5.6-sol", label: "GPT-5.6 Sol" }], { permissions: {} }),
    ...providerRows(codex, [{ id: "gpt-6-luna", label: "GPT-6 Luna" }]),
  ];

  it("matches every word against the model name, id and provider, choosable rows first", () => {
    expect(searchRows(rows, "luna").map((row) => row.key)).toEqual(["openai/gpt-5.6-luna", "codex-cli/gpt-6-luna", "openai/gpt-5.6-luna#paid"]);
    expect(searchRows(rows, "codex luna").map((row) => row.key)).toEqual(["codex-cli/gpt-6-luna"]);
  });

  it("matches full-width letters and any case after NFKC (「ｇｅｍｉｎｉ」 finds Gemini)", () => {
    const gemini = providerRows({ id: "gemini", label: "Gemini API" }, [{ id: "gemini-2.5-flash", label: "Gemini 2.5 Flash" }]);
    expect(searchRows(gemini, "ｇｅｍｉｎｉ").map((row) => row.key)).toEqual(["gemini/gemini-2.5-flash"]);
    expect(searchRows(gemini, "ＧＥＭＩＮＩ　２．５").map((row) => row.key)).toEqual(["gemini/gemini-2.5-flash"]);
    expect(searchRows(gemini, "FLASH").map((row) => row.key)).toEqual(["gemini/gemini-2.5-flash"]);
    expect(searchRows(gemini, "ｃｌａｕｄｅ")).toEqual([]);
  });

  it("numbers only rows that can be chosen, at most nine", () => {
    expect(shortcutRows(rows).map((row) => row.key)).toEqual(["openai/gpt-5.6-luna", "openai/gpt-5.6-sol", "codex-cli/gpt-6-luna"]);
    const many = providerRows(codex, Array.from({ length: 12 }, (_, index) => ({ id: `m${index}` })));
    expect(shortcutRows(many)).toHaveLength(9);
  });
});

describe("最近使った", () => {
  beforeEach(() => localStorage.clear());

  it("keeps the newest first, one entry per route and kind, at most eight", () => {
    let list = withRecentRoute([], { provider: "openai", model: "a" });
    list = withRecentRoute(list, { provider: "openai", model: "a", billing: "paid" });
    list = withRecentRoute(list, { provider: "openai", model: "a" });
    expect(list).toEqual([{ provider: "openai", model: "a" }, { provider: "openai", model: "a", billing: "paid" }]);
    for (let index = 0; index < 12; index += 1) list = withRecentRoute(list, { provider: "codex-cli", model: `m${index}` });
    expect(list).toHaveLength(RECENT_LIMIT);
    expect(list[0]).toEqual({ provider: "codex-cli", model: "m11" });
  });

  it("is stored per user and survives a broken value", () => {
    recordRecentRoute("user-a", { provider: "codex-cli", model: "gpt-6-luna" });
    expect(readRecentRoutes("user-a")).toEqual([{ provider: "codex-cli", model: "gpt-6-luna" }]);
    expect(readRecentRoutes("user-b")).toEqual([]);
    localStorage.setItem("aoitalk:chat-model-recent:v1:user-a", "{not json");
    expect(readRecentRoutes("user-a")).toEqual([]);
  });

  it("skips a recent route that is no longer offered", () => {
    const rowsOf = (provider: string) => (provider === "codex-cli" ? providerRows(codex, [{ id: "gpt-6-luna" }]) : []);
    const rows = recentRows([{ provider: "openai", model: "gone" }, { provider: "codex-cli", model: "gpt-6-luna" }], rowsOf);
    expect(rows.map((row) => row.key)).toEqual(["codex-cli/gpt-6-luna"]);
  });
});
