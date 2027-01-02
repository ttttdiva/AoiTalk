// @vitest-environment jsdom

import userEvent from "@testing-library/user-event";
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { EffortSelect } from "@/components/operations/agents/agent-model-overrides";
import { getModelEffortOptionsFromCatalog } from "@/lib/chat-session-route";
import type { LlmModelCatalogResponse } from "@/lib/chat-api";

const model = (id: string, reasoning_effort_options?: string[]) => ({ id, label: id, ...(reasoning_effort_options ? { reasoning_effort_options } : {}) });
const catalog = {
  current: { provider: "openai", model: "gpt-5.6-sol" },
  providers: [
    { id: "openai", label: "OpenAI", models: [model("gpt-5.6-sol", ["none", "low", "medium", "high", "xhigh", "max", "ultra"])] },
    { id: "codex-cli", label: "Codex", models: [model("gpt-6.1-terra", ["low", "medium", "high", "xhigh"])] },
    { id: "gemini", label: "Gemini", models: [model("gemini-3-flash", ["fast", "thinking"])], chat_models: [model("gemini-3-flash", ["fast", "thinking"])] },
    { id: "antigravity-cli", label: "Antigravity", models: [model("default")] },
  ],
} as unknown as LlmModelCatalogResponse;

async function optionTexts(provider: string, modelId: string, value = "") {
  const options = getModelEffortOptionsFromCatalog(catalog, provider, modelId);
  const user = userEvent.setup();
  render(<EffortSelect label="推論の強さ" options={options} value={value} onChange={vi.fn()} />);
  const trigger = screen.getByRole("combobox", { name: "推論の強さ" });
  if ((trigger as HTMLButtonElement).disabled) return { trigger, texts: [] as (string | null)[] };
  await user.click(trigger);
  // The list opens in a portal after the click: wait until it is there with every option, not a fixed time.
  const listbox = await screen.findByRole("listbox");
  const expected = 1 + new Set([...options, ...(value && !options.includes(value) ? [value] : [])]).size;
  await vi.waitFor(() => expect(within(listbox).getAllByRole("option")).toHaveLength(expected));
  return { trigger, texts: within(listbox).getAllByRole("option").map((option) => option.textContent) };
}

describe("EffortSelect: モデルが受け付ける値だけを出す", () => {
  it("OpenAI gpt-5.6 は none を含む", async () => {
    const { texts } = await optionTexts("openai", "gpt-5.6-sol");
    expect(texts).toEqual(["推論の強さ: 既定", "none", "low", "medium", "high", "xhigh", "max", "ultra"]);
  });
  it("Codex GPT-6.1 Terra に max は無い", async () => {
    const { texts } = await optionTexts("codex-cli", "gpt-6.1-terra");
    expect(texts).toContain("xhigh");
    expect(texts).not.toContain("max");
  });
  it("Gemini は Fast / Thinking", async () => {
    const { texts } = await optionTexts("gemini", "gemini-3-flash");
    expect(texts).toEqual(["推論の強さ: 既定", "Fast", "Thinking"]);
  });
  it("選べる値が無いモデル（Antigravity）では無効にする", async () => {
    const { trigger } = await optionTexts("antigravity-cli", "default");
    expect(trigger).toBeDisabled();
  });
  it("保存済みの値が一覧に無くても残して表示する", async () => {
    const { texts } = await optionTexts("codex-cli", "gpt-6.1-terra", "max");
    expect(texts).toContain("max");
  });
});
