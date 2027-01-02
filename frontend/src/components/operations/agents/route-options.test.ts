import { describe, expect, it, vi } from "vitest";
vi.mock("swr", () => ({ default: vi.fn(() => ({})) }));
import { parseRoute, routeValue } from "./route-options";

describe("経路の値", () => {
  it("無料と有料は別の値で、往復しても billing を落とさない", () => {
    const paid = { kind: "llm" as const, provider: "openrouter", model: "a/b:c", billing: "paid" as const };
    expect(routeValue(paid)).toBe("llm:openrouter/a/b:c#paid");
    expect(parseRoute(routeValue(paid))).toEqual(paid);
    expect(parseRoute("llm:openai/gpt-5.6-sol")).toEqual({ kind: "llm", provider: "openai", model: "gpt-5.6-sol" });
    expect(parseRoute("pool:heavy")).toEqual({ kind: "pool", pool_id: "heavy" });
  });
});
