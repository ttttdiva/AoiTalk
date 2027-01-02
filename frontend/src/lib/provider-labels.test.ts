import { describe, expect, it } from "vitest";
import { PROVIDER_LABELS, providerLabel } from "./provider-labels";

describe("providerLabel", () => {
  it("uses the catalog label first, then the static map, then the id", () => {
    expect(providerLabel("openai", [{ id: "openai", label: "OpenAI (catalog)" }])).toBe("OpenAI (catalog)");
    expect(providerLabel("openai", new Map([["openai", { label: "" }]]))).toBe("OpenAI API");
    expect(providerLabel("codex-cli")).toBe("Codex CLI");
    expect(providerLabel("openai_compatible_local")).toBe("ローカルLLM");
    expect(providerLabel("unknown-provider")).toBe("unknown-provider");
    expect(providerLabel("")).toBe("");
  });

  it("names every provider the backend catalog labels", () => {
    for (const id of ["gemini", "openai", "openrouter", "deepseek", "deepinfra", "kimi", "ollama", "sglang", "openai_compatible_local", "codex-cli", "claude-cli", "antigravity-cli", "grok-cli", "grok-bot"]) {
      expect(PROVIDER_LABELS[id]).toBeTruthy();
    }
  });
});
