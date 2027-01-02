// @vitest-environment jsdom
import { render } from "@testing-library/react";
import { expect, it } from "vitest";
import { ModelLine } from "./agent-map-canvas";

it("モデル名は切れても、推論の強さ（medium）は別の要素で全部残る", () => {
  const { container } = render(<ModelLine text="GPT-6 Luna（medium） · 従量課金" />);
  expect(container.querySelector(".s-name")?.textContent).toBe("GPT-6 Luna");
  expect(container.querySelector(".s-eff")?.textContent).toBe("（medium） · 従量課金");
});

it("推論の強さが無ければ、そのまま 1 つの文字列", () => {
  const { container } = render(<ModelLine text="Opus 5.6" />);
  expect(container.querySelector(".s-eff")).toBeNull();
  expect(container.textContent).toBe("Opus 5.6");
});
