import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

function luminance(hex: string) {
  const channels = hex.match(/[\da-f]{2}/gi)!.map(value => parseInt(value, 16) / 255).map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
  return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722;
}
describe("Agent Map state colors", () => {
  it("have at least 4.5:1 contrast in both themes", () => {
    const css = readFileSync(new URL("../../../app/globals.css", import.meta.url), "utf8");
    for (const tone of ["ready", "active", "attn", "fail", "neutral", "reserve"]) {
      const backgrounds = [...css.matchAll(new RegExp(`--t-${tone}-bg:\\s*(#[0-9a-f]{6})`, "gi"))].map(match => match[1]);
      const foregrounds = [...css.matchAll(new RegExp(`--t-${tone}:\\s*(#[0-9a-f]{6})`, "gi"))].map(match => match[1]);
      expect(backgrounds).toHaveLength(2);
      expect(foregrounds).toHaveLength(2);
      backgrounds.forEach((background, index) => {
        const values = [luminance(background), luminance(foregrounds[index])].sort((a, b) => b - a);
        expect((values[0] + 0.05) / (values[1] + 0.05), `${tone} theme ${index}`).toBeGreaterThanOrEqual(4.5);
      });
    }
  });
});
