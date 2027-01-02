// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SWRConfig } from "swr";
import { fireEvent, renderComponent, screen, waitFor } from "@/__tests__/test-utils";
import { MemorySection } from "./memory-section";
const api = vi.hoisted(() => ({ getMaintenance: vi.fn(), updateMaintenance: vi.fn(), runMaintenance: vi.fn(), restoreMaintenance: vi.fn() }));
vi.mock("@/lib/ecc-api", () => ({ memoryApi: api }));
vi.mock("@/contexts/project-context", () => ({ useProject: () => ({ selectedProject: null }) }));
vi.mock("@/components/memory/scoped-memory-manager", () => ({ ScopedMemoryManager: () => null }));
const settings = { enabled: true, interval_hours: 24, stale_days: 90, low_importance_max: 4, grace_days: 14, closed_task_days: 30, agent_memory_keep: 200, agent_memory_max_days: 180 };
const summary = { users: 1, forgotten: { expired: 1, superseded: 2, duplicate: 3, scope_closed: 4, stale: 5 }, carried_over: 0, purged: 6, agent_memories_deleted: 7, errors: 0, dry_run: false };
function renderSection(isAdmin = true) {
  renderComponent(<SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}><MemorySection isAdmin={isAdmin} /></SWRConfig>);
  fireEvent.click(screen.getByRole("button", { name: /メモリ/ }));
}
describe("記憶の自動整理", () => {
  beforeEach(() => {
    vi.clearAllMocks(); api.getMaintenance.mockResolvedValue({ settings, last_run: null, pending: [] });
    api.updateMaintenance.mockResolvedValue({ settings }); api.runMaintenance.mockResolvedValue(summary); api.restoreMaintenance.mockResolvedValue({});
  });
  it("未実行と空の一覧を表示し設定を保存する", async () => {
    renderSection();
    expect(await screen.findByText(/まだ実行されていません/)).toBeInTheDocument();
    expect(screen.getByText("削除予定の記憶はありません")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("switch", { name: "不要な記憶を定期的に整理する" }));
    fireEvent.change(screen.getByLabelText("使われない記憶を整理するまでの日数"), { target: { value: "120" } });
    fireEvent.change(screen.getByLabelText("完全に削除するまでの猶予（日）"), { target: { value: "20" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(api.updateMaintenance).toHaveBeenCalledWith({ ...settings, enabled: false, stale_days: 120, grace_days: 20 }));
    expect(await screen.findByText("設定を保存しました")).toBeInTheDocument();
  });
  it("集計と削除予定を表示し、実行・復元後に再取得する", async () => {
    api.getMaintenance.mockResolvedValue({ settings, last_run: { started_at: "2026-11-01T00:00:00Z", finished_at: "2026-11-01T00:01:00Z", trigger: "manual", dry_run: false, summary }, pending: [{ id: "m1", excerpt: "記憶の内容", reason: "maintenance_stale", restorable: true, forgotten_at: "2026-11-01T00:00:00Z", purge_at: "2026-11-15T00:00:00Z" }, { id: "m2", excerpt: "期限切れ", reason: "maintenance_expired", restorable: false, forgotten_at: "2026-11-01T00:00:00Z", purge_at: "2026-11-15T00:00:00Z" }] });
    renderSection();
    expect(await screen.findByText(/削除予定 15 件.*完全に削除 6 件、エージェントの学び 7 件/)).toBeInTheDocument();
    expect(screen.getByText(/記憶の内容.*長く使われていない/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "今すぐ整理する" }));
    await waitFor(() => expect(api.runMaintenance).toHaveBeenCalledWith(false));
    expect(await screen.findByText("整理が完了しました")).toBeInTheDocument();
    expect(screen.getByText("戻せません")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "戻す" })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "戻す" }));
    await waitFor(() => expect(api.restoreMaintenance).toHaveBeenCalledWith("m1"));
    expect(await screen.findByText("記憶を戻しました")).toBeInTheDocument();
    expect(api.getMaintenance.mock.calls.length).toBeGreaterThanOrEqual(3);
  });
  it("UTC の実行時刻をローカル時刻で表示する", async () => {
    api.getMaintenance.mockResolvedValue({ settings, last_run: { started_at: "2026-11-17T11:07:53Z", finished_at: null, trigger: "manual", dry_run: false, summary }, pending: [] });
    renderSection();
    expect(await screen.findByText(/2026\/11\/17 20:07:53/)).toBeInTheDocument();
  });
  it("一般利用者は設定変更と手動実行ができない", async () => {
    renderSection(false); expect(await screen.findByText(/まだ実行されていません/)).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "不要な記憶を定期的に整理する" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "今すぐ整理する" })).not.toBeInTheDocument();
  });
});


