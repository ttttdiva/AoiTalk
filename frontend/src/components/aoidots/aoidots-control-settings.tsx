"use client";

import { useMemo, useState } from "react";
import { Search } from "lucide-react";
import { ChatModelPicker } from "@/components/chat/chat-model-picker";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { ProviderIcon, providerBrand } from "@/components/icons/provider-icons";
import { useControlPlane, type ControlRole } from "@/lib/aoidots-control-plane";
import { SegmentedControl, SettingRow, SettingSwitch, SettingsSectionHeader } from "./aoidots-settings-parts";

const stateLabels = { idle: "待機中", starting: "起動中", ready: "準備完了", busy: "推論中", unavailable: "利用不可" };
const roleLabels: Record<ControlRole, string> = { desk: "窓口", supervisor: "統括", team_lead: "チームリーダー", progress: "進捗・成果統合" };
const harnessLabel = (id: string) => id === "codex" ? "Codex" : id === "pool" ? "Gemini API（無料枠）" : id === "gemini" ? "Gemini API（従量課金）" : id;

function ModeSwitch({ label, checked, disabled, onClick }: {
  label: string;
  checked: boolean;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={onClick}
      className="group inline-flex min-h-8 items-center gap-2 rounded px-1 font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:opacity-50"
    >
      {label}
      <span aria-hidden="true" className="flex h-5 w-9 items-center rounded-full bg-muted-foreground p-0.5 group-aria-checked:bg-primary">
        <span className="size-4 rounded-full bg-white group-aria-checked:translate-x-4" />
      </span>
    </button>
  );
}

function RuntimeStatus({ runtime, pending }: { runtime: { state: keyof typeof stateLabels; active: number; queued: number }; pending?: boolean }) {
  const tone = runtime.state === "unavailable" ? "text-destructive" : runtime.state === "busy" || runtime.state === "starting" ? "text-warning" : "text-success";
  return <span role="status" data-testid="aoidots-runtime-status" className="inline-flex items-center gap-1.5">
    <span className={"size-1.5 rounded-full bg-current " + tone} aria-hidden="true" />{stateLabels[runtime.state]} · 実行 {runtime.active} / 待機 {runtime.queued}{pending ? " · 保存中…" : ""}
  </span>;
}

/**
 * 動作モード（ローカル主導／クラウド）と NSFW 経路。
 * compact は常駐パネルの上段に置く 1 行版、settings は設定の「基本設定」の行フォーム。
 */
export function AoiDotsModeControl({ enabled = true, variant = "compact" }: { enabled?: boolean; variant?: "compact" | "settings" }) {
  const { data, error, pending, saveError, update, reload } = useControlPlane(enabled);
  const adultRoutingEnabled = data?.adult_routing_enabled;
  if (variant === "settings") {
    return <section className="text-sm" aria-labelledby="aoidots-basic-heading" data-testid="aoidots-mode-settings">
      <SettingsSectionHeader id="aoidots-basic-heading" title="基本設定"
        help="AoiDots の動作モードと成人向け経路の利用を切り替えます。ローカル主導では、制御モデルで選んだローカルモデルが管理処理を担当します。変更は即時に保存されます。"
        status={data ? <><RuntimeStatus runtime={data.runtime} pending={pending} /><span aria-hidden="true">·</span><span>即時保存</span></> : null} />
      {(error || saveError) && <div role="alert" className="pb-2 text-destructive">{saveError || (error instanceof Error ? error.message : "取得に失敗しました")} <button type="button" className="underline" onClick={() => void reload()}>再取得</button></div>}
      {!data ? <p className="text-muted-foreground">{error ? "モードを取得できません" : "モードを確認中…"}</p> : <div className="max-w-3xl">
        {!data.can_update && <p className="pb-2 text-xs text-muted-foreground">変更には管理者権限が必要です（読み取り専用）。</p>}
        <div className="divide-y divide-border-subtle border-y border-border-subtle">
          <SettingRow label="動作モード" help="クラウド：管理処理をクラウドの経路で行います。ローカル：制御モデルのローカルモデルが管理処理を担当し、利用できない時の扱いは制御モデルの設定に従います。">
            <SegmentedControl label="動作モード" value={data.mode === "local" ? "local" : "cloud"} disabled={!data.can_update} pending={pending}
              options={[{ value: "cloud", label: "クラウド" }, { value: "local", label: "ローカル" }] as const}
              onChange={mode => void update({ mode })} />
          </SettingRow>
          {typeof adultRoutingEnabled === "boolean" && <SettingRow label="NSFW 経路" help="成人向けの依頼を、成人向けに許可された経路へ振り分けます。">
            <SettingSwitch label="NSFW 経路" checked={adultRoutingEnabled} disabled={!data.can_update} pending={pending} text={adultRoutingEnabled ? "オン" : "オフ"}
              onClick={() => void update({ adult_routing_enabled: !adultRoutingEnabled })} />
          </SettingRow>}
        </div>
      </div>}
    </section>;
  }
  return <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2 text-xs" data-testid="aoidots-mode-control">
    {data ? <>
      <div className="flex flex-wrap items-center gap-3">
        <ModeSwitch label="ローカル" checked={data.mode === "local"} disabled={pending || !data.can_update}
          onClick={() => void update({ mode: data.mode === "cloud" ? "local" : "cloud" })} />
        {typeof adultRoutingEnabled === "boolean" && (
          <ModeSwitch label="NSFW" checked={adultRoutingEnabled} disabled={pending || !data.can_update}
            onClick={() => void update({ adult_routing_enabled: !adultRoutingEnabled })} />
        )}
      </div>
      {pending && <span role="status">保存中…</span>}{!data.can_update && <span>変更には管理者権限が必要です</span>}
    </> : <span>{error ? "モードを取得できません" : "モードを確認中…"}</span>}
    {(error || saveError) && <><span role="alert" className="text-destructive">{saveError || (error instanceof Error ? error.message : "取得に失敗しました")}</span><button type="button" className="underline" onClick={() => void reload()}>再取得</button></>}
  </div>;
}

function HarnessRow({ id, paused, disabled, pending, saving, onToggle }: { id: string; paused: boolean; disabled: boolean; pending: boolean; saving: boolean; onToggle: () => void }) {
  const label = harnessLabel(id);
  const brand = providerBrand(id);
  return <div data-testid="aoidots-harness-row" data-paused={String(paused)} className="flex min-h-11 min-w-0 items-center gap-2.5 px-1 py-1.5">
    <span className="flex size-6 shrink-0 items-center justify-center rounded-md bg-muted text-foreground/80" aria-hidden="true">
      {brand === "generic" ? <span className="text-[11px] font-semibold uppercase">{label.slice(0, 1)}</span> : <ProviderIcon id={id} />}
    </span>
    <span className={"min-w-0 flex-1 truncate text-[13px] " + (paused ? "text-muted-foreground" : "font-medium")} title={label}>{label}</span>
    {saving ? <span role="status" className="text-[11px] text-muted-foreground">保存中…</span> : paused ? <span className="rounded-[4px] bg-warning/12 px-1.5 py-0.5 text-[10px] font-medium text-warning">停止中</span> : null}
    <SettingSwitch label={paused ? `${label}を再開` : `${label}を一時停止`} checked={!paused} disabled={disabled} pending={pending} onClick={onToggle} />
  </div>;
}

/**
 * 停止中を上にまとめた 2 列の行リスト。並び順は表示を開いた時点の停止状態で決め、
 * 切り替えた行がその場から動かない（フォーカスと視線を失わない）ようにする。
 */
function HarnessList({ ids, paused, query, savingId, disabled, pending, onToggle }: { ids: string[]; paused: string[]; query: string; savingId: string | null; disabled: boolean; pending: boolean; onToggle: (id: string) => void }) {
  const [initiallyPaused] = useState(() => new Set(paused));
  const order = useMemo(() => [...ids].sort((a, b) => Number(initiallyPaused.has(b)) - Number(initiallyPaused.has(a))), [ids, initiallyPaused]);
  const normalized = query.trim().toLocaleLowerCase();
  const visible = order.filter(id => !normalized || harnessLabel(id).toLocaleLowerCase().includes(normalized));
  if (!visible.length) return <p className="py-3 text-xs text-muted-foreground">{normalized ? "一致するハーネスはありません。" : "一時停止できる実行手段はありません。"}</p>;
  return <div className="grid grid-cols-1 gap-x-6 border-t border-border-subtle sm:grid-cols-2 [&>*]:border-b [&>*]:border-border-subtle/70" data-testid="aoidots-harness-list">
    {visible.map(id => <HarnessRow key={id} id={id} paused={paused.includes(id)} saving={savingId === id} disabled={disabled} pending={pending} onToggle={() => onToggle(id)} />)}
  </div>;
}

export function AoiDotsControlSettings({ section, enabled = true }: { section?: "control" | "harness"; enabled?: boolean } = {}) {
  const { data, error, pending, saveError, update, reload } = useControlPlane(enabled);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [savingId, setSavingId] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const provider = "local";
  const selected = data?.models.find(model => model.id === data.model_id);
  const pausedHarnesses = data?.paused_harnesses;
  const pausableHarnesses = data?.pausable_harnesses;
  const harnessReady = Array.isArray(pausableHarnesses) && Array.isArray(pausedHarnesses);
  const pausedCount = harnessReady ? pausableHarnesses.filter(id => pausedHarnesses.includes(id)).length : 0;
  const toggleHarness = async (id: string) => {
    if (!harnessReady) return;
    setSavingId(id);
    try { await update({ paused_harnesses: pausedHarnesses.includes(id) ? pausedHarnesses.filter(item => item !== id) : [...pausedHarnesses, id] }); }
    finally { setSavingId(null); }
  };
  const errorBlock = (error || saveError) && <div role="alert" className="pb-2 text-destructive">{saveError || (error instanceof Error ? error.message : "取得に失敗しました")} <button type="button" className="underline" onClick={() => void reload()}>再取得</button></div>;
  const readOnly = data && !data.can_update ? <p className="pb-2 text-xs text-muted-foreground">変更には管理者権限が必要です（読み取り専用）。</p> : null;
  const loading = <p className="text-muted-foreground">{error ? "設定を取得できません" : "読み込み中…"}</p>;
  const control = <section className="text-sm" aria-labelledby="aoidots-control-heading" hidden={section === "harness"}>
    <SettingsSectionHeader id="aoidots-control-heading" title={section ? "制御モデル" : "AoiDots の制御モデル"}
      help="ローカル主導時に管理処理で共有するモデルと役割を設定します。変更は即時に保存されます。"
      status={data ? <>{!section && <><RuntimeStatus runtime={data.runtime} /><span aria-hidden="true">·</span></>}<span>同時推論数 {data.concurrency}</span><span aria-hidden="true">·</span><span>即時保存</span>{pending && !savingId ? <><span aria-hidden="true">·</span><span role="status">保存中…</span></> : null}</> : null} />
    {errorBlock}
    {!data ? loading : <div className="max-w-3xl">
      {readOnly}
      <div className="divide-y divide-border-subtle border-y border-border-subtle">
        <SettingRow label="モデル">
          <ChatModelPicker scopeKey="aoidots-control" providers={[{ id: provider, label: "ローカル" }]} modelsFor={() => data.models} selection={data.configured_model_id ? { provider, model: data.configured_model_id } : null}
            onSelect={async (_, model) => { const saved = await update({ model_id: model }); if (saved) setPickerOpen(false); return saved; }}
            effort={{ options: [], value: "", unsupported: true, disabled: true, pending: false, onChange: () => {} }} status="ready" stale={false} scopeNote="AoiDots の管理処理で共有します。" auto={{ active: data.configured_model_id === null, label: "自動選択", onPick: () => { void update({ model_id: null }); setPickerOpen(false); } }}
            chip={{ name: data.configured_model_id === null ? `自動選択${selected ? `（${selected.label}）` : ""}` : selected?.label ?? data.configured_model_id, effort: null, paid: false, providerId: provider, providerLabel: "ローカル", title: "制御モデルを選択" }} disabled={pending || !data.can_update} open={pickerOpen} onOpenChange={setPickerOpen} />
        </SettingRow>
        <SettingRow label="ローカルで担当する役割" labelId="aoidots-control-roles">
          <fieldset disabled={pending || !data.can_update} aria-labelledby="aoidots-control-roles" className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
            {(Object.keys(roleLabels) as ControlRole[]).map(role => <label key={role} className="flex items-center gap-1.5 text-[13px]"><Checkbox checked={data.roles.includes(role)} onCheckedChange={checked => void update({ roles: checked ? [...data.roles, role] : data.roles.filter(item => item !== role) })} />{roleLabels[role]}</label>)}
          </fieldset>
        </SettingRow>
        <SettingRow label="同時推論数"><strong className="text-base tabular-nums" aria-label={`同時推論数 ${data.concurrency}`}>{data.concurrency}</strong></SettingRow>
        <SettingRow label="モデルを常駐"><SettingSwitch label="モデルを常駐" checked={data.keep_warm} disabled={!data.can_update} pending={pending} text={data.keep_warm ? "オン" : "オフ"} onClick={() => void update({ keep_warm: !data.keep_warm })} /></SettingRow>
        <SettingRow label="利用不可時にクラウドへ切り替え"><SettingSwitch label="利用不可時にクラウドへ切り替え" checked={data.cloud_fallback} disabled={!data.can_update} pending={pending} text={data.cloud_fallback ? "オン" : "オフ"} onClick={() => void update({ cloud_fallback: !data.cloud_fallback })} /></SettingRow>
      </div>
    </div>}
  </section>;
  const harness = <section className="text-sm" aria-labelledby="aoidots-harness-heading" hidden={section === "control"}>
    <SettingsSectionHeader id="aoidots-harness-heading" title={section ? "ハーネス管理" : "実行手段の一時停止"}
      help="スイッチで一時停止・再開します。一時停止すると窓口・統括・設計・作業・レビュー・予備経路の新しい実行を止めます。担当やモデルの設定は維持し、既に実行中の応答は強制終了しません。再開後も既存の利用可否や残量制約は有効です。"
      status={data && harnessReady ? <>
        <span className="text-foreground">有効 {pausableHarnesses.length - pausedCount}</span><span aria-hidden="true">·</span>
        <span className={pausedCount ? "text-warning" : ""}>停止中 {pausedCount}</span>
      </> : null}
      actions={data && harnessReady && pausableHarnesses.length > 8 ? <label className="relative block w-48"><Search className="pointer-events-none absolute left-2.5 top-2 size-3.5 text-muted-foreground" aria-hidden="true" /><Input aria-label="ハーネスを検索" placeholder="ハーネスを検索" value={query} onChange={event => setQuery(event.target.value)} className="h-7 pl-8 text-xs" /></label> : null} />
    {section === "harness" ? errorBlock : null}
    {!data ? loading : !harnessReady ? <p className="text-muted-foreground">一時停止できる実行手段はありません。</p> : <div className="max-w-4xl">
      {readOnly}
      <HarnessList ids={pausableHarnesses} paused={pausedHarnesses} query={query} savingId={savingId} disabled={!data.can_update} pending={pending} onToggle={id => void toggleHarness(id)} />
    </div>}
  </section>;
  return <div className={section ? "" : "m-3 space-y-6 rounded-lg border bg-card p-3"} data-testid="aoidots-control-settings">{control}{harness}</div>;
}
