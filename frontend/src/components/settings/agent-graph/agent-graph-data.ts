"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { pooled } from "@/lib/async-pool";
import { agentApi, agentKey, agentPath, agentRequest, AgentApiError, type AgentDelegatePolicy, type AgentRecord, type AgentRevision, type AgentToolCatalogEntry } from "@/lib/agents-api";
import { describeSettingsSaveError } from "@/components/settings/settings-connection";
import { pyFetch } from "@/components/settings/llm-model-section-types";
import type { SpecialtyTeam, Team } from "@/components/settings/agent-map/agent-map-model";
import { isNewId, resolveTempIds, teamColor, type GraphAgent, type MapTeam, type SaveStep } from "./agent-graph-model";

export type GraphData = {
  me: { id: string; role: string } | null;
  users: Record<string, string>;
  agents: GraphAgent[];
  tools: AgentToolCatalogEntry[];
  teams: MapTeam[];
};
type Status = "loading" | "ready" | "offline";
const RETRY_MS = [2_000, 3_000, 5_000, 10_000] as const;

export async function readAll(): Promise<GraphData> {
  const status = await fetch("/api/auth/status", { credentials: "include", cache: "no-store" }).then(r => r.ok ? r.json() : null).catch(() => null) as { user?: { id?: string; role?: string } } | null;
  const me = status?.user?.id ? { id: String(status.user.id), role: String(status.user.role ?? "user") } : null;
  const [list, tools, teamList, users] = await Promise.all([
    agentRequest<{ agents: (AgentRecord & { created_by?: string | null })[] }>("/api/agents?limit=200"),
    agentApi.toolCatalog().catch(() => ({ tools: [] as AgentToolCatalogEntry[] })),
    agentRequest<{ teams: import("@/lib/api-types.gen").components["schemas"]["TeamRead"][] }>("/api/agent-teams"),
    fetch("/api/users/list", { credentials: "include", cache: "no-store" }).then(r => r.ok ? r.json() : []).catch(() => []) as Promise<{ id: string; username?: string; display_name?: string | null }[]>,
  ]);
  const live = list.agents.filter(agent => agent.state !== "retired");
  const revisions = await pooled(live.map(agent => () => agentRequest<{ revisions: AgentRevision[] }>(`${agentPath(agent.id)}/revisions?limit=1`).then(r => r.revisions[0] ?? null).catch(() => null)));
  const byId = new Map(live.map((agent, index) => [agent.id, revisions[index]]));
  return {
    me,
    users: Object.fromEntries((Array.isArray(users) ? users : []).map(user => [String(user.id), user.display_name || user.username || "持ち主"])),
    agents: list.agents.map(agent => ({ ...agent, revision: byId.get(agent.id) ?? null })),
    tools: tools.tools,
    teams: teamList.teams.filter(team => !team.archived_at).map(team => ({ id: team.id, key: team.key, name: team.name, description: team.description, sort_order: team.sort_order, updated_at: team.updated_at, members: team.members, color: teamColor(team.id, team.key) })),
  };
}

/**
 * Everything the map draws. A failed read is retried at a calm pace (one quiet state for the whole page, no raw
 * error), and `reload` reads again after a save.
 */
export function useGraphData() {
  const [data, setData] = useState<GraphData | null>(null);
  const [status, setStatus] = useState<Status>("loading");
  const attempts = useRef(0);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let active = true; let timer: number | undefined;
    readAll().then(value => { if (!active) return; attempts.current = 0; setData(value); setStatus("ready"); })
      .catch(() => { if (!active) return; setStatus(current => current === "ready" ? "ready" : "offline"); timer = window.setTimeout(() => setTick(value => value + 1), RETRY_MS[Math.min(attempts.current++, RETRY_MS.length - 1)]); });
    return () => { active = false; window.clearTimeout(timer); };
  }, [tick]);
  const reload = useCallback(async () => { const value = await readAll(); setData(value); setStatus("ready"); return value; }, []);
  return { data, status, reload };
}

/** The 成人向けチーム as 経路と実行手段 reads it (GET /api/settings `job_team`): its members and the executors' state. */
export type SpecialtyData = { team: Team; specialty: SpecialtyTeam };

/**
 * The 成人向けチーム (`specialty_teams.<id>`) for the Agents of that team, read again whenever the view is shown (the
 * other view may have changed it). A failed read gives null: the map then shows the first route as before, quietly.
 */
export function useSpecialtyTeam(active: boolean, id = "nsfw"): SpecialtyData | null {
  const [value, setValue] = useState<SpecialtyData | null>(null);
  useEffect(() => {
    if (!active) return;
    let live = true;
    pyFetch<{ settings?: { job_team?: Team } }>("/settings").then(data => {
      const team = data?.settings?.job_team; const specialty = team?.specialty_teams?.[id];
      if (live && team && specialty && Array.isArray(specialty.members)) setValue({ team, specialty });
    }).catch(() => { /* keeps the last value (or none) */ });
    return () => { live = false; };
  }, [active, id]);
  return value;
}

export type SaveFailure = { conflict?: boolean; teamId?: string; key: string; kind: SaveStep["kind"]; agent: string; item: string; reason: string };
export type SaveOutcome = { done: string[]; failures: SaveFailure[]; created: Map<string, string> };

/**
 * Runs a save plan: new Agents first (their temporary ids are replaced in the delegate lists), then the new
 * revisions, then the state changes, then the map's teams. Every step is tried; a failure is reported per Agent
 * and item, and the steps that went through stay saved.
 */
export async function runSavePlan(steps: SaveStep[], createdIds = new Map<string, string>()): Promise<SaveOutcome> {
  const done: string[] = []; const failures: SaveFailure[] = [];
  const reason = (cause: unknown) => describeSettingsSaveError(cause instanceof AgentApiError ? cause : null, "通信に失敗しました");
  for (const step of steps) {
    if (step.kind !== "create") continue;
    try {
      let id = createdIds.get(step.tempId);
      if (!id) { id = (await agentApi.create({ display_name: step.name, idempotency_key: step.createKey })).agent.id; createdIds.set(step.tempId, id); }
      done.push(`${step.name} を作成`);
    } catch (cause) { failures.push({ key: step.tempId, kind: "create", agent: step.name, item: "作成", reason: reason(cause) }); }
  }
  const resolve = (policy: AgentDelegatePolicy | undefined) => resolveTempIds(policy, createdIds);
  for (const step of steps) {
    if (step.kind === "create") {
      const id = createdIds.get(step.tempId); if (!id) continue;
      try {
        await agentApi.revision(id, { ...step.body, delegate_policy: resolve(step.body.delegate_policy), idempotency_key: `${step.createKey}:v1` } as Parameters<typeof agentApi.revision>[1]);
        done.push(`${step.name} の最初の版`);
        if (step.activate) { await agentApi.state(id, "active", "draft"); done.push(`${step.name} を有効に`); }
      } catch (cause) { failures.push({ key: step.tempId, kind: "create", agent: step.name, item: "最初の版・有効化", reason: reason(cause) }); }
    } else if (step.kind === "revision") {
      const policy = resolve(step.body.delegate_policy);
      if (step.body.delegate_policy && policy && policy.agents !== "any_owned" && step.body.delegate_policy.agents !== "any_owned" && policy.agents.length !== step.body.delegate_policy.agents.length) {
        failures.push({ key: step.agentId, kind: "revision", agent: step.name, item: "依頼できる相手", reason: "相手の新しい Agent を作れなかったため、保存していません" }); continue;
      }
      try {
        await agentApi.revision(step.agentId, { ...step.body, ...(policy ? { delegate_policy: policy } : {}), idempotency_key: agentKey() } as Parameters<typeof agentApi.revision>[1]);
        done.push(`${step.name}: ${step.fields.join("・")}`);
      } catch (cause) { failures.push({ key: step.agentId, kind: "revision", agent: step.name, item: step.fields.join("・"), reason: reason(cause) }); }
    }
  }
  for (const step of steps) {
    if (step.kind !== "state") continue;
    try { await agentApi.state(step.agentId, step.to, step.from); done.push(`${step.name} を${step.to === "active" ? "有効" : "一時停止"}に`); }
    catch (cause) { failures.push({ key: step.agentId, kind: "state", agent: step.name, item: "状態", reason: reason(cause) }); }
  }
  for (const step of steps) {
    if (step.kind !== "team-create" && step.kind !== "team-patch" && step.kind !== "team-delete") continue;
    const team = step.team;
    try {
      const members = team.members.map(member => {
        if (!isNewId(member.agent_id)) return member;
        const id = createdIds.get(member.agent_id);
        if (!id) throw new Error("新しい Agent を作れなかったため、所属を保存していません");
        return { ...member, agent_id: id };
      });
      const path = `/api/agent-teams/${encodeURIComponent(team.id)}`;
      if (step.kind === "team-create") await agentRequest("/api/agent-teams", "POST", { id: team.id, name: team.name, description: team.description, sort_order: team.sort_order, members });
      else {
        if (!team.updated_at) throw new Error("チームの更新日時がありません");
        if (step.kind === "team-patch") await agentRequest(path, "PATCH", { expected_updated_at: team.updated_at, name: team.name, description: team.description, sort_order: team.sort_order, members });
        else await agentRequest(`${path}?expected_updated_at=${encodeURIComponent(team.updated_at)}`, "DELETE");
      }
      done.push(`チーム「${team.name}」`);
    } catch (cause) { failures.push({ conflict: cause instanceof AgentApiError && cause.status === 409, key: "teams", teamId: team.id, kind: step.kind, agent: team.name, item: "チーム", reason: cause instanceof AgentApiError ? reason(cause) : cause instanceof Error ? cause.message : reason(cause) }); }
  }
  return { done, failures, created: createdIds };
}

/** The texts of the current revision for editing (never the list API's redacted / truncated copy). */
export async function readEditable(agentId: string, revisionId: string) {
  return agentApi.editableRevision(agentId, revisionId);
}
