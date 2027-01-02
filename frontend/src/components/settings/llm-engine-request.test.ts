import { describe, expect, it } from "vitest";
import { engineRequestFor } from "./llm-engine-request";
import type { LlmModelCatalogResponse } from "./llm-model-section-types";
const catalog = (model: object, settings: object = {}) => ({ current: { provider: "p", model: "m" }, providers: [{ id: "p", label: "P", supports_custom_model: false, source: "test", models: [{ id: "m", label: "M", ...model }], settings }] }) as LlmModelCatalogResponse;
describe("engineRequestFor", () => {
  it("sends the model URL and its preferred effort", () => {
    expect(engineRequestFor(catalog({ base_url: "http://local", reasoning_effort_options: ["low", "high"], reasoning_effort_default: "high" }, { reasoning_effort_default: "low", reasoning_effort: "low" }), "p", "m")).toEqual({ provider: "p", model: "m", settings: { base_url: "http://local", reasoning_effort: "high" } });
  });
  it("omits settings when no options or URL exist", () => expect(engineRequestFor(catalog({}), "p", "m")).toEqual({ provider: "p", model: "m" }));
  it("uses provider default, then current value, and falls back to a supported default", () => {
    expect(engineRequestFor(catalog({ reasoning_effort_options: ["low", "high"] }, { reasoning_effort_default: "high", reasoning_effort: "low" }), "p", "m").settings?.reasoning_effort).toBe("high");
    expect(engineRequestFor(catalog({ reasoning_effort_options: ["low", "high"] }, { reasoning_effort: "low" }), "p", "m").settings?.reasoning_effort).toBe("low");
    expect(engineRequestFor(catalog({ reasoning_effort_options: ["low", "medium"] }, { reasoning_effort_default: "invalid" }), "p", "m").settings?.reasoning_effort).toBe("medium");
  });
});
