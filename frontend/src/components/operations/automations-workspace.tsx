"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AppSelect } from "@/components/ui/app-select";
import { Checkbox } from "@/components/ui/checkbox";
import { HelpPopover } from "@/components/ui/help-popover";
import { Textarea } from "@/components/ui/textarea";
import { agentApi, type AgentRecord } from "@/lib/agents-api";
import { taskApi, type Project } from "@/lib/task-api";
import { formatJaDateTime } from "@/lib/model-role-billing";
import { withBasePath } from "@/lib/base-path";
import type { components } from "@/lib/api-types.gen";

type Automation = components["schemas"]["AutomationView"];
type Run = components["schemas"]["AutomationRunView"];
type Trigger = Automation["trigger"];
type Schedule = components["schemas"]["ScheduleTrigger"];
type Event = components["schemas"]["EventTrigger"];
type Form = {
  name: string;
  goal: string;
  execution_mode: "direct" | "job";
  steps: string;
  enabled: boolean;
  agent_id: string;
  team_id: string;
  project_id: string;
  kind: "schedule" | "event" | "task";
  mode: Schedule["mode"];
  timezone: string;
  at: string;
  time: string;
  interval_minutes: string;
  weekdays: string;
  month_day: string;
  cron: string;
  window_start: string;
  window_end: string;
  event_type: Event["event_type"];
  filters: string;
  semantic_condition: string;
  task_id: string;
  missed_policy: NonNullable<Automation["missed_policy"]>;
  overlap_policy: NonNullable<Automation["overlap_policy"]>;
  notify: NonNullable<Automation["notify"]>;
};
const emptyForm = (): Form => ({
  name: "",
  goal: "",
  execution_mode: "direct",
  steps: "[]",
  enabled: true,
  agent_id: "",
  team_id: "",
  project_id: "",
  kind: "schedule",
  mode: "daily",
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Tokyo",
  at: "",
  time: "09:00",
  interval_minutes: "60",
  weekdays: "0",
  month_day: "1",
  cron: "",
  window_start: "",
  window_end: "",
  event_type: "chat.message",
  filters: "",
  semantic_condition: "",
  task_id: "",
  missed_policy: "skip",
  overlap_policy: "skip",
  notify: "failure",
});
const base = withBasePath("/api/python-proxy/automations");
async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.text();
    throw new Error(body || `通信エラー (${response.status})`);
  }
  const body = await response.text();
  return body ? (JSON.parse(body) as T) : (undefined as T);
}
function formFrom(a: Automation): Form {
  const t = a.trigger;
  const schedule = t.kind === "schedule" ? t : null;
  const event = t.kind === "event" ? t : null;
  const task = t.kind === "task" ? t : null;
  return {
    ...emptyForm(),
    name: a.name,
    goal: a.goal,
    execution_mode: a.execution_mode || "job",
    steps: JSON.stringify(a.steps || [], null, 2),
    enabled: a.enabled ?? true,
    agent_id: a.agent_id || "",
    team_id: a.team_id || "",
    project_id: a.project_id || "",
    missed_policy: a.missed_policy || "run_latest",
    overlap_policy: a.overlap_policy || "skip",
    notify: a.notify || "failure",
    kind: t.kind,
    mode: schedule?.mode || "daily",
    timezone: schedule?.timezone || "Asia/Tokyo",
    at: schedule?.at || "",
    time: schedule?.time || "09:00",
    interval_minutes: String(schedule?.interval_minutes || 60),
    weekdays: (schedule?.weekdays || [0]).join(","),
    month_day: String(schedule?.month_day || 1),
    cron: schedule?.cron || "",
    window_start: schedule?.window_start || "",
    window_end: schedule?.window_end || "",
    event_type: event?.event_type || "chat.message",
    filters: event?.filters ? JSON.stringify(event.filters, null, 2) : "",
    semantic_condition: event?.semantic_condition || "",
    task_id: task?.task_id || "",
  };
}
function payload(f: Form): components["schemas"]["AutomationInput"] {
  let trigger: Trigger;
  if (f.kind === "schedule") {
    trigger = {
      kind: "schedule",
      mode: f.mode,
      timezone: f.timezone,
      ...(f.mode === "once" ? { at: f.at } : {}),
      ...(["daily", "weekly", "monthly"].includes(f.mode)
        ? { time: f.time }
        : {}),
      ...(f.mode === "interval"
        ? { interval_minutes: Number(f.interval_minutes) }
        : {}),
      ...(f.mode === "weekly"
        ? { weekdays: f.weekdays.split(",").map((x) => Number(x.trim())) }
        : {}),
      ...(f.mode === "monthly" ? { month_day: Number(f.month_day) } : {}),
      ...(f.mode === "cron" ? { cron: f.cron } : {}),
      ...(f.window_start ? { window_start: f.window_start } : {}),
      ...(f.window_end ? { window_end: f.window_end } : {}),
    };
  } else if (f.kind === "event") {
    const filters: unknown = f.filters.trim() ? JSON.parse(f.filters) : {};
    if (
      !filters ||
      typeof filters !== "object" ||
      Array.isArray(filters) ||
      Object.values(filters).some((value) => typeof value !== "string")
    )
      throw new Error(
        "イベントのフィルターには文字列値の JSON オブジェクトを入力してください。",
      );
    trigger = {
      kind: "event",
      event_type: f.event_type,
      filters: filters as Record<string, string>,
      ...(f.semantic_condition
        ? { semantic_condition: f.semantic_condition }
        : {}),
    };
  } else
    trigger = { kind: "task", ...(f.task_id ? { task_id: f.task_id } : {}) };
  return {
    name: f.name,
    goal: f.goal,
    execution_mode: f.execution_mode,
    steps: f.execution_mode === "direct" ? JSON.parse(f.steps || "[]") : [],
    enabled: f.enabled,
    agent_id: f.agent_id || null,
    team_id: f.team_id || null,
    project_id: f.project_id || null,
    trigger,
    missed_policy: f.missed_policy,
    overlap_policy: f.overlap_policy,
    notify: f.notify,
  };
}
const selectClass =
  "h-9 w-full rounded-md border border-input bg-background px-2 text-sm";
function Field({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <label className="grid gap-1 text-sm">
      <span>{label}</span>
      {children}
    </label>
  );
}
function describeTrigger(t: Trigger): string {
  if (t.kind === "task")
    return `タスクの変更${t.task_id ? ` (${t.task_id})` : ""}`;
  if (t.kind === "event")
    return `${t.event_type || "イベント"}${t.semantic_condition ? ` · ${t.semantic_condition}` : ""}${t.filters && Object.keys(t.filters).length ? ` · ${JSON.stringify(t.filters)}` : ""}`;
  const modes: Record<string, string> = {
    once: `一度 ${t.at || ""}`,
    interval: `${t.interval_minutes || "?"}分ごと`,
    daily: `毎日 ${t.time || ""}`,
    weekly: `毎週 ${(t.weekdays || []).map((day) => ["月", "火", "水", "木", "金", "土", "日"][day]).join("・")} ${t.time || ""}`,
    monthly: `毎月 ${t.month_day === -1 ? "末日" : `${t.month_day}日`} ${t.time || ""}`,
    cron: `Cron ${t.cron || ""}`,
  };
  return `${modes[t.mode || ""] || t.mode || "予定"} · ${t.timezone || ""}${t.window_start && t.window_end ? ` · ${t.window_start}〜${t.window_end}` : ""}`;
}
function date(value?: string | null) {
  return formatJaDateTime(value) || "—";
}
function stateLabel(state?: string | null) {
  if (!state) return "";
  const labels: Record<string, string> = {
    pending: "待機中",
    running: "実行中",
    succeeded: "完了",
    failed: "失敗",
    cancelled: "キャンセル",
    skipped: "スキップ",
  };
  return labels[state] || state;
}

export function AutomationsWorkspace() {
  const pendingRuns = useRef<Record<string, string>>({});
  const pendingCreate = useRef<{ body: string; id: string } | null>(null);
  const [items, setItems] = useState<Automation[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [agents, setAgents] = useState<AgentRecord[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [form, setForm] = useState<Form | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [history, setHistory] = useState<{ id: string; runs: Run[] } | null>(
    null,
  );
  const refresh = useCallback(async () => {
    try {
      const data =
        await request<components["schemas"]["AutomationListResponse"]>(base);
      setItems(data.automations);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    void Promise.resolve().then(refresh);
    void agentApi
      .list()
      .then((result) => setAgents(result.agents))
      .catch(() => {});
    void taskApi
      .listProjects()
      .then((result) => setProjects(result.projects))
      .catch(() => {});
  }, [refresh]);
  const change = <K extends keyof Form>(key: K, value: Form[K]) =>
    setForm((current) => (current ? { ...current, [key]: value } : current));
  async function action(fn: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await fn();
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  async function showHistory(id: string) {
    await action(async () => {
      const data = await request<
        components["schemas"]["AutomationHistoryResponse"]
      >(`${base}/${encodeURIComponent(id)}/history`);
      setHistory({ id, runs: data.runs });
    });
  }
  return (
    <section className="space-y-4" aria-label="自動化">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold">自動化</h2>
        <Button
          onClick={() => {
            pendingCreate.current = null;
            setEditing(null);
            setForm(emptyForm());
          }}
        >
          新規作成
        </Button>
      </div>
      <Link href="/tasks" className="text-sm text-primary underline">
        タスクの自動開始はタスク画面で担当を設定
      </Link>
      {error && (
        <p
          role="alert"
          className="whitespace-pre-wrap rounded border border-destructive/40 p-3 text-sm text-destructive"
        >
          {error}
        </p>
      )}
      {form && (
        <form
          className="grid gap-3 rounded-md border p-4"
          onSubmit={(event) => {
            event.preventDefault();
            void action(async () => {
              const body = JSON.stringify(payload(form));
              if (!editing && pendingCreate.current?.body !== body)
                pendingCreate.current = { body, id: crypto.randomUUID() };
              const url = editing
                ? `${base}/${encodeURIComponent(editing)}`
                : `${base}?request_id=${encodeURIComponent(pendingCreate.current!.id)}`;
              await request(url, { method: editing ? "PUT" : "POST", body });
              pendingCreate.current = null;
              setForm(null);
            });
          }}
        >
          <h3 className="font-semibold">
            {editing ? "自動化を編集" : "自動化を作成"}
          </h3>
          <Field label="名前">
            <Input
              required
              maxLength={255}
              value={form.name}
              onChange={(e) => change("name", e.target.value)}
            />
          </Field>
          <Field label="依頼内容">
            <Textarea
              required
              value={form.goal}
              onChange={(e) => change("goal", e.target.value)}
            />
          </Field>
          <Field label="実行方式">
            <select className={selectClass} value={form.execution_mode}
              onChange={(e) => change("execution_mode", e.target.value as Form["execution_mode"])}>
              <option value="direct">Automation（直接実行）</option>
              <option value="job">AoiDots Job（計画・複雑な作業）</option>
            </select>
          </Field>
          {form.execution_mode === "direct" && (
            <Field label="固定工程（JSON・空配列ならAIへの単発指示）">
              <Textarea className="font-mono text-xs" rows={4} value={form.steps}
                onChange={(e) => change("steps", e.target.value)} />
            </Field>
          )}
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="エージェント ID">
              <Input
                list="automation-agents"
                value={form.agent_id}
                onChange={(e) => change("agent_id", e.target.value)}
              />
              <datalist id="automation-agents">
                {agents.map((agent) => (
                  <option key={agent.id} value={agent.id}>
                    {agent.display_name}
                  </option>
                ))}
              </datalist>
            </Field>
            <Field label="チーム ID">
              <Input
                value={form.team_id}
                onChange={(e) => change("team_id", e.target.value)}
              />
            </Field>
            <Field label="プロジェクト ID">
              <Input
                list="automation-projects"
                value={form.project_id}
                onChange={(e) => change("project_id", e.target.value)}
              />
              <datalist id="automation-projects">
                {projects.map((project) => (
                  <option key={project.id} value={project.id}>
                    {project.name}
                  </option>
                ))}
              </datalist>
            </Field>
          </div>
          <Field label="起動条件">
            <AppSelect
              className={selectClass}
              value={form.kind}
              onChange={(e) => change("kind", e.target.value as Form["kind"])}
            >
              <option value="schedule">時刻・繰り返し</option>
              <option value="event">イベント</option>
            </AppSelect>
          </Field>
          {form.kind === "schedule" && (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="繰り返し">
                <AppSelect
                  className={selectClass}
                  value={form.mode}
                  onChange={(e) =>
                    change("mode", e.target.value as Form["mode"])
                  }
                >
                  {[
                    ["once", "一度だけ"],
                    ["interval", "間隔"],
                    ["daily", "毎日"],
                    ["weekly", "毎週"],
                    ["monthly", "毎月"],
                    ["cron", "Cron"],
                  ].map(([v, l]) => (
                    <option key={v} value={v}>
                      {l}
                    </option>
                  ))}
                </AppSelect>
              </Field>
              <Field label="タイムゾーン">
                <Input
                  required
                  value={form.timezone}
                  onChange={(e) => change("timezone", e.target.value)}
                />
              </Field>
              {form.mode === "once" && (
                <Field label="実行日時（タイムゾーン付き ISO 8601）">
                  <Input
                    required
                    value={form.at}
                    placeholder="2026-12-02T09:00:00+09:00"
                    onChange={(e) => change("at", e.target.value)}
                  />
                </Field>
              )}
              {["daily", "weekly", "monthly"].includes(form.mode) && (
                <Field label="時刻">
                  <Input
                    type="time"
                    required
                    value={form.time}
                    onChange={(e) => change("time", e.target.value)}
                  />
                </Field>
              )}
              {form.mode === "interval" && (
                <Field label="間隔（分）">
                  <Input
                    type="number"
                    min="1"
                    required
                    value={form.interval_minutes}
                    onChange={(e) => change("interval_minutes", e.target.value)}
                  />
                </Field>
              )}
              {form.mode === "weekly" && (
                <Field label="曜日（月=0、日=6、カンマ区切り）">
                  <Input
                    required
                    value={form.weekdays}
                    onChange={(e) => change("weekdays", e.target.value)}
                  />
                </Field>
              )}
              {form.mode === "monthly" && (
                <Field label="日（末日は -1）">
                  <Input
                    type="number"
                    min="-1"
                    max="31"
                    required
                    value={form.month_day}
                    onChange={(e) => change("month_day", e.target.value)}
                  />
                </Field>
              )}
              {form.mode === "cron" && (
                <Field label="Cron 式">
                  <Input
                    required
                    value={form.cron}
                    onChange={(e) => change("cron", e.target.value)}
                  />
                </Field>
              )}
              <Field label="実行時間帯の開始">
                <Input
                  type="time"
                  value={form.window_start}
                  onChange={(e) => change("window_start", e.target.value)}
                />
              </Field>
              <Field label="実行時間帯の終了">
                <Input
                  type="time"
                  value={form.window_end}
                  onChange={(e) => change("window_end", e.target.value)}
                />
              </Field>
            </div>
          )}
          {form.kind === "event" && (
            <>
              <Field label="イベント">
                <AppSelect
                  className={selectClass}
                  value={form.event_type}
                  onChange={(e) =>
                    change("event_type", e.target.value as Form["event_type"])
                  }
                >
                  {[
                    ["chat.message", "チャットメッセージ"],
                    ["job.started", "仕事の開始"],
                    ["job.completed", "仕事の完了"],
                    ["job.failed", "仕事の失敗"],
                    ["task.changed", "タスクの変更"],
                    ["project.changed", "プロジェクトの完了"],
                  ].map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </AppSelect>
              </Field>
              <Field label="フィルター（JSON）">
                <HelpPopover label="フィルター">
                  chat.message: conversation_id, message_id / job: job_id,
                  status / task.changed: task_id, activity_type /
                  project.changed: project_id, change。値は文字列で指定します。
                </HelpPopover>
                <Textarea
                  value={form.filters}
                  onChange={(e) => change("filters", e.target.value)}
                />
              </Field>
              <Field label="内容の条件">
                <Textarea
                  value={form.semantic_condition}
                  onChange={(e) => change("semantic_condition", e.target.value)}
                />
              </Field>
            </>
          )}
          {form.kind === "task" && (
            <Field label="タスク ID">
              <Input
                value={form.task_id}
                onChange={(e) => change("task_id", e.target.value)}
              />
            </Field>
          )}
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="実行時刻を逃した場合">
              <AppSelect
                className={selectClass}
                value={form.missed_policy}
                onChange={(e) =>
                  change(
                    "missed_policy",
                    e.target.value as Form["missed_policy"],
                  )
                }
              >
                <option value="skip">スキップ</option>
                <option value="run_latest">最新を実行</option>
              </AppSelect>
            </Field>
            <Field label="前回の実行と重なる場合">
              <AppSelect
                className={selectClass}
                value={form.overlap_policy}
                onChange={(e) =>
                  change(
                    "overlap_policy",
                    e.target.value as Form["overlap_policy"],
                  )
                }
              >
                <option value="skip">スキップ</option>
                <option value="wait">待機</option>
              </AppSelect>
            </Field>
            <Field label="通知">
              <AppSelect
                className={selectClass}
                value={form.notify}
                onChange={(e) =>
                  change("notify", e.target.value as Form["notify"])
                }
              >
                <option value="none">なし</option>
                <option value="failure">失敗時</option>
                <option value="all">すべて</option>
              </AppSelect>
            </Field>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <Checkbox
              checked={form.enabled}
              onCheckedChange={(checked) => change("enabled", checked)}
            />
            有効
          </label>
          <div className="flex gap-2">
            <Button disabled={busy} type="submit">
              保存
            </Button>
            <Button
              type="button"
              variant="outline"
              onClick={() => {
                pendingCreate.current = null;
                setForm(null);
              }}
            >
              キャンセル
            </Button>
          </div>
        </form>
      )}
      {loading ? (
        <p>読み込み中…</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">自動化はありません。</p>
      ) : (
        <div className="space-y-3">
          {items.map((a) => (
            <article key={a.id} className="space-y-2 rounded-md border p-4">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="font-semibold">{a.name}</h3>
                <span className="text-xs text-muted-foreground">
                  {a.system_key ? "システム" : "ユーザー"} · {a.execution_mode === "direct" ? "直接実行" : "Job"} ·{" "}
                  {a.enabled ? "有効" : "停止中"}
                </span>
              </div>
              <p className="whitespace-pre-wrap text-sm">{a.goal}</p>
              <p className="break-all text-xs text-muted-foreground">
                条件: {describeTrigger(a.trigger)} · 担当:{" "}
                {agents.find((agent) => agent.id === a.agent_id)
                  ?.display_name ||
                  a.agent_id ||
                  a.team_id ||
                  "未指定"}{" "}
                · プロジェクト:{" "}
                {projects.find((project) => project.id === a.project_id)
                  ?.name ||
                  a.project_id ||
                  "未指定"}
              </p>
              <p className="text-xs">
                次回: {date(a.next_run_at)} · 前回:{" "}
                {date(a.last_run?.created_at)} {stateLabel(a.last_run?.state)}{" "}
                {a.last_run?.error || ""}
              </p>
              <div className="flex flex-wrap gap-2">
                {!a.system_key && (
                  <>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy}
                      onClick={() =>
                        void action(() =>
                          request(`${base}/${encodeURIComponent(a.id)}/state`, {
                            method: "PATCH",
                            body: JSON.stringify({ enabled: !a.enabled }),
                          }),
                        )
                      }
                    >
                      {a.enabled ? "停止" : "再開"}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy || !a.enabled}
                      onClick={() =>
                        void action(async () => {
                          const requestId =
                            pendingRuns.current[a.id] || crypto.randomUUID();
                          pendingRuns.current[a.id] = requestId;
                          await request(
                            `${base}/${encodeURIComponent(a.id)}/run`,
                            {
                              method: "POST",
                              body: JSON.stringify({ request_id: requestId }),
                            },
                          );
                          delete pendingRuns.current[a.id];
                        })
                      }
                    >
                      今すぐ実行
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy}
                      onClick={() => void showHistory(a.id)}
                    >
                      履歴
                    </Button>
                    {a.trigger.kind !== "task" &&
                      !(
                        a.trigger.kind === "event" &&
                        a.trigger.event_type === "external.event"
                      ) && (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setEditing(a.id);
                            setForm(formFrom(a));
                          }}
                        >
                          編集
                        </Button>
                      )}
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy}
                      onClick={() => {
                        if (window.confirm(`「${a.name}」を削除しますか？`))
                          void action(() =>
                            request(`${base}/${encodeURIComponent(a.id)}`, {
                              method: "DELETE",
                            }),
                          );
                      }}
                    >
                      削除
                    </Button>
                  </>
                )}
                {a.system_key && a.execution_mode === "direct" && (
                  <>
                    <Button size="sm" variant="outline" disabled={busy}
                      onClick={() => void action(() => request(
                        base + "/" + encodeURIComponent(a.id) + "/state",
                        {method:"PATCH", body: JSON.stringify({enabled: !a.enabled})}
                      ))}>{a.enabled ? "停止" : "再開"}</Button>
                  </>
                )}
                {(a.system_key === "project_steward" ||
                  a.system_key === "memory_maintenance" ||
                  (a.system_key && a.execution_mode === "direct")) && (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={() => void showHistory(a.id)}
                  >
                    履歴
                  </Button>
                )}
                {a.management_url && (
                  <Link
                    href={a.management_url}
                    className="self-center text-sm text-primary underline"
                  >
                    業務設定
                  </Link>
                )}
                {(a.last_run?.job_id || a.last_job_id) && (
                  <Link
                    href={`/operations/jobs/${encodeURIComponent((a.last_run?.job_id || a.last_job_id)!)}`}
                    className="self-center text-sm text-primary underline"
                  >
                    関連する仕事
                  </Link>
                )}
              </div>
              {history?.id === a.id && (
                <div className="space-y-2 border-t pt-2">
                  <h4 className="font-medium">実行履歴</h4>
                  {history.runs.length ? (
                    history.runs.map((run) => (
                      <div key={run.id} className="rounded border p-2 text-xs">
                        <p>
                          {date(run.created_at)} · {run.source} ·{" "}
                          {stateLabel(run.state)} {stateLabel(run.job_status)}
                        </p>
                        <p>
                          予定: {date(run.scheduled_for)} · 完了:{" "}
                          {date(run.finished_at)}
                        </p>
                        {run.error && (
                          <p className="text-destructive">{run.error}</p>
                        )}
                        {run.result && (
                          <details className="text-xs"><summary>実行結果</summary>
                            <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(run.result, null, 2)}</pre>
                          </details>
                        )}
                        {run.job_id && (
                          <Link
                            className="text-primary underline"
                            href={`/operations/jobs/${encodeURIComponent(run.job_id)}`}
                          >
                            仕事を開く
                          </Link>
                        )}
                      </div>
                    ))
                  ) : (
                    <p className="text-xs">履歴はありません。</p>
                  )}
                </div>
              )}
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
