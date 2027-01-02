// @vitest-environment jsdom
/* eslint-disable no-restricted-syntax -- AppSelect test double. */
import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { openAiFreeModels, setOpenAiFreeModelsForTesting } from "@/lib/openai-free-models";
import { InspectorChat, InspectorTask } from "./inspector-entry";
import { InspectorSpecialty } from "./inspector-specialty";
import { InspectorFallback } from "./inspector-fallback";
import { RouteInspector } from "./inspector-route";
import { getExecutorState, type Catalog, type Team } from "./agent-map-model";

// The fixture OpenAI models one stand for models the free quota covers.
beforeEach(() => setOpenAiFreeModelsForTesting([...(openAiFreeModels() ?? []), "one"]));
vi.mock("@/components/ui/app-select", () => ({ AppSelect: ({ onValueChange, children, ...props }: React.ComponentProps<"select"> & { onValueChange: (value: string) => void }) => <select {...props} onChange={event => onValueChange(event.target.value)}>{children}</select> }));
vi.mock("@/components/ui/searchable-select", async importOriginal => ({ ...(await importOriginal<typeof import("@/components/ui/searchable-select")>()), SearchableSelect: (await import("./__tests__/searchable-select-double")).SearchableSelectDouble }));
const catalog = { current: { provider: "openai", model: "one" }, providers: [{ id: "openai", label: "OpenAI", models: [{ id: "one", label: "One" }] }, { id: "gemini", label: "Gemini", models: [{ id: "two", label: "Two" }] }] } as Catalog;
const team: Team = { provider_billing: {}, providers: [{ id: "grok", label: "Grok", available: true }] };
const specialty = { label: "成人", members: ["grok"], local_route: null, usable: ["grok"], agents: [], paid_fallback: false };
const individual = { rows: [], error: "" };
const key = (provider: string, model: string) => JSON.stringify(["llm", provider, model]);

it("Chat はカタログから選び、予備の設定を下書きに渡す", () => {
  const onRolesChange = vi.fn(); const onPrimaryChange = vi.fn();
  render(<InspectorChat catalog={catalog} primary={{ provider: "openai", model: "one" }} roles={{}} onPrimaryChange={onPrimaryChange} onRolesChange={onRolesChange} />);
  expect(screen.getByLabelText("全体の既定のモデル")).toHaveTextContent("One");
  expect(screen.getByLabelText("全体の既定のモデル")).toHaveTextContent("Two");
  expect(screen.getByText(/いまは OpenAI · One（無料枠）/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("switch", { name: "従量課金の予備へ進む" }));
  expect(onRolesChange).toHaveBeenCalledWith({ chat: { allow_paid_fallback: true } });
});
it("Task と専門チームの変更を下書きに渡す", () => {
  const task = vi.fn(); const spec = vi.fn();
  const ledger = vi.fn();
  render(<><InspectorTask onTaskChange={task} onApprovalChange={vi.fn()} /><InspectorSpecialty team={team} specialty={specialty} catalog={catalog} onChange={spec} onOpenLedger={ledger} /></>);
  fireEvent.change(screen.getByLabelText("同時に進める数"), { target: { value: "4" } });
  expect(task).toHaveBeenCalledWith(expect.objectContaining({ max_concurrent: 4 }));
  // 構成員は専門チームの設定で決まる: 入れる・外すのスイッチは無く、台帳へ案内する。
  expect(screen.queryByRole("switch", { name: /をチームに入れる/ })).toBeNull();
  expect(screen.queryByLabelText(/一般の仕事に使う上限/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "台帳を開く" }));
  expect(ledger).toHaveBeenCalled();
  fireEvent.click(screen.getByRole("switch", { name: "DeepInfra を最後の予備に使う（従量課金）" }));
  expect(spec).toHaveBeenLastCalledWith(expect.objectContaining({ paid_fallback: true, members: ["grok"] }));
});
it("専門チームに使える担当が無いときは赤い箱を出す", () => {
  render(<InspectorSpecialty team={{ ...team, providers: [{ id: "grok", label: "Grok", available: false }] }} specialty={specialty} catalog={catalog} onChange={vi.fn()} onOpenLedger={vi.fn()} />);
  expect(screen.getByRole("alert")).toHaveTextContent("使える担当がありません");
});
it("成人向けチームは台帳で決まった担当をサーバーの順に並べ、DeepInfra を最後に足し、接続状態を出す", () => {
  const four = { ...specialty, members: ["grok", "grok_bot", "local_llm"], paid_fallback: true, usable: ["grok", "local_llm"], local_detail: "Strata の uncensored-model を読み込み済み" };
  const providers = [{ id: "grok", label: "Grok", available: true }, { id: "grok_bot", label: "Grok Bot", available: true }, { id: "local_llm", label: "ローカル", available: false, status: "not_configured" }, { id: "deepinfra", label: "DeepInfra", available: true, api: true }];
  render(<InspectorSpecialty team={{ ...team, providers }} specialty={four} catalog={catalog} onChange={vi.fn()} onOpenLedger={vi.fn()} />);
  const rows = screen.getAllByRole("listitem").slice(0, 4);
  expect(rows.map(row => row.querySelector(".grow")!.textContent)).toEqual(["1. Grok Build", "2. Grok Bot", "3. ローカル LLM / Strata", "4. DeepInfra · DeepSeek V4 Flash従量課金（このチームだけ）"]);
  expect(rows.map(row => row.querySelector(".st")!.textContent)).toEqual(["使える", "使える", "使える", "使える"]);
  expect(rows[2].querySelector(".grow")).toHaveAttribute("title", "Strata の uncensored-model を読み込み済み");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
it("ローカルは usable に無ければ「サーバーエラー」、構成員が無い状態は「未確認」、DeepInfra がオフなら並ばない", () => {
  render(<InspectorSpecialty team={{ ...team, providers: [{ id: "grok", label: "Grok", available: true }] }} specialty={{ ...specialty, members: ["grok", "grok_bot", "local_llm", "muse"], usable: ["grok"], local_detail: "Strata に接続できません" }} catalog={catalog} onChange={vi.fn()} onOpenLedger={vi.fn()} />);
  const rows = screen.getAllByRole("listitem");
  expect(rows.map(row => row.querySelector(".grow")!.textContent)).toEqual(["1. Grok Build", "2. Grok Bot", "3. ローカル LLM / Strata", "4. Muse"]);
  expect(rows[1]).toHaveTextContent("未確認");
  expect(rows[2]).toHaveTextContent("サーバーエラー");
  expect(screen.getByRole("switch", { name: "DeepInfra を最後の予備に使う（従量課金）" })).toHaveAttribute("aria-checked", "false");
});
it("用途別の予備を追加する", () => {
  const change = vi.fn();
  render(<InspectorFallback kind="roles" catalog={catalog} roles={{}} individual={individual} onRolesChange={change} />);
  expect(screen.getAllByText("会話と同じモデルを使います。")).toHaveLength(4);
  fireEvent.change(screen.getByLabelText("コードの予備を追加"), { target: { value: key("gemini", "two") } });
  expect(change).toHaveBeenCalledWith({ code: { routes: [{ kind: "llm", provider: "gemini", model: "two" }] } });
});
it("用途別の複数候補を保持したまま並べ替え・入れ替え・外す・会話と同じに戻す", () => {
  const change = vi.fn();
  const routes = [{ kind: "llm" as const, provider: "openai", model: "one" }, { kind: "llm" as const, provider: "gemini", model: "two" }, { kind: "pool" as const, pool_id: "heavy" }];
  render(<InspectorFallback kind="roles" catalog={catalog} roles={{ review: { routes } }} pools={["heavy", "light"]} individual={individual} onRolesChange={change} />);
  const review = screen.getByRole("region", { name: "レビューの予備" });
  expect(within(review).getAllByRole("listitem")).toHaveLength(3);
  fireEvent.click(within(review).getByRole("button", { name: "OpenAI · One（無料枠） を下へ" }));
  expect(change).toHaveBeenLastCalledWith({ review: { routes: [routes[1], routes[0], routes[2]] } });
  fireEvent.click(within(review).getByRole("button", { name: "Free Team · 重い仕事用 を上へ" }));
  expect(change).toHaveBeenLastCalledWith({ review: { routes: [routes[0], routes[2], routes[1]] } });
  fireEvent.change(within(review).getByLabelText("レビューの予備 2"), { target: { value: JSON.stringify(["pool", "light"]) } });
  expect(change).toHaveBeenLastCalledWith({ review: { routes: [routes[0], { kind: "pool", pool_id: "light" }, routes[2]] } });
  fireEvent.click(within(review).getByRole("button", { name: "Gemini · Two を外す" }));
  expect(change).toHaveBeenLastCalledWith({ review: { routes: [routes[0], routes[2]] } });
  fireEvent.click(within(review).getByRole("button", { name: "会話と同じに" }));
  expect(change).toHaveBeenLastCalledWith({ review: { routes: [] } });
});
it("担当ごとの経路に印を付け、Operations へのリンクを出す", () => {
  const agent = (id: string, name: string) => ({ id, display_name: name, slug: id, state: "active" as const });
  render(<InspectorFallback kind="agents" catalog={catalog} roles={{}} individual={{ error: "", rows: [{ agent: agent("a", "成人向け担当"), overrides: { difficulty_routing: false }, routes: [] }, { agent: agent("b", "Gateway"), overrides: {}, routes: [{ kind: "llm", provider: "ollama", model: "x" }] }] }} onRolesChange={vi.fn()} />);
  expect(screen.getByText("個別の経路を持つ担当 2")).toBeInTheDocument();
  expect(screen.getByText("編成から外れています")).toBeInTheDocument();
  expect(screen.queryByText("無効な経路")).toBeNull();
  expect(screen.getAllByRole("link", { name: "開く →" })[0]).toHaveAttribute("href", expect.stringContaining("agent=a"));
});
it("経路のカード: 読み取り専用で、台帳の行（費用の段・性能点・予備の段）を見せ、台帳とその行へ案内する", () => {
  const openLedger = vi.fn(); const openExecutor = vi.fn();
  const provider = { id: "codex", label: "Codex CLI", available: true };
  const route = { kind: "llm" as const, provider: "codex-cli", model: "gpt-6.1-terra", effort: "medium", ledger_id: "codex_terra", score: 79, route_stage: "main" as const, use: "coding" as const };
  const { rerender } = render(<RouteInspector route={route} index={0} cellLabel="作業：コード・標準" provider={provider} state={getExecutorState(provider)} blocked={false} modelText="GPT-6.1 Terra（medium）" ledger={{ id: "codex_terra", label: "GPT-6.1 Terra（medium）", values: { cost_tier: "subscription", concurrency: 2, enabled: true } }} onOpenExecutor={openExecutor} onOpenLedger={openLedger} />);
  const kv = document.querySelector(".kv")!;
  expect(kv).toHaveTextContent("費用の段定額（週次枠）");
  expect(kv).toHaveTextContent("性能点79");
  expect(kv).toHaveTextContent("段通常");
  // No editing here: no model picker, no reorder or remove.
  expect(screen.queryByLabelText("モデル")).toBeNull();
  expect(screen.queryByRole("button", { name: "外す" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "台帳でこの行を見る" }));
  expect(openLedger).toHaveBeenCalledWith("codex_terra");
  rerender(<RouteInspector route={{ kind: "pool", pool_id: "heavy", route_stage: "reserve" }} index={5} cellLabel="作業：文章・調査・標準" provider={undefined} state={{ key: "unknown", tone: "neutral", word: "未確認" }} blocked={false} modelText="重い仕事用" onOpenExecutor={openExecutor} onOpenLedger={openLedger} />);
  expect(screen.getByText(/予備の段にサーバーが足す候補です/)).toBeInTheDocument();
  expect(screen.getByText(/· 予備の段$/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "台帳を開く" }));
  expect(openLedger).toHaveBeenLastCalledWith(undefined);
});
it("OpenAI は（無料枠）が既定で、（従量課金）は許可があるときだけ後ろに出る", () => {
  const onPrimaryChange = vi.fn(); const onOpenExecutor = vi.fn();
  const { rerender } = render(<InspectorChat catalog={catalog} primary={{ provider: "openai", model: "one" }} roles={{}} billing={{}} onPrimaryChange={onPrimaryChange} onRolesChange={vi.fn()} onOpenExecutor={onOpenExecutor} />);
  const select = () => screen.getByLabelText("全体の既定のモデル");
  expect(select()).toHaveTextContent("OpenAI · One（無料枠）");
  expect(select()).not.toHaveTextContent("従量課金");
  fireEvent.click(screen.getByRole("button", { name: "許可する →" }));
  expect(onOpenExecutor).toHaveBeenCalledWith("openai");
  rerender(<InspectorChat catalog={catalog} primary={{ provider: "openai", model: "one" }} roles={{}} billing={{ openai: "paid" }} onPrimaryChange={onPrimaryChange} onRolesChange={vi.fn()} onOpenExecutor={onOpenExecutor} />);
  const labels = [...select().querySelectorAll("option")].map(option => option.textContent);
  expect(labels.indexOf("OpenAI · One（従量課金）")).toBeGreaterThan(labels.indexOf("Gemini · Two"));
  expect(screen.queryByRole("button", { name: "許可する →" })).not.toBeInTheDocument();
  fireEvent.change(select(), { target: { value: JSON.stringify(["llm", "openai", "one", "paid"]) } });
  expect(onPrimaryChange).toHaveBeenLastCalledWith({ provider: "openai", model: "one", billing: "paid" });
});
it("課金で止まる経路は理由と直し方を出す", () => {
  const openai = { id: "openai", label: "OpenAI API", available: true, api: true };
  render(<RouteInspector route={{ kind: "llm", provider: "openai", model: "one", billing: "paid" }} index={0} cellLabel="レビュー・標準" provider={openai} state={getExecutorState(openai)} blocked modelText="One · 従量課金" onOpenExecutor={vi.fn()} onOpenLedger={vi.fn()} />);
  expect(screen.getByText(/従量課金の経路ですが、OpenAI API の課金が「無料枠だけ」/)).toBeInTheDocument();
});
it("Chat の候補は providers と未接続の chat_providers の両方から作る", () => {
  const withChat = { ...catalog, chat_providers: [{ id: "gpt-dots", label: "GPT dots", models: [], chat_status: { selectable: false } }] } as unknown as Catalog;
  render(<InspectorChat catalog={withChat} primary={{ provider: "openai", model: "one" }} roles={{}} onPrimaryChange={vi.fn()} onRolesChange={vi.fn()} />);
  expect(screen.getByLabelText("全体の既定のモデル")).toHaveTextContent("Gemini · Two");
});
