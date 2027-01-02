// @vitest-environment jsdom
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AgentRole } from "./agent-role";
import { agentApi, type AgentRecord, type AgentCatalog, type AgentRevision } from "@/lib/agents-api";
vi.mock("./agent-model-overrides", () => ({ AgentModelOverrides: () => null, AgentToolPicker: () => null, AgentDelegatePicker: () => null, overridesSummary: () => "", sameJson: (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b) }));
const agent: AgentRecord = { id: "a", display_name: "A", slug: "a", state: "active", permission_controls_enabled: false };
const catalog: AgentCatalog = { can_manage: true, capabilities: [] };
const revision: AgentRevision = { id: "r", agent_id: "a", version: 1, display_name: "A", mission: "", responsibility_summary: "", operational_instructions: "", capability_ceiling: ["web_read"], budget_policy: {}, concurrency_policy: {}, model_overrides: {}, tool_ids: ["web_read"], delegate_policy: { agents: [] } };
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
let fetchMock: ReturnType<typeof vi.fn>;
const mount = (a = agent, c = catalog, saved = vi.fn()) => render(<AgentRole agent={a} catalog={c} revisions={[revision]} onSaved={saved} />);
beforeEach(() => { fetchMock = vi.fn(); vi.stubGlobal("fetch", fetchMock); vi.spyOn(agentApi, "editableRevision").mockResolvedValue({ revision_id: "r", version: 1, content_hash: "hash", mission: "", responsibility_summary: "", operational_instructions: "" }); });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });
describe("Agent 個別制限", () => {
  it.each([[false, "OFF（適用しません）"], [true, "ON（適用中）"], [undefined, "不明（制限を有効として扱います）"], ["false", "不明（制限を有効として扱います）"]])("表示 %s", (value, expected) => {
    mount({ ...agent, permission_controls_enabled: value as boolean });
    expect(screen.getByText(`状態: ${expected}`)).toBeTruthy();
  });
  it.each([[true, false], [false, true]])("%s → %s は GET で確認して反映", async (initial, target) => {
    const saved = vi.fn(); let finish: (r: Response) => void = () => {};
    fetchMock.mockResolvedValueOnce(response({ agent: { ...agent, permission_controls_enabled: target } })).mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve; }));
    mount({ ...agent, permission_controls_enabled: initial }, catalog, saved);
    fireEvent.click(screen.getByRole("button", { name: target ? "制限をONにする" : "制限をOFFにする" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(fetchMock.mock.calls[0][0]).toContain("/api/python-proxy/agents/a/permission-controls");
    expect(JSON.parse(String(fetchMock.mock.calls[0][1].body))).toEqual({ permission_controls_enabled: target });
    expect(screen.getByText(initial ? "状態: ON（適用中）" : "状態: OFF（適用しません）")).toBeTruthy();
    finish(response({ agent: { ...agent, permission_controls_enabled: target } }));
    await waitFor(() => expect(screen.getByText(target ? "状態: ON（適用中）" : "状態: OFF（適用しません）")).toBeTruthy());
    expect(saved).toHaveBeenCalledTimes(1);
  });
  it.each([401, 403, 409, 422, 503])("%s の失敗は状態を維持し機密を表示しない", async status => {
    fetchMock.mockResolvedValueOnce(response({ detail: "secret-echo" }, status)); mount({ ...agent, permission_controls_enabled: true });
    fireEvent.click(screen.getByRole("button", { name: "制限をOFFにする" }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText("状態: ON（適用中）")).toBeTruthy(); expect(screen.queryByText(/secret-echo/)).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  it("GET 確認失敗時は PATCH 成功でも旧状態を維持", async () => {
    fetchMock.mockResolvedValueOnce(response({ agent: { ...agent, permission_controls_enabled: true } })).mockResolvedValueOnce(response({ detail: "private" }, 409));
    mount(); fireEvent.click(screen.getByRole("button", { name: "制限をONにする" }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText("状態: OFF（適用しません）")).toBeTruthy();
  });
  it("OFF 中の revision 保存は既存制限を保持し stable flag を送らない", async () => {
    fetchMock.mockResolvedValue(response({ revision })); mount();
    fireEvent.click(screen.getByRole("button", { name: "新しい職務 revision v2 を保存" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const body = JSON.parse(String(fetchMock.mock.calls[0][1].body));
    expect(body.capability_ceiling).toEqual(["web_read"]); expect(body.tool_ids).toEqual(["web_read"]);
    expect(body.delegate_policy).toEqual({ agents: [] });
    expect(body).not.toHaveProperty("permission_controls_enabled");
    expect(fetchMock.mock.calls[0][0]).toContain("/agents/a/revisions");
  });
  it("接続失敗は状態を維持", async () => { fetchMock.mockRejectedValueOnce(new Error("secret")); mount(); fireEvent.click(screen.getByRole("button", { name: "制限をONにする" })); expect(await screen.findByRole("alert")).toBeTruthy(); expect(screen.getByText("状態: OFF（適用しません）")).toBeTruthy(); });
  it.each([[{ ...catalog, can_manage: false }, agent], [catalog, { ...agent, state: "retired" as const }]])("権限なし・退職は変更不可", (c, a) => { mount(a, c); expect(screen.getByRole("button", { name: "制限をONにする" }).hasAttribute("disabled")).toBe(true); expect(fetchMock).not.toHaveBeenCalled(); });
  it.each([[false, true], [true, false]])("保存 %s → %s 後の prop 更新と外部変更を優先", async (initial, target) => {
    fetchMock.mockResolvedValueOnce(response({ agent: { ...agent, permission_controls_enabled: target } })).mockResolvedValueOnce(response({ agent: { ...agent, permission_controls_enabled: target } }));
    const view = mount({ ...agent, permission_controls_enabled: initial });
    fireEvent.click(screen.getByRole("button", { name: target ? "制限をONにする" : "制限をOFFにする" }));
    await waitFor(() => expect(screen.getByText(target ? "状態: ON（適用中）" : "状態: OFF（適用しません）")).toBeTruthy());
    view.rerender(<AgentRole agent={{ ...agent, permission_controls_enabled: target }} catalog={catalog} revisions={[revision]} onSaved={vi.fn()} />);
    view.rerender(<AgentRole agent={{ ...agent, permission_controls_enabled: initial }} catalog={catalog} revisions={[revision]} onSaved={vi.fn()} />);
    expect(screen.getByText(initial ? "状態: ON（適用中）" : "状態: OFF（適用しません）")).toBeTruthy();
  });
  it.each([[false, true], [true, false]])("保留中の prop 更新後は古い応答を再適用しない %s → %s", async (initial, target) => {
    let finish: (r: Response) => void = () => {};
    fetchMock.mockResolvedValueOnce(response({ agent: { ...agent, permission_controls_enabled: target } })).mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve; }));
    const view = mount({ ...agent, permission_controls_enabled: initial });
    fireEvent.click(screen.getByRole("button", { name: target ? "制限をONにする" : "制限をOFFにする" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    view.rerender(<AgentRole agent={{ ...agent, permission_controls_enabled: target }} catalog={catalog} revisions={[revision]} onSaved={vi.fn()} />);
    view.rerender(<AgentRole agent={{ ...agent, permission_controls_enabled: initial }} catalog={catalog} revisions={[revision]} onSaved={vi.fn()} />);
    finish(response({ agent: { ...agent, permission_controls_enabled: target } }));
    await waitFor(() => expect(screen.queryByText("保存して確認中…")).toBeNull());
    expect(screen.getByText(initial ? "状態: ON（適用中）" : "状態: OFF（適用しません）")).toBeTruthy();
  });
  it("重複クリックと別 Agent への遅延応答", async () => {
    let finish: (r: Response) => void = () => {}; fetchMock.mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve; }));
    const saved = vi.fn(); const view = mount(agent, catalog, saved); const button = screen.getByRole("button", { name: "制限をONにする" }); fireEvent.click(button); fireEvent.click(button); expect(fetchMock).toHaveBeenCalledTimes(1);
    view.rerender(<AgentRole agent={{ ...agent, id: "b", permission_controls_enabled: true }} catalog={catalog} revisions={[revision]} onSaved={saved} />);
    finish(response({ agent: { ...agent, permission_controls_enabled: true } }));
    fetchMock.mockResolvedValue(response({ agent: { ...agent, permission_controls_enabled: true } }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2)); expect(screen.getByText("状態: ON（適用中）")).toBeTruthy(); expect(saved).not.toHaveBeenCalled();
  });
});
