// @vitest-environment jsdom
/* eslint-disable no-restricted-syntax -- AppSelect test double. */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AgentMapEditor } from "./agent-map-editor";
import { ModelRolesConflictError } from "@/lib/model-roles-api";
import * as fx from "./__tests__/agent-map-fixture";
import { AGENT_ROLES } from "@/components/operations/agents/agent-model-overrides";
import { createDraftState, draftFromTeam, getChanges } from "./agent-map-state";
import { readStoredDraft, refreshDraftDetection, sameSaved, writeStoredDraft } from "./agent-map-draft-store";

const { request, catalog, roles, agents, router, confirm } = vi.hoisted(() => ({ request: vi.fn(), catalog: vi.fn(), roles: { get: vi.fn(), put: vi.fn() }, agents: { list: vi.fn(), revisions: vi.fn() }, router: { push: vi.fn() }, confirm: vi.fn() }));
vi.mock("../llm-model-section-types", async importOriginal => ({ ...(await importOriginal<object>()), pyFetch: request }));
vi.mock("@/lib/chat-api", () => ({ getLlmModelCatalog: catalog }));
vi.mock("@/lib/model-roles-api", async importOriginal => ({ ...(await importOriginal<object>()), modelRolesApi: roles }));
vi.mock("@/lib/agents-api", () => ({ agentApi: agents }));
vi.mock("@/components/operations/agents/route-options", () => ({ useRouteOptions: () => ({ poolIds: ["heavy", "light", "coordinator"], providers: [] }) }));
vi.mock("@xyflow/react", () => import("./__tests__/xyflow-mock"));
vi.mock("next/navigation", () => ({ useRouter: () => router }));
vi.mock("next/link", () => ({ default: ({ href, children, ...props }: React.ComponentProps<"a">) => <a href={href} {...props}>{children}</a> }));
vi.mock("@/hooks/use-confirm", () => ({ useConfirm: () => confirm }));
vi.mock("@/components/ui/app-select", () => ({ AppSelect: ({ onValueChange, children, ...props }: React.ComponentProps<"select"> & { onValueChange: (value: string) => void }) => <select {...props} onChange={event => onValueChange(event.target.value)}>{children}</select> }));
vi.mock("@/components/ui/searchable-select", async importOriginal => ({ ...(await importOriginal<typeof import("@/components/ui/searchable-select")>()), SearchableSelect: (await import("./__tests__/searchable-select-double")).SearchableSelectDouble }));

type Call = { path: string; method: string; body: { key?: string; value?: Record<string, unknown> } & Record<string, unknown> };
let calls: Call[] = [];
let failEngine = false;
const teamPatches = () => calls.filter(call => call.body?.key === "agent_jobs.team");
const previews = () => calls.filter(call => call.body?.key === "agent_jobs.preview");
beforeEach(() => {
  calls = []; failEngine = false; localStorage.clear(); sessionStorage.clear();
  vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  router.push.mockReset(); confirm.mockReset(); confirm.mockResolvedValue(true);
  request.mockReset(); catalog.mockReset(); roles.get.mockReset(); roles.put.mockReset(); agents.list.mockReset(); agents.revisions.mockReset();
  catalog.mockResolvedValue(fx.catalog());
  roles.get.mockResolvedValue(fx.modelRoles());
  roles.put.mockImplementation(async (version: number, value: unknown) => ({ version: version + 1, roles: value }));
  agents.list.mockResolvedValue({ agents: fx.agents() });
  agents.revisions.mockImplementation(async (id: string) => fx.revisions(id));
  request.mockImplementation(async (path: string, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ path, method: init?.method ?? "GET", body });
    if (path === "/llm/engine") { if (failEngine) throw new Error("engine down"); return { success: true }; }
    if (init?.method === "PATCH" && body.key === "agent_jobs.preview") {
      return { routes: structuredClone(fx.AUTO), route_uses: fx.ROUTE_USES, warnings: [] };
    }
    if (init?.method === "PATCH") return { success: true };
    return { settings: { job_team: { ...fx.initialTeam(), providers: fx.providers() } } };
  });
});
afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });

const pageBar = () => document.querySelector<HTMLElement>(".am-ident")!;
async function openSection(initialSelection?: "chat" | "fallback" | "specialty") {
  render(<AgentMapEditor initialSelection={initialSelection} />);
  await waitFor(() => expect(pageBar()).toHaveTextContent("使える 13"));
  expect(screen.getByRole("heading", { level: 1, name: "エージェント編成" })).toBeInTheDocument();
  expect(pageBar()).toHaveTextContent("▲ 要対応 2");
  await waitFor(() => expect(document.querySelector('.react-flow__node[data-id="route:plan:standard:0"]')).not.toBeNull());
  await waitFor(() => expect(previews().length).toBeGreaterThan(0));
}
const node = (id: string) => document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}"]`)!;
const panel = () => screen.getByRole("complementary", { name: /の詳細/ });
const ledgerRow = (id: string) => document.querySelector<HTMLElement>(`tr[data-ledger-id="${id}"]`)!;
const showView = (name: "図" | "一覧" | "台帳") => fireEvent.click(within(screen.getByRole("group", { name: "表示" })).getByRole("button", { name: name }));
function editWork() {
  fireEvent.click(within(screen.getByLabelText("担当（契約）の一覧")).getByRole("button", { name: /^Muse、/ }));
  fireEvent.click(within(panel()).getByRole("button", { name: "作業不可" }));
}
async function confirmSave() {
  fireEvent.click(screen.getByRole("button", { name: /^保存$|見込みを計算中/ }));
  const dialog = await screen.findByRole("dialog", { name: "保存の確認" });
  await waitFor(() => expect(within(dialog).getByRole("button", { name: "保存する" })).toBeEnabled());
  return dialog;
}

it("本番の値で見出しに要約を出し、担当の選択と難易度の切り替えができる", async () => {
  await openSection();
  const roster = screen.getByLabelText("担当（契約）の一覧");
  expect(within(roster).getByRole("button", { name: "要対応 2" })).toBeInTheDocument();
  expect(within(roster).getByRole("button", { name: "出番なし 3" })).toBeInTheDocument();
  // The cells are the server's preview: read-only, the reserve stage framed, no ＋.
  expect(node("lane:plan")).toHaveTextContent("設計・統括");
  expect(node("route:plan:standard:3").querySelector(".n")).toHaveClass("reserve");
  expect(document.querySelector('.react-flow__node[data-id^="add:"]')).toBeNull();
  fireEvent.click(within(roster).getByRole("button", { name: /^Codex CLI、/ }));
  expect(panel()).toHaveTextContent("残 63%（実測）");
  expect(node("route:work_workspace:standard:2").querySelector(".n")).toHaveClass("is-hl");
  expect(node("route:plan:standard:0").querySelector(".n")).toHaveClass("is-dim");
  const difficulty = screen.getByRole("group", { name: "難易度" });
  fireEvent.click(within(difficulty).getByRole("button", { name: /^軽い/ }));
  expect(within(difficulty).getByRole("button", { name: /^軽い/ })).toHaveAttribute("aria-pressed", "true");
  expect(node("route:work:light:4")).toHaveTextContent("OpenAI API");
  fireEvent.click(within(difficulty).getByRole("button", { name: "3段で比べる" }));
  expect(node("route:plan:hard:0")).toHaveTextContent("Claude Code");
  expect(localStorage.getItem("agent-map-tier")).toBe("compare");
});

it("台帳の行には使用スイッチがなく、モデル設定と状態を表示する", async () => {
  await openSection();
  showView("台帳");
  const row = ledgerRow("haiku");
  expect(row).toHaveTextContent("いまのプランでは使えません");
  expect(row).toHaveTextContent("有効");
  expect(within(row).queryByRole("switch")).toBeNull();
});

it("経路のカードは読み取り専用で、「台帳でこの行を見る」で台帳を開きその行を示す", async () => {
  await openSection();
  fireEvent.click(node("route:work_workspace:standard:2"));
  expect(panel()).toHaveTextContent("定額（週次枠）");
  expect(panel()).toHaveTextContent("性能点");
  expect(within(panel()).queryByRole("button", { name: "外す" })).toBeNull();
  fireEvent.click(within(panel()).getByRole("button", { name: "台帳でこの行を見る" }));
  expect(screen.getByLabelText("モデルの台帳")).toBeInTheDocument();
  expect(ledgerRow("codex_terra")).toHaveClass("is-selected");
  expect(screen.queryByRole("complementary", { name: /の詳細/ })).toBeNull();
  // The lane panel says which uses each difficulty picks from.
  showView("図");
  await waitFor(() => expect(node("lane:work")).not.toBeNull());
  fireEvent.click(node("lane:work"));
  expect(panel()).toHaveTextContent("作業担当");
  fireEvent.click(within(screen.getByRole("group", { name: "難易度" })).getByRole("button", { name: "3段で比べる" }));
  await waitFor(() => expect(panel()).toHaveTextContent("作業担当・簡単な判断"));
});
it("担当の詳細には使用スイッチや優先順がない", async () => {
  await openSection();
  fireEvent.click(within(screen.getByLabelText("担当（契約）の一覧")).getByRole("button", { name: /^Kimi API、/ }));
  expect(within(panel()).queryByRole("switch", { name: "Kimi APIを使う" })).toBeNull();
  expect(within(panel()).queryByRole("button", { name: "優先順を上げる" })).toBeNull();
});

it("担当ごとの PC 作業を切り替え、下見と保存に変えた担当だけを送る", async () => {
  await openSection();
  const roster = screen.getByLabelText("担当（契約）の一覧");
  expect(within(roster).getByRole("button", { name: /^GPT dots、/ })).not.toHaveTextContent("PC 作業不可");
  fireEvent.click(within(roster).getByRole("button", { name: /^Muse、/ }));
  const work = within(panel()).getByRole("group", { name: "Museの PC 作業" });
  expect(within(work).getByRole("button", { name: "作業可能" })).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(within(work).getByRole("button", { name: "作業不可" }));
  expect(within(work).getByRole("button", { name: "作業不可" })).toHaveAttribute("aria-pressed", "true");
  expect(panel()).toHaveTextContent("ファイルを触る工程（作業：コード）では使いません");
  expect(await screen.findByText("Muse を作業不可にしました")).toBeInTheDocument();
  expect(screen.getByText("未保存の変更 1")).toBeInTheDocument();
  expect(within(roster).getByRole("button", { name: /^Muse、/ })).toHaveTextContent("PC 作業不可");
  // The automatic cells depend on it: one more preview, carrying only the change.
  await waitFor(() => expect(previews()).toHaveLength(2));
  expect(previews()[1].body.value!.workspace_work).toEqual({ muse: false });
  // GPT dots: 作業不可, then back to its default (作業可能) cancels the change.
  fireEvent.click(within(roster).getByRole("button", { name: /^GPT dots、/ }));
  fireEvent.click(within(panel()).getByRole("button", { name: "作業不可" }));
  fireEvent.click(within(panel()).getByRole("button", { name: "作業可能" }));
  fireEvent.click(within(roster).getByRole("button", { name: /^Codex CLI、/ }));
  fireEvent.click(within(panel()).getByRole("button", { name: "作業不可" }));
  const dialog = await confirmSave();
  expect(within(dialog).getByText("担当の PC 作業（作業可能・作業不可）")).toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole("button", { name: "保存する" }));
  await waitFor(() => expect(teamPatches()).toHaveLength(1));
  expect(teamPatches()[0].body.value!.workspace_work).toEqual({ muse: false, codex: false });
  // Back to the default after saving is sent as null.
  fireEvent.click(within(panel()).getByRole("button", { name: "作業可能" }));
  const second = await confirmSave();
  fireEvent.click(within(second).getByRole("button", { name: "保存する" }));
  await waitFor(() => expect(teamPatches()).toHaveLength(2));
  expect(teamPatches()[1].body.value!.workspace_work).toEqual({ codex: null });
});

it("作業不可の担当が作業：コードの見込みに残っていれば、飛ばされると分かる", async () => {
  await openSection();
  fireEvent.click(within(screen.getByLabelText("担当（契約）の一覧")).getByRole("button", { name: /^Codex CLI、/ }));
  fireEvent.click(within(panel()).getByRole("button", { name: "作業不可" }));
  const card = node("route:work_workspace:standard:2");
  expect(card.querySelector(".n")).toHaveClass("nowork");
  expect(card).toHaveTextContent("PC 作業不可");
  expect(card).toHaveAttribute("aria-label", expect.stringContaining("PC 作業不可のため使われない"));
  fireEvent.click(card);
  expect(panel()).toHaveTextContent("この工程では飛ばされます");
  // Text stages are not affected.
  expect(node("route:work:standard:2").querySelector(".n")).not.toHaveClass("nowork");
});
it("旧下書きの設定から現行の項目だけを戻す", () => {
  const current = draftFromTeam(fx.initialTeam());
  const previous = { ...current, obsolete: true, response_timeouts: { muse: 15 } };
  const restored = refreshDraftDetection(previous, current);
  expect(restored).not.toHaveProperty("obsolete");
  expect(restored.response_timeouts).toEqual({ muse: 15 });
});

it("未保存の下書きをタブに保持し、戻ったら復元する。設定が変わっていたら復元しない", async () => {
  const first = render(<AgentMapEditor />);
  await waitFor(() => expect(document.querySelector('.react-flow__node[data-id="route:plan:standard:0"]')).not.toBeNull());
  await waitFor(() => expect(previews().length).toBeGreaterThan(0));
  editWork();
  expect(await screen.findByText("未保存の変更 1")).toBeInTheDocument();
  await waitFor(() => expect(sessionStorage.getItem("agent-map-draft")).not.toBeNull());
  first.unmount();
  const original = request.getMockImplementation()!;
  request.mockImplementation(async (path: string, init?: RequestInit) => {
    const result = await original(path, init);
    if (path === "/settings" && !init?.method) {
      const team = result.settings.job_team;
      team.specialty_teams.nsfw.usable = [];
      team.specialty_teams.nsfw.agents = [];
      team.specialty_teams.nsfw.label = "変化した検出表示";
      team.providers[0].status = "changed";
      team.auto_routes = {};
      team.response_timeouts = Object.fromEntries(Object.entries(team.response_timeouts).reverse());
    }
    return result;
  });
  render(<AgentMapEditor />);
  expect(await screen.findByText("保存していなかった変更を戻しました")).toBeInTheDocument();
  expect(screen.getByText("未保存の変更 1")).toBeInTheDocument();
  await waitFor(() => expect(previews().at(-1)!.body.value!.workspace_work).toEqual({ muse: false }));
  // 元に戻す clears the kept draft once nothing is unsaved.
  fireEvent.click(within(screen.getByRole("toolbar")).getByRole("button", { name: "元に戻す" }));
  await waitFor(() => expect(sessionStorage.getItem("agent-map-draft")).toBeNull());
});

it("用途別設定の取得が完了するまで保持した下書きを判定しない", async () => {
  const first = render(<AgentMapEditor />);
  await waitFor(() => expect(previews().length).toBeGreaterThan(0));
  editWork();
  await waitFor(() => expect(sessionStorage.getItem("agent-map-draft")).not.toBeNull());
  first.unmount();
  let resolveRoles!: (value: ReturnType<typeof fx.modelRoles>) => void;
  roles.get.mockReturnValue(new Promise(resolve => { resolveRoles = resolve; }));
  render(<AgentMapEditor />);
  await waitFor(() => expect(pageBar()).toBeInTheDocument());
  expect(screen.queryByText(/保存していなかった変更を戻しました|そのあと設定が変わったため/)).not.toBeInTheDocument();
  expect(sessionStorage.getItem("agent-map-draft")).not.toBeNull();
  await act(async () => resolveRoles(fx.modelRoles()));
  expect(await screen.findByText("保存していなかった変更を戻しました")).toBeInTheDocument();
});

it("保持した下書きの元の値がサーバーで変わっていたら、復元せずに知らせる", async () => {
  const stored = { saved: { ...JSON.parse(JSON.stringify(fx.initialTeam())), task_dispatch: { enabled: false, max_concurrent: 1, max_auto_retries: 0 } }, draft: {}, history: [] };
  sessionStorage.setItem("agent-map-draft", JSON.stringify(stored));
  await openSection();
  expect(await screen.findByText(/前回の保存していない変更は、そのあと設定が変わったため戻していません/)).toBeInTheDocument();
  expect(screen.queryByText(/未保存の変更/)).not.toBeInTheDocument();
  expect(sessionStorage.getItem("agent-map-draft")).toBeNull();
});

it("Chat の相談窓口を変えると、編成 → /llm/engine → /model-roles の順に保存し、途中の失敗を文で出す", async () => {
  await openSection("chat");
  await waitFor(() => expect(panel()).toBeInTheDocument());
  const chat = panel();
  expect(chat).toHaveTextContent("全体の既定のモデル");
  fireEvent.change(within(chat).getByLabelText("全体の既定のモデル"), { target: { value: JSON.stringify(["llm", "openai", "gpt-5.6-sol"]) } });
  fireEvent.change(within(chat).getByLabelText("予備を追加"), { target: { value: JSON.stringify(["llm", "openrouter", "openrouter/free"]) } });
  failEngine = true;
  let dialog = await confirmSave();
  expect(within(dialog).getByText("全体の既定のモデル")).toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole("button", { name: "保存する" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("編成（担当・利用枠など）は保存しました。Chat の主モデルを保存できませんでした。残りは未保存のままです。");
  expect(roles.put).not.toHaveBeenCalled();
  failEngine = false;
  dialog = await confirmSave();
  fireEvent.click(within(dialog).getByRole("button", { name: "保存する" }));
  await waitFor(() => expect(roles.put).toHaveBeenCalled());
  const order = calls.filter(call => call.body?.key === "agent_jobs.team" || call.path === "/llm/engine").map(call => call.path === "/llm/engine" ? "engine" : "team");
  expect(order).toEqual(["team", "engine", "team", "engine"]);
  expect(calls.find(call => call.path === "/llm/engine" && call.method === "POST")!.body).toEqual({ provider: "openai", model: "gpt-5.6-sol", settings: { reasoning_effort: "high" } });
  expect(roles.put).toHaveBeenCalledWith(7, expect.objectContaining({ chat: { fallbacks: [{ kind: "llm", provider: "openrouter", model: "openrouter/free" }], allow_paid_fallback: false } }));
});

it("専門チームと Task の自動着手を編集して保存する", async () => {
  await openSection();
  // 図の枠: 構成員は専門チームの設定（サーバーの順）、最後に DeepInfra（従量課金）。ローカルはモデル名と状態の説明（ホバー）
  expect(["local_llm", "grok", "grok_bot", "muse", "hiapi", "deepinfra"].map(id => !!node(`spec:${id}`))).toEqual([true, true, true, true, true, true]);
  expect(node("spec:deepinfra")).toHaveTextContent("従量課金（このチームだけ）");
  expect(node("spec:local_llm")).toHaveTextContent("サーバーエラー · モデル 自動");
  expect(node("spec:local_llm").querySelector(".s")).toHaveAttribute("title", "設定済み接続先に接続できません");
  expect(node("spec:paid")).toHaveTextContent("DeepInfra 使う");
  fireEvent.click(node("spec:team"));
  expect(within(panel()).queryByRole("switch", { name: /をチームに入れる/ })).toBeNull();
  fireEvent.click(screen.getByRole("switch", { name: "DeepInfra を最後の予備に使う（従量課金）" }));
  expect(node("spec:paid")).toHaveTextContent("DeepInfra 使わない");
  expect(document.querySelector('.react-flow__node[data-id="spec:deepinfra"]')).toBeNull();
  fireEvent.click(node("entry:task"));
  fireEvent.click(screen.getByRole("switch", { name: "Task を自動で始める" }));
  expect(node("entry:task")).toHaveTextContent("オフ");
  const dialog = await confirmSave();
  fireEvent.click(within(dialog).getByRole("button", { name: "保存する" }));
  await waitFor(() => expect(teamPatches()).toHaveLength(1));
  const value = teamPatches()[0].body.value!;
  expect(value.specialty_teams).toEqual({ nsfw: { local_route: null, paid_fallback: false } });
  expect(value.task_dispatch).toEqual({ enabled: false, max_concurrent: 3, max_auto_retries: 2 });
});

it("成人向けチームの「台帳を開く」で台帳を開く", async () => {
  await openSection("specialty");
  await waitFor(() => expect(screen.getByRole("complementary", { name: "専門チームの詳細" })).toBeInTheDocument());
  fireEvent.click(within(panel()).getByRole("button", { name: "台帳を開く" }));
  expect(screen.getByLabelText("モデルの台帳")).toBeInTheDocument();
  expect(ledgerRow("grok_build")).toHaveTextContent("75");
});
it("狭い幅では一覧を開き、シートを閉じると選択元にフォーカスを戻す", async () => {
  vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  render(<AgentMapEditor />);
  await waitFor(() => expect(pageBar()).toHaveTextContent("使える 13"));
  const list = screen.getByLabelText("エージェント編成の一覧");
  expect(screen.queryByLabelText("担当（契約）の一覧")).not.toBeInTheDocument();
  const trigger = within(list).getByRole("button", { name: /Task の自動着手/ });
  trigger.focus(); fireEvent.click(trigger);
  const sheet = screen.getByRole("dialog", { name: "入口の詳細" });
  expect(sheet).toHaveAttribute("aria-modal", "false");
  fireEvent.change(within(sheet).getByLabelText("同時に進める数"), { target: { value: "4" } });
  expect(screen.getByText(/未保存の変更/)).toBeInTheDocument();
  fireEvent.click(within(sheet).getByRole("button", { name: "パネルを閉じる" }));
  await waitFor(() => expect(trigger).toHaveFocus());
  fireEvent.click(within(list).getByRole("button", { name: /計画・標準の 1 番目、Claude Code/ }));
  const routeSheet = screen.getByRole("dialog", { name: "計画・標準の詳細" });
  fireEvent.click(within(routeSheet).getByRole("button", { name: "台帳でこの行を見る" }));
  // The ledger is reachable on a narrow screen too; it scrolls inside its own box.
  expect(screen.getByLabelText("モデルの台帳")).toBeInTheDocument();
  expect(ledgerRow("claude_opus")).toHaveClass("is-selected");
});

it("localStorage が拒否されても一覧を操作できる", async () => {
  const read = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("denied"); });
  const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("denied"); });
  await openSection();
  fireEvent.click(within(screen.getByRole("group", { name: "表示" })).getByRole("button", { name: "一覧" }));
  expect(screen.getByLabelText("エージェント編成の一覧")).toBeInTheDocument();
  read.mockRestore(); write.mockRestore();
});


it("保存中の編集は未保存として残り、次の保存で送る", async () => {
  await openSection();
  editWork();
  const original = request.getMockImplementation()!;
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  let held = false;
  request.mockImplementation(async (path: string, init?: RequestInit) => {
    const result = original(path, init);
    if (!held && init?.method === "PATCH" && JSON.parse(String(init.body)).key === "agent_jobs.team") {
      held = true;
      await pending;
    }
    return result;
  });
  const dialog = await confirmSave();
  fireEvent.click(within(dialog).getByRole("button", { name: "保存する" }));
  await waitFor(() => expect(teamPatches()).toHaveLength(1));
  fireEvent.click(node("entry:task"));
  fireEvent.click(screen.getByRole("switch", { name: "Task を自動で始める" }));
  await act(async () => { release(); });
  await waitFor(() => expect(screen.getByText(/未保存の変更 [1-9]/)).toBeInTheDocument());
  expect(screen.getByRole("button", { name: "保存" })).toBeEnabled();
  expect(teamPatches()[0].body.value!.workspace_work).toEqual({ muse: false });
  const second = await confirmSave();
  fireEvent.click(within(second).getByRole("button", { name: "保存する" }));
  await waitFor(() => expect(teamPatches()).toHaveLength(2));
  expect(teamPatches()[1].body.value!.task_dispatch).toMatchObject({ enabled: false });
});

async function changeFallbacks() {
  fireEvent.click(node("entry:chat"));
  await waitFor(() => expect(panel()).toHaveTextContent("全体の既定のモデル"));
  fireEvent.change(within(panel()).getByLabelText("予備を追加"), { target: { value: JSON.stringify(["llm", "openrouter", "openrouter/free"]) } });
  fireEvent.click(node("fallback:roles"));
  fireEvent.change(within(panel()).getByLabelText("コードの予備を追加"), { target: { value: JSON.stringify(["llm", "openai", "gpt-5.6-sol"]) } });
}

it("役割の競合時は最新の他の役割と編集中の役割を合成して再送する", async () => {
  const latest = fx.modelRoles();
  latest.version = 8;
  latest.roles.image_generation = { primary: { kind: "llm", provider: "openai", model: "new-image" } };
  roles.get.mockResolvedValueOnce(fx.modelRoles()).mockResolvedValueOnce(latest);
  roles.put.mockRejectedValueOnce(new ModelRolesConflictError());
  await openSection();
  await changeFallbacks();
  const dialog = await confirmSave();
  fireEvent.click(within(dialog).getByRole("button", { name: "保存する" }));
  await waitFor(() => expect(roles.put).toHaveBeenCalledTimes(2));
  expect(roles.put).toHaveBeenNthCalledWith(2, 8, expect.objectContaining({
    image_generation: latest.roles.image_generation,
    chat: { fallbacks: [{ kind: "llm", provider: "openrouter", model: "openrouter/free" }], allow_paid_fallback: false },
    code: { routes: [{ kind: "llm", provider: "openai", model: "gpt-5.6-sol" }] },
  }));
  expect(await screen.findByText("保存しました。次に始まる工程から適用されます。")).toBeInTheDocument();
});

it("役割の再送も競合したら失敗を表示し未保存のままにする", async () => {
  roles.put.mockRejectedValue(new ModelRolesConflictError());
  await openSection();
  await changeFallbacks();
  const dialog = await confirmSave();
  fireEvent.click(within(dialog).getByRole("button", { name: "保存する" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Chat の予備と用途別の予備を保存できませんでした");
  expect(roles.put).toHaveBeenCalledTimes(2);
  expect(screen.getByText(/未保存の変更 [1-9]/)).toBeInTheDocument();
});

it("一覧から Esc でパネルを閉じ、選んだ担当へフォーカスを戻す", async () => {
  await openSection();
  const roster = screen.getByLabelText("担当（契約）の一覧");
  const item = within(roster).getByRole("button", { name: /^Codex CLI、/ });
  item.focus(); fireEvent.click(item);
  expect(panel()).toBeInTheDocument();
  fireEvent.keyDown(item, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("complementary", { name: /の詳細/ })).not.toBeInTheDocument());
  await waitFor(() => expect(item).toHaveFocus());
});

it("言語モデルのリンクから、Chat の相談窓口・用途別の予備を選んだ状態で開く", async () => {
  await openSection("fallback");
  await waitFor(() => expect(screen.getByRole("complementary", { name: "予備の詳細" })).toBeInTheDocument());
  expect(previews()).toHaveLength(1);
});

it("Agent Map の成人向けの Agent から、成人向けチームを選んだ状態で開く（開いたあとの切り替えでも選ぶ）", async () => {
  await openSection("specialty");
  await waitFor(() => expect(screen.getByRole("complementary", { name: "専門チームの詳細" })).toBeInTheDocument());
  cleanup();
  const view = render(<AgentMapEditor />);
  await waitFor(() => expect(pageBar()).toHaveTextContent("使える 13"));
  expect(screen.queryByRole("complementary", { name: "専門チームの詳細" })).toBeNull();
  view.rerender(<AgentMapEditor focusSelection={{ select: "specialty", key: 1 }} />);
  await waitFor(() => expect(screen.getByRole("complementary", { name: "専門チームの詳細" })).toBeInTheDocument());
});

it("未保存の変更があると、ページを離れる前に確かめる", async () => {
  await openSection();
  const back = screen.getByRole("link", { name: "設定に戻る" });
  expect(back).toHaveAttribute("href", "/settings#agent-composition");
  editWork();
  expect(await screen.findByText("未保存の変更 1")).toBeInTheDocument();
  confirm.mockResolvedValueOnce(false);
  const stayed = fireEvent.click(back);
  expect(stayed).toBe(false);
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
  expect(confirm.mock.calls[0][0]).toMatchObject({ confirmLabel: "破棄して移動", cancelLabel: "このページに残る" });
  // The panel links go to the settings section after the same question.
  fireEvent.click(within(screen.getByLabelText("担当（契約）の一覧")).getByRole("button", { name: /^Codex CLI、/ }));
  fireEvent.click(within(panel()).getByRole("button", { name: "AI利用枠で詳しく見る →" }));
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/settings#provider-usage-limits"));
  expect(confirm).toHaveBeenCalledTimes(2);
});

it("実績による補正を小数第一位に丸める", async () => {
  const providers = fx.providers();
  const exhausted = providers.find(p => p.id === "gpt-5.6-luna") ?? providers.find(p => p.quota?.effective_weekly_hours != null)!;
  exhausted.quota!.effective_weekly_hours = 18.036339626666667;
  const original = request.getMockImplementation()!;
  request.mockImplementation(async (path: string, init?: RequestInit) => {
    const result = await original(path, init);
    if (!init?.method && path === "/settings") result.settings.job_team.providers = providers;
    return result;
  });
  await openSection();
  const roster = screen.getByLabelText("担当（契約）の一覧");
  fireEvent.click(within(roster).getByRole("button", { name: new RegExp(exhausted.label ?? exhausted.id) }));
  expect(panel()).toHaveTextContent("約 18 時間で残高切れ");
});


it("会話タイトルは担当の上書きに含まれず、下書きに保持され差分として検出される", () => {
  expect(AGENT_ROLES).not.toContain("title");
  const saved = { ...draftFromTeam(fx.initialTeam()), modelRoles: {} };
  const draft = { ...saved, modelRoles: { title: { routes: [{ kind: "llm" as const, provider: "ollama", model: "test" }] } } };
  expect(getChanges(saved, draft)).toContain("用途別の予備");
  const state = { ...createDraftState(saved), draft };
  writeStoredDraft(state);
  const stored = readStoredDraft();
  expect(stored?.draft.modelRoles?.title).toEqual(draft.modelRoles.title);
  expect(stored && sameSaved(stored, saved)).toBe(true);
  expect(stored && sameSaved(stored, draft)).toBe(false);
});

it("Chat の主モデルを（従量課金）にすると billing を付けて保存する", async () => {
  const original = request.getMockImplementation()!;
  request.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path.startsWith("/llm/engine?")) { return { llm_billing: null }; }
    const result = await original(path, init);
    if (path === "/settings" && !init?.method) result.settings.job_team.provider_billing = { openai: "paid" };
    return result;
  });
  await openSection("chat");
  await waitFor(() => expect(panel()).toBeInTheDocument());
  const chat = panel();
  fireEvent.change(within(chat).getByLabelText("全体の既定のモデル"), { target: { value: JSON.stringify(["llm", "openai", "gpt-5.6-sol", "paid"]) } });
  expect(within(chat).getByText(/いまは OpenAI · GPT-5.6 Sol（従量課金）/)).toBeInTheDocument();
  const dialog = await confirmSave();
  fireEvent.click(within(dialog).getByRole("button", { name: "保存する" }));
  await waitFor(() => expect(calls.some(call => call.path === "/llm/engine" && call.method === "POST")).toBe(true));
  expect(calls.find(call => call.path === "/llm/engine" && call.method === "POST")!.body).toEqual({ provider: "openai", model: "gpt-5.6-sol", settings: { reasoning_effort: "high" }, billing: "paid" });
});

it("課金を「無料枠だけ」に戻して保存すると、従量課金の指定を外して送り、外した件数を見せる", async () => {
  const original = request.getMockImplementation()!;
  const paid = { kind: "llm" as const, provider: "openai", model: "gpt-5.6-sol", billing: "paid" as const };
  const withPaid = () => { const value = fx.modelRoles(); value.roles.code = { routes: [paid] }; return value; };
  roles.get.mockImplementation(async () => withPaid());
  request.mockImplementation(async (path: string, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (init?.method === "PATCH" && body?.key === "agent_jobs.team") { calls.push({ path, method: "PATCH", body }); return { success: true, warnings: ["OpenAI の従量課金の指定を 1 件外しました。"] }; }
    const result = await original(path, init);
    if (path === "/settings" && !init?.method) result.settings.job_team.provider_billing = { openai: "paid" };
    return result;
  });
  render(<AgentMapEditor />);
  await waitFor(() => expect(pageBar()).toHaveTextContent("使える 13"));
  await waitFor(() => expect(previews().length).toBeGreaterThan(0));
  fireEvent.click(within(screen.getByLabelText("担当（契約）の一覧")).getByRole("button", { name: /^OpenAI API、/ }));
  fireEvent.change(within(panel()).getByLabelText("OpenAI APIの課金"), { target: { value: "free" } });
  await waitFor(() => expect(within(panel()).getByText("従量課金の経路 1 件")).toBeInTheDocument());
  const dialog = await confirmSave();
  fireEvent.click(within(dialog).getByRole("button", { name: "保存する" }));
  expect(await screen.findByText("▲ OpenAI の従量課金の指定を 1 件外しました。（「（無料枠）」の経路に戻しました）")).toBeInTheDocument();
  const sent = teamPatches().at(-1)!.body.value as { provider_billing: Record<string, string> };
  expect(sent.provider_billing.openai).toBe("free");
  expect(sent).not.toHaveProperty("difficulty_routes");
});
it("未保存の変更は「変更を破棄」でまとめて保存済みの状態に戻せる（確認つき、変更がなければ出ない）", async () => {
  await openSection();
  const toolbar = within(screen.getByRole("toolbar"));
  expect(toolbar.queryByRole("button", { name: "変更を破棄" })).not.toBeInTheDocument();
  editWork();
  fireEvent.click(node("entry:task"));
  fireEvent.click(screen.getByRole("switch", { name: "Task を自動で始める" }));
  expect(await screen.findByText(/未保存の変更 [2-9]/)).toBeInTheDocument();
  confirm.mockResolvedValueOnce(false);
  fireEvent.click(toolbar.getByRole("button", { name: "変更を破棄" }));
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
  expect(confirm.mock.calls[0][0]).toMatchObject({ confirmLabel: "変更を破棄", destructive: true });
  expect(screen.getByText(/未保存の変更 [2-9]/)).toBeInTheDocument();
  fireEvent.click(toolbar.getByRole("button", { name: "変更を破棄" }));
  await waitFor(() => expect(screen.queryByText(/未保存の変更/)).not.toBeInTheDocument());
  expect(toolbar.queryByRole("button", { name: "変更を破棄" })).not.toBeInTheDocument();
  expect(toolbar.getByRole("button", { name: "元に戻す" })).toBeDisabled();
});

it("プレビューの警告はサーバーの文言のまま見せる", async () => {
  const original = request.getMockImplementation()!;
  request.mockImplementation(async (path: string, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (init?.method === "PATCH" && body?.key === "agent_jobs.preview") { const result = await original(path, init); return { ...result, warnings: ["保存すると、OpenAI の従量課金の指定を 2 件外します。"] }; }
    return original(path, init);
  });
  render(<AgentMapEditor />);
  expect(await screen.findByText("▲ 保存すると、OpenAI の従量課金の指定を 2 件外します。")).toBeInTheDocument();
});

it("モデル一覧の読み込みに失敗しても、つながり直したら自動で読み直して案内を消す", async () => {
  catalog.mockReset();
  catalog.mockRejectedValueOnce(new Error("Bad gateway upstream"));
  catalog.mockResolvedValue(fx.catalog());
  render(<AgentMapEditor />);
  expect(await screen.findByText("モデル一覧を読み込めませんでした。")).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByText("モデル一覧を読み込めませんでした。")).not.toBeInTheDocument(), { timeout: 6000 });
  expect(catalog.mock.calls.length).toBeGreaterThanOrEqual(2);
}, 15000);
