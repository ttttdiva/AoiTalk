// @vitest-environment jsdom
/* eslint-disable no-restricted-syntax -- AppSelect test double. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ExecutorInspector } from "./inspector-executor";
import { getExecutorBadges, getExecutorState, type Provider, type Team } from "./agent-map-model";
import * as fx from "./__tests__/agent-map-fixture";

const { request } = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock("../llm-model-section-types", () => ({ pyFetch: request }));
vi.mock("@/components/ui/app-select", () => ({ AppSelect: ({ onValueChange, children, ...props }: React.ComponentProps<"select"> & { onValueChange: (value: string) => void }) => <select {...props} onChange={event => onValueChange(event.target.value)}>{children}</select> }));
const team: Team = { provider_billing: {}, providers: [] };
function setup(provider: Provider, base: Team = team) {
  const onChange = vi.fn(); const onMuseFinished = vi.fn();
  const state = getExecutorState(provider);
  render(<ExecutorInspector provider={provider} label={provider.label} state={state} badges={getExecutorBadges(provider, { routes: {} })} team={base} catalog={null} routes={[]} specialtyMember={false} checking={false} onChange={onChange} onRecheck={vi.fn()} onMuseFinished={onMuseFinished} onSelectRoute={vi.fn()} />);
  return { onChange, onMuseFinished };
}
beforeEach(() => { request.mockReset(); });
it.each([["unknown", "サインイン"], ["sign_in_required", "サインイン"], ["signing_in", "サインインを待っています…（取り消す）"], ["ok", "サインインし直す"]])("Muse の %s に応じた操作を表示する", async (status, label) => {
  request.mockResolvedValue({ status });
  setup({ id: "muse", label: "Muse", available: true });
  expect(await screen.findByRole("button", { name: label })).toBeEnabled();
});
it("Muse サインイン開始と完了後の通知", async () => {
  let status = "unknown";
  request.mockImplementation(async (_path: string, init?: RequestInit) => { if (init?.method === "POST") status = "signing_in"; return { status }; });
  const { onMuseFinished } = setup({ id: "muse", label: "Muse", available: true });
  fireEvent.click(await screen.findByRole("button", { name: "サインイン" }));
  expect(await screen.findByRole("button", { name: /待っています/ })).toBeEnabled();
  status = "ok";
  await waitFor(() => expect(onMuseFinished).toHaveBeenCalled(), { timeout: 5000 });
  expect(request).toHaveBeenCalledWith("/settings/remote-targets/muse/sign-in", { method: "POST" });
});
it("GPT dots 接続確認を実行する", async () => {
  request.mockResolvedValue({ ok: true, message: "接続済み" });
  setup({ id: "gpt_dots", label: "GPT dots", available: true });
  fireEvent.click(screen.getByRole("button", { name: "接続を確かめる" }));
  expect(await screen.findByText("接続済み")).toBeInTheDocument();
  expect(request).toHaveBeenCalledWith("/settings", expect.objectContaining({ method: "PATCH", body: JSON.stringify({ key: "gpt_dots.test", value: true }) }));
});
it("担当の設定を下書きに渡す", () => {
  const { onChange } = setup({ id: "gpt_dots", label: "GPT dots", available: true });
  expect(screen.queryByRole("switch", { name: "GPT dotsを使う" })).toBeNull();
  fireEvent.change(screen.getByLabelText("GPT dotsの応答の待ち時間"), { target: { value: "12" } });
  expect(onChange).toHaveBeenCalledWith({ response_timeouts: { gpt_dots: 12 } });
});
it("本番の Grok Build: 枠切れ・復帰待ちの理由、利用枠、実測中でないリセット欄", () => {
  const providers = fx.providers();
  const grok = providers.find(p => p.id === "grok");
  const base = { ...fx.initialTeam(), providers } as Team;
  setup(grok, base);
  expect(screen.getByText(/約30分ごとに復帰を確かめ、戻りしだい自動で使います/)).toBeInTheDocument();
  expect(screen.getByRole("img", { name: "今週 残 0%（実測）" })).toBeInTheDocument();
  expect(screen.getByText("約 18 時間で残高切れ（目安 100 時間）")).toBeInTheDocument();
  expect(screen.getByText("復帰を確認中（21:35 に確認）")).toBeInTheDocument();
  expect(screen.getByLabelText("Grok Buildのリセット時刻")).toBeEnabled();
  expect(screen.getByText("（最後: 利用上限（11/18 04:02））", { exact: false })).toBeInTheDocument();
});
it("実測中の担当はリセットを変えられず、API には課金の選択がある", () => {
  const providers = fx.providers();
  const base = { ...fx.initialTeam(), providers } as Team;
  setup(providers.find(p => p.id === "claude_code"), base);
  expect(screen.getByText("実測値を使用中")).toBeInTheDocument();
  expect(screen.getByLabelText("Claude Codeのリセット時刻")).toBeDisabled();
  expect(screen.queryByLabelText("Claude Codeの課金")).not.toBeInTheDocument();
});
it("課金設定で止まる API に直し方を出す", () => {
  const providers = fx.providers();
  const base = { ...fx.initialTeam(), providers } as Team;
  const { onChange } = setup(providers.find(p => p.id === "gemini"), base);
  expect(screen.getByText("課金設定で止まる")).toBeInTheDocument();
  expect(screen.getByText(/「従量課金も可」にします/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Gemini APIの課金"), { target: { value: "paid" } });
  expect(onChange).toHaveBeenLastCalledWith({ provider_billing: { gemini: "paid" } });
});

it.each([["muse", "Muse"], ["gpt_dots", "GPT dots"]])("%s の占有画面への導線を示す", (id, label) => {
  request.mockResolvedValue({ status: "unknown" });
  setup({ id, label, available: true });
  expect(screen.getByRole("link", { name: "いまの占有を見る →" })).toHaveAttribute("href", `/operations?tab=resources&resource_kind=${id === "muse" ? "muse_vm" : "gpt_dots_vm"}`);
});

it("担当の台帳の行（費用の段・同時数）を短く出し、「台帳で見る」でその行を開く", () => {
  const openLedger = vi.fn();
  const provider = { id: "codex", label: "Codex CLI", available: true };
  const rows = [
    { id: "codex_astra_63", label: "GPT-6.3 Astra（high）", values: { cost_tier: "subscription" as const, concurrency: 2, enabled: true } },
    { id: "codex_terra", label: "GPT-6.1 Terra（medium）", values: { cost_tier: "subscription" as const, concurrency: 3, enabled: false } },
  ];
  render(<ExecutorInspector provider={provider} label="Codex CLI" state={getExecutorState(provider)} badges={[]} team={team} catalog={null} routes={[]} specialtyMember={false} ledgerRows={rows} onOpenLedger={openLedger} checking={false} onChange={vi.fn()} onRecheck={vi.fn()} onMuseFinished={vi.fn()} onSelectRoute={vi.fn()} />);
  expect(screen.getByText("台帳 2")).toBeInTheDocument();
  expect(screen.getByText("定額（週次枠） · 同時 2")).toBeInTheDocument();
  expect(screen.getByText(/GPT-6.1 Terra（medium） · 無効/)).toBeInTheDocument();
  fireEvent.click(screen.getAllByRole("button", { name: "台帳で見る" })[1]);
  expect(openLedger).toHaveBeenCalledWith("codex_terra");
});
it("「失敗の罰を解除」が担当を指定して手動リセット API を呼ぶ", async () => {
  request.mockResolvedValue({ success: true });
  setup({ id: "codex", label: "Codex CLI", available: true });
  fireEvent.click(screen.getByRole("button", { name: "失敗の罰を解除" }));
  expect(await screen.findByText("Codex CLI の罰を解除しました。")).toBeInTheDocument();
  expect(request).toHaveBeenCalledWith("/settings/route-health/reset", { method: "POST", body: JSON.stringify({ targets: ["codex"] }) });
});
it("取り置きは止めていないことを言う", () => {
  setup({ id: "grok", label: "Grok Build", available: true, quota: { used_ratio: 0.4, reserved: true, source: "estimated" } });
  expect(screen.getByText("成人向けに取り置き")).toBeInTheDocument();
  expect(screen.getByText(/一般の仕事では後ろに回しています。止めてはいません。/)).toBeInTheDocument();
});

it("Muse のサインイン待ちで既存ログイン画面を再表示する", async () => {
  request.mockResolvedValue({ status: "signing_in" });
  setup({ id: "muse", label: "Muse", available: true });
  fireEvent.click(await screen.findByRole("button", { name: "ログイン画面を表示" }));
  await waitFor(() => expect(request).toHaveBeenCalledWith("/settings/remote-targets/muse/sign-in", { method: "POST" }));
  expect(request).not.toHaveBeenCalledWith("/settings/remote-targets/muse/sign-in", { method: "DELETE" });
});
