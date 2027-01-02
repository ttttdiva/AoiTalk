"use client";
import { memo, useCallback, useEffect, useState } from "react";
import { pyFetch } from "@/components/settings/llm-model-section-types";
import { TemporaryModelPriorityPanel } from "@/components/settings/agent-map/temporary-model-priority-panel";
import { SettingsSectionHeader } from "./aoidots-settings-parts";
import type { Team, ModelPriorityRule, PriorityCreateItem, LifecycleRecord } from "@/components/settings/agent-map/agent-map-model";
import { LifecycleSettings } from "./aoidots-model-lifecycle";

/** 管理者でない利用者には job_team が返らない。取得失敗とは区別して案内する。 */
export class TeamPermissionError extends Error {
  constructor() { super("管理者権限が必要です"); this.name = "TeamPermissionError"; }
}

async function fetchTeam(): Promise<Team> {
  const settings = await pyFetch<{ settings: { job_team?: Team | null } }>("/settings");
  if (!settings.settings.job_team) throw new TeamPermissionError();
  const team = settings.settings.job_team;
  // 現行の /settings は同じ利用者の有効な優先ルールも返す。旧サーバーのみ別照会する。
  if (Array.isArray(team.model_priorities)) return team;
  const priorities = await pyFetch<{ rules: ModelPriorityRule[] }>("/model-priorities");
  return { ...team, model_priorities: priorities.rules };
}

const SECTION_NAMES: Record<PrioritySection, string> = { lifecycle: "モデル管理", priorities: "期間限定優先設定" };

export type PrioritySection = "lifecycle" | "priorities";
export const AoiDotsPrioritySettings = memo(function AoiDotsPrioritySettings({ section }: { section?: PrioritySection } = {}) {
  // 未閲覧のカテゴリを初回から描画しない。閲覧済みは編集途中の状態を保持する。
  const [visited, setVisited] = useState<PrioritySection[]>(section ? [section] : []);
  if (section && !visited.includes(section)) setVisited([...visited, section]);
  const mounted = (id: PrioritySection) => section === undefined || section === id || visited.includes(id);
  const [team, setTeam] = useState<Team | null>(null);
  const [busy, setBusy] = useState(true);
  const [clearing, setClearing] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [feedbackSection, setFeedbackSection] = useState<PrioritySection>();
  const showFeedback = feedbackSection === undefined || feedbackSection === section;
  const [forbidden, setForbidden] = useState(false);
  const load = useCallback(async () => { setTeam(await fetchTeam()); }, []);
  const loadFailed = useCallback((reason: unknown) => {
    setFeedbackSection(undefined);
    if (reason instanceof TeamPermissionError) setForbidden(true);
    else setError("優先設定を取得できませんでした。");
  }, []);
  const reload = useCallback(async () => {
    setError(""); setNotice(""); setBusy(true);
    try { await load(); }
    catch (reason) { loadFailed(reason); }
    finally { setBusy(false); }
  }, [load, loadFailed]);
  useEffect(() => {
    let active = true;
    void fetchTeam().then(value => { if (active) setTeam(value); })
      .catch(reason => { if (active) loadFailed(reason); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [loadFailed]);
  if (forbidden && !team) {
    // 設定のカテゴリ内では他のカテゴリと同じ見出しを残し、案内は1行にする。
    return <div className={"min-w-0 text-sm " + (section ? "" : "p-3")} data-testid="aoidots-priority-settings">
      {section ? <SettingsSectionHeader title={SECTION_NAMES[section]} /> : null}
      <p role="status" data-testid="aoidots-priority-forbidden" className="text-xs text-muted-foreground">{section ? "管理者のみ表示できます。" : "モデル管理と期間限定優先は管理者のみ表示できます。"}</p>
    </div>;
  }
  // 保存中にカテゴリを移っても、結果は保存を始めたカテゴリにだけ表示する。
  function beginUpdate() {
    setFeedbackSection(section);
    setError("");
    setNotice("");
  }
  async function saveLifecycle(modelId: string, record: LifecycleRecord, expectedUpdatedAt: string | null) {
    beginUpdate(); setBusy(true);
    try {
      await pyFetch("/settings", { method: "PATCH", body: JSON.stringify({ key: "agent_jobs.model_lifecycle", persist: true,
        value: { model_id: modelId, record, expected_updated_at: expectedUpdatedAt } }) });
      setNotice("モデル管理情報を保存しました。");
      try { await load(); } catch { setError("保存済みですが、再取得できませんでした。"); }
      return true;
    } catch (error) {
      const message = error instanceof Error ? error.message : "モデル管理情報を保存できませんでした。";
      setError(message);
      return message;
    }
    finally { setBusy(false); }
  }
  async function create(rules: PriorityCreateItem[]) {
    beginUpdate(); setBusy(true);
    try {
      const result = await pyFetch<{ rules: ModelPriorityRule[] }>("/model-priorities", { method: "POST", body: JSON.stringify({ rules }) });
      const keys = new Set(result.rules.map(rule => `${rule.ledger_id}:${rule.use}`));
      setTeam(current => current ? { ...current, model_priorities: [...result.rules, ...(current.model_priorities ?? []).filter(rule => !keys.has(`${rule.ledger_id}:${rule.use}`) && !result.rules.some(saved => saved.id === rule.id))] } : current);
      setNotice(`期間限定の優先設定を ${result.rules.length} 件登録しました。`);
    } catch (error) { setError(error instanceof Error ? error.message : "優先設定を登録できませんでした。"); }
    finally { setBusy(false); }
  }
  async function clear(rules: ModelPriorityRule[]) {
    beginUpdate(); setClearing(rules[0]?.id ?? null);
    try {
      const results = await Promise.allSettled(rules.map(rule => pyFetch(`/model-priorities/${encodeURIComponent(rule.id)}`, { method: "DELETE" })));
      const removed = new Set(rules.filter((_, index) => results[index].status === "fulfilled").map(rule => rule.id));
      setTeam(current => current ? { ...current, model_priorities: (current.model_priorities ?? []).filter(rule => !removed.has(rule.id)) } : current);
      setNotice(`${removed.size} 件の優先設定を解除しました。`);
      if (removed.size !== rules.length) { setError("一部を解除できませんでした。再取得してください。"); }
    } finally { setClearing(null); }
  }
  return <div className={"min-w-0 space-y-3 text-sm " + (section ? "" : "p-3")} data-testid="aoidots-priority-settings">
    {showFeedback && error && <div role="alert" className="text-destructive">{error} <button type="button" className="underline" disabled={busy || Boolean(clearing)} onClick={() => void reload()}>再取得</button></div>}
    {showFeedback && notice && <div role="status" className="text-xs text-muted-foreground">{notice}</div>}
    {team ? <>
      {mounted("lifecycle") && <div hidden={section !== undefined && section !== "lifecycle"}><LifecycleSettings team={team} busy={busy || Boolean(clearing)} onSaveLifecycle={saveLifecycle} onRefresh={() => void reload()} /></div>}
      {mounted("priorities") && <div hidden={section !== undefined && section !== "priorities"}><TemporaryModelPriorityPanel standalone={section !== undefined} ledger={team.model_ledger ?? []} providers={team.providers ?? []} priorities={team.model_priorities ?? []} creatingPriority={busy} clearingPriorityId={clearing} onCreatePriority={rules => void create(rules)} onClearPriority={rule => void clear([rule])} onClearPriorities={rules => void clear(rules)} /></div>}
    </> : busy ? <p className="text-muted-foreground">優先設定を読み込み中…</p> : error ? null : <p className="text-muted-foreground">優先設定を取得できません</p>}
  </div>;
});
