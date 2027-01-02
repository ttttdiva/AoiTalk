// @vitest-environment jsdom
/* eslint-disable no-restricted-syntax -- AppSelect test double. */
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { ModelRoute } from "@/lib/model-roles-api";
import { AgentModelOverrides } from "./agent-model-overrides";

vi.mock("./route-options", async importOriginal => ({ ...(await importOriginal<object>()), useRouteOptions: () => ({ models: { data: { providers: [] } }, pools: { data: [] }, providers: [], poolIds: [], permissions: {} }) }));
vi.mock("@/hooks/use-free-team-billing-context", () => ({ useFreeTeamBillingContext: () => null }));
vi.mock("next/link", () => ({ default: ({ href, children, ...props }: React.ComponentProps<"a">) => <a href={href} {...props}>{children}</a> }));
vi.mock("@/components/ui/app-select", () => ({ AppSelect: ({ onValueChange, children, ...props }: React.ComponentProps<"select"> & { onValueChange: (value: string) => void }) => <select {...props} onChange={event => onValueChange(event.target.value)}>{children}</select> }));
vi.mock("@/components/ui/searchable-select", async importOriginal => ({ ...(await importOriginal<typeof import("@/components/ui/searchable-select")>()), SearchableSelect: (await import("@/components/settings/agent-map/__tests__/searchable-select-double")).SearchableSelectDouble }));

const r = (model: string): ModelRoute => ({ kind: "llm", provider: "codex-cli", model });

it("会話の行に「通常 N 本」の区切り線を出し、外して本数を超えたら primary_count を本数に丸める", () => {
  const onChange = vi.fn();
  render(<AgentModelOverrides overrides={{ chat: { routes: [r("a"), r("b"), r("c")], primary_count: 3 }, code: { routes: [r("x"), r("y")] } }} effective={undefined} onChange={onChange} />);
  // 3 本すべて通常のときは、区切り線を出さない（予備が無い）
  expect(screen.queryByTestId("primary-count-divider")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "会話の候補3を削除" }));
  expect(onChange).toHaveBeenLastCalledWith({ chat: { routes: [r("a"), r("b")], primary_count: 2 }, code: { routes: [r("x"), r("y")] } });
});

it("通常 2 本・予備 1 本のとき、2 本目と 3 本目の間に区切り線。会話以外の役割には出さない", () => {
  render(<AgentModelOverrides overrides={{ chat: { routes: [r("a"), r("b"), r("c")], primary_count: 2 }, code: { routes: [r("x"), r("y")] } }} effective={undefined} onChange={vi.fn()} />);
  const dividers = screen.getAllByTestId("primary-count-divider");
  expect(dividers).toHaveLength(1);
  expect(dividers[0]).toHaveTextContent("通常 2 本 ／ ここから予備");
});
