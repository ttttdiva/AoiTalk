import { describe, expect, it } from "vitest";
import { modelChoices } from "./inspector-model-choices";
import type { Catalog } from "./agent-map-model";

describe("modelChoices", () => {
  it("会話に使えないモデルを外し、同じ経路は1度だけ出す", () => {
    const openai = { id: "openai", label: "OpenAI", models: [{ id: "gpt-5.6-sol", label: "Sol" }, { id: "gpt-5.6-sol", label: "Sol" }, { id: "gpt-image-1", label: "gpt-image-1" }, { id: "gpt-4o-transcribe", label: "t" }] };
    const catalog = { providers: [openai], chat_providers: [openai] } as unknown as Catalog;
    const labels = modelChoices(catalog, [], { openai: "paid" }).map(choice => choice.label);
    expect(labels).toEqual(["OpenAI · Sol（無料枠）", "OpenAI · Sol（従量課金）"]);
  });
});
