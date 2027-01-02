import { describe, expect, it } from "vitest";
import { PAID_ONLY_REASON, pickerGroups, providerPickerModels } from "@/lib/model-picker";

describe("providerPickerModels (free routes only)", () => {
  const openrouter = { id: "openrouter", label: "OpenRouter" };
  const models = [{ id: "vendor/free-model:free", label: "Free M" }, { id: "anthropic/claude-haiku-5.5", label: "Claude Haiku 5.5" }];

  it("OpenRouter の無料でないモデルは 従量課金 として出し、選べなくする", () => {
    const groups = pickerGroups(providerPickerModels(openrouter, models, { permissions: { openrouter: "paid" } }));
    expect(groups.map((group) => group.label)).toEqual(["OpenRouter · 無料枠", "OpenRouter · 従量課金"]);
    const paid = groups[1].options[0];
    expect(paid.disabled).toBe(true);
    expect(paid.description).toContain(PAID_ONLY_REASON);
    expect(groups[0].options[0].disabled).toBe(false);
  });

  it("許可が要る提供元は、許可が無ければ選べず、許可があれば選べる", () => {
    const gemini = { id: "gemini", label: "Gemini API" };
    const blocked = pickerGroups(providerPickerModels(gemini, [{ id: "g", label: "G" }], { permissions: {} }));
    expect(blocked[0].label).toBe("Gemini API · 許可が要る提供元");
    expect(blocked[0].options[0].disabled).toBe(true);
    const allowed = pickerGroups(providerPickerModels(gemini, [{ id: "g", label: "G" }], { permissions: { gemini: "paid" } }));
    expect(allowed[0].options[0].disabled).toBe(false);
  });

  it("note は薄い説明として出す", () => {
    const groups = pickerGroups(providerPickerModels({ id: "ollama", label: "Ollama" }, [{ id: "m", label: "M" }], { note: () => "前回取得" }));
    expect(groups[0].options[0].description).toBe("前回取得");
  });
});
