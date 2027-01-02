// @vitest-environment jsdom
/* eslint-disable no-restricted-syntax -- Native select in this test. */
import { render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { InspectorChat } from "./inspector-entry";
import type { Catalog } from "./agent-map-model";
vi.mock("@/components/ui/app-select", () => ({ AppSelect: ({ onValueChange, children, ...props }: React.ComponentProps<"select"> & { onValueChange: (value: string) => void }) => <select {...props} onChange={event => onValueChange(event.target.value)}>{children}</select> }));
vi.mock("@/components/ui/searchable-select", async importOriginal => ({ ...(await importOriginal<typeof import("@/components/ui/searchable-select")>()), SearchableSelect: (await import("./__tests__/searchable-select-double")).SearchableSelectDouble }));
afterEach(() => vi.unstubAllGlobals());
it("未準備の管理ローカルモデルだけ主モデルとして選べない", async () => {
  const fetchMock = vi.fn(async (url: string) => ({ ok: true, json: async () => ({ prepared: url.includes("ready"), done: true }) }));
  vi.stubGlobal("fetch", fetchMock);
  const catalog = { current: { provider: "openai", model: "one" }, providers: [{ id: "openai", label: "OpenAI", models: [{ id: "one", label: "One" }] }, { id: "openai_compatible_local", label: "Local", models: [{ id: "ready", label: "Ready", runtime: "strata" }, { id: "missing", label: "Missing", runtime: "llama_cpp" }] }], chat_providers: [{ id: "openai", label: "OpenAI", models: [{ id: "one", label: "One" }] }, { id: "openai_compatible_local", label: "Local", models: [{ id: "ready", label: "Ready" }, { id: "missing", label: "Missing" }] }] } as Catalog;
  render(<InspectorChat catalog={catalog} primary={{ provider: "openai", model: "one" }} roles={{}} onPrimaryChange={vi.fn()} onRolesChange={vi.fn()} />);
  const select = screen.getByLabelText("全体の既定のモデル");
  await waitFor(() => expect(within(select).getByRole("option", { name: /^Local · Ready/ })).toBeEnabled());
  expect(within(select).getByRole("option", { name: /^Local · Missing/ })).toBeDisabled();
  expect(screen.getByText(/未準備のローカルのモデルは、言語モデル/)).toBeInTheDocument();
  expect(within(screen.getByLabelText("予備を追加")).getByRole("option", { name: /^Local · Missing/ })).toBeEnabled();
  expect(fetchMock.mock.calls.filter(([url]) => String(url).includes("local-runtime"))).toHaveLength(2);
});
