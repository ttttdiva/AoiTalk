import { expect, it } from "vitest";
import { savedRouteBillingClass, routeBillingClass } from "./model-role-billing";
const context = { freeRoutes: new Map([["hiapi/deepseek-v4.1-flash", []]]) };
it("HiAPI は無料印のあるキャンペーン経路だけ無料", () => {
  expect(routeBillingClass("hiapi", "deepseek-v4.1-flash", context)).toBe("paid");
  expect(savedRouteBillingClass({ kind: "llm", provider: "hiapi", model: "deepseek-v4.1-flash", billing: "free", campaign: "hiapi-bf2026" }, context)).toBe("free");
  expect(savedRouteBillingClass({ kind: "llm", provider: "hiapi", model: "deepseek-v4.1-flash" }, context)).toBe("paid");
});
