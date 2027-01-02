// @vitest-environment jsdom
/* eslint-disable no-restricted-syntax -- AppSelect test double. */
import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { InspectorChat } from "./inspector-entry";
import { InspectorFallback, chatRouteSummary } from "./inspector-fallback";
import { AgentMapOpenAgentContext } from "./agent-map-links";
import type { Catalog } from "./agent-map-model";

vi.mock("@/components/ui/app-select", () => ({ AppSelect: ({ onValueChange, children, ...props }: React.ComponentProps<"select"> & { onValueChange: (value: string) => void }) => <select {...props} onChange={event => onValueChange(event.target.value)}>{children}</select> }));
vi.mock("@/components/ui/searchable-select", async importOriginal => ({ ...(await importOriginal<typeof import("@/components/ui/searchable-select")>()), SearchableSelect: (await import("./__tests__/searchable-select-double")).SearchableSelectDouble }));
const catalog = { current: { provider: "openai", model: "one" }, providers: [{ id: "openai", label: "OpenAI", models: [{ id: "one", label: "One" }] }] } as Catalog;

it("「全体の既定のモデル」の先頭に、窓口の経路へのリンク。窓口が自分の経路を持たないときはそう書く", () => {
  const openAgent = vi.fn();
  const { rerender } = render(<AgentMapOpenAgentContext.Provider value={openAgent}><InspectorChat entry={{ id: "aoi-1", name: "Aoi", own: true }} catalog={catalog} primary={{ provider: "openai", model: "one" }} roles={{}} onPrimaryChange={vi.fn()} onRolesChange={vi.fn()} /></AgentMapOpenAgentContext.Provider>);
  expect(screen.getByRole("heading", { name: /全体の既定のモデル/ })).toBeInTheDocument();
  expect(screen.queryByText(/相談窓口/)).toBeNull();
  const link = screen.getByRole("link", { name: "窓口（Aoi）の経路を見る・変える →" });
  expect(link).toHaveAttribute("href", "/settings/agent-composition?view=agents&agent=aoi-1");
  expect(screen.queryByText("窓口もここのモデルを使っています")).toBeNull();
  fireEvent.click(link);
  expect(openAgent).toHaveBeenCalledWith("aoi-1");
  rerender(<InspectorChat entry={{ id: "aoi-1", name: "Aoi", own: false }} catalog={catalog} primary={{ provider: "openai", model: "one" }} roles={{}} onPrimaryChange={vi.fn()} onRolesChange={vi.fn()} />);
  expect(screen.getByText("窓口もここのモデルを使っています")).toBeInTheDocument();
});

it("担当ごとの経路: 各行に「通常 N 本・予備 M 本（先頭 …）」、「開く →」は Agent とつながりでその Agent を選ぶ。Operations は「役割ごと →」", () => {
  const openAgent = vi.fn();
  const agent = { id: "b", display_name: "Gateway", slug: "gateway", state: "active" as const };
  const overrides = { chat: { routes: [{ kind: "llm" as const, provider: "openai", model: "one" }, { kind: "llm" as const, provider: "openai", model: "two" }, { kind: "llm" as const, provider: "openai", model: "three" }], primary_count: 2 } };
  render(<AgentMapOpenAgentContext.Provider value={openAgent}><InspectorFallback kind="agents" catalog={catalog} roles={{}} individual={{ error: "", rows: [{ agent, overrides, routes: overrides.chat.routes }] }} onRolesChange={vi.fn()} /></AgentMapOpenAgentContext.Provider>);
  const row = screen.getByText("Gateway").closest("li")!;
  expect(row).toHaveTextContent("通常 2 本・予備 1 本（先頭 OpenAI · One）");
  const openLink = within(row).getByRole("link", { name: "開く →" });
  expect(openLink).toHaveAttribute("href", "/settings/agent-composition?view=agents&agent=b");
  fireEvent.click(openLink);
  expect(openAgent).toHaveBeenCalledWith("b");
  expect(within(row).getByRole("link", { name: "役割ごと →" })).toHaveAttribute("href", expect.stringContaining("/operations?tab=agents&agent=b&panel=role"));
  expect(chatRouteSummary({}, catalog)).toBe("");
  expect(chatRouteSummary({ chat: { routes: [{ kind: "llm", provider: "openai", model: "one" }] } }, catalog)).toBe("通常 1 本・予備 0 本（先頭 OpenAI · One）");
});

it("担当ごとの経路の説明は、会話と Job の工程での使われ方を言う", () => {
  render(<InspectorFallback kind="agents" catalog={catalog} roles={{}} individual={{ error: "", rows: [] }} onRolesChange={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: /担当ごとの経路/ }));
  expect(screen.getByText(/会話では、この並びを上から順に使います。Job の工程では、工程の表の候補のあとに使います/)).toBeInTheDocument();
  expect(screen.queryByText(/工程の候補が尽きたときに使われます/)).toBeNull();
});
