import type { components } from "@/lib/api-types.gen";
/**
 * Agent Map（Agent とつながり）の素の計算。画面は持たない。
 *
 * - Agent の箱のまとまり（チーム）を決める。
 * - 版の `delegate_policy` / `tool_ids` から「依頼できる」線を出す（裏側の `revision_allows_agent_delegate` と同じ読み方）。
 * - 下書き（まだ保存していない変更）を重ね、保存で送る中身と、保存前に見せる変更の一覧を作る。
 */
import type { AgentDelegatePolicy, AgentModelOverrides, AgentRecord, AgentRevision } from "@/lib/agents-api";
import type { ModelRoute } from "@/lib/model-roles-api";

export const TEXT_FIELDS = ["mission", "responsibility_summary", "operational_instructions"] as const;
export type TextField = typeof TEXT_FIELDS[number];
export const TEXT_LABELS: Record<TextField, string> = { mission: "ミッション", responsibility_summary: "責務", operational_instructions: "業務指示" };
export const TEXT_LIMITS: Record<TextField, number> = { mission: 10_000, responsibility_summary: 10_000, operational_instructions: 30_000 };
/** The list API redacts and truncates the texts; a text carrying this marker is never saved. */
export const REDACTION_MARKER = "[REDACTED]";


const TEAM_COLORS = ["#0f766e", "#1d4ed8", "#0369a1", "#b45309", "#c2410c", "#0e7490", "#7c3aed", "#4d7c0f", "#be185d"];

export type GraphAgent = AgentRecord & { created_by?: string | null; revision: AgentRevision | null };
export type TeamMember = components["schemas"]["TeamMember"];
export type MapTeam = { id: string; key: string | null; name: string; description: string | null; sort_order: number; updated_at: string | null; color: string; members: TeamMember[] };
export type DirectRole = "secretary" | "librarian" | "commander" | "staff";
/** user_settings.agent_map: the teams drawn on the map (the map's own grouping; who may delegate is the lines). */

export type AgentEdit = {
  name?: string;
  /** Changed texts only; `textBase` is what `editable` returned for `textRevision`. */
  texts?: Partial<Record<TextField, string>>;
  textBase?: Record<TextField, string>;
  textRevision?: string;
  modelOverrides?: AgentModelOverrides;
  toolIds?: string[];
  delegate?: AgentDelegatePolicy;
  state?: "active" | "paused";
};
export type NewAgentBase = {
  mission: string; responsibility_summary: string; operational_instructions: string;
  capability_ceiling: string[]; model_overrides: AgentModelOverrides; tool_ids: string[]; delegate_policy: AgentDelegatePolicy;
  budget_policy: AgentRevision["budget_policy"]; concurrency_policy: AgentRevision["concurrency_policy"];
};
export type NewAgent = { id: string; name: string; owner: string; activate: boolean; copyOf?: string; base: NewAgentBase; createKey: string };
export type GraphDraft = { edits: Record<string, AgentEdit>; created: NewAgent[]; teams: MapTeam[] };
export const emptyDraft = (teams: MapTeam[] = []): GraphDraft => ({ edits: {}, created: [], teams });
export const isNewId = (id: string) => id.startsWith("new:");

// ── 実効値（保存済み + 下書き） ──
export type Effective = {
  id: string; name: string; state: AgentRecord["state"]; owner: string; isDefault: boolean; isNew: boolean;
  slug: string; version: number | null; summary: string;
  toolIds: string[] | null; delegate: AgentDelegatePolicy | null; modelOverrides: AgentModelOverrides | null;
  capabilities: string[]; specialty: string | null; legacy: boolean;
  managerAgentId: string | null; jobTitle: string | null; characterName: string | null;
  concurrencyPolicy: AgentRevision["concurrency_policy"] | null;
};

export function effectiveAgents(agents: GraphAgent[], draft: GraphDraft): Effective[] {
  const saved = agents.map(agent => {
    const r = agent.revision; const edit = draft.edits[agent.id] ?? {};
    const legacy = !!r && r.model_overrides == null && r.tool_ids == null && r.delegate_policy == null;
    const overrides = edit.modelOverrides ?? r?.model_overrides ?? null;
    const managerAgentId = agent.manager_agent_id ?? agent.organization_profile?.manager_agent_id ?? null;
    const jobTitle = agent.job_title ?? agent.organization_profile?.job_title ?? null;
    return {
      id: agent.id, name: edit.name ?? r?.display_name ?? agent.display_name, state: edit.state ?? agent.state, owner: String(agent.created_by ?? ""),
      isDefault: !!agent.is_default_chat_agent, isNew: false, slug: agent.slug ?? "", version: r?.version ?? null,
      summary: shortText(edit.texts?.responsibility_summary ?? r?.responsibility_summary) || shortText(edit.texts?.mission ?? r?.mission),
      toolIds: edit.toolIds ?? r?.tool_ids ?? null, delegate: edit.delegate ?? r?.delegate_policy ?? null, modelOverrides: overrides,
      capabilities: r?.capability_ceiling ?? [], specialty: specialtyOf(overrides), legacy: legacy && !edit.toolIds && !edit.delegate && !edit.modelOverrides,
      managerAgentId: typeof managerAgentId === "string" && managerAgentId ? managerAgentId : null,
      jobTitle: typeof jobTitle === "string" && jobTitle ? jobTitle : null,
      characterName: typeof agent.character_name === "string" && agent.character_name ? agent.character_name : null,
      concurrencyPolicy: r?.concurrency_policy ?? null,
    } satisfies Effective;
  });
  const created = draft.created.map(item => {
    const edit = draft.edits[item.id] ?? {};
    const overrides = edit.modelOverrides ?? item.base.model_overrides;
    return {
      id: item.id, name: edit.name ?? item.name, state: (edit.state ?? (item.activate ? "active" : "draft")) as AgentRecord["state"], owner: item.owner,
      isDefault: false, isNew: true, slug: "", version: null,
      summary: shortText(edit.texts?.responsibility_summary ?? item.base.responsibility_summary) || shortText(edit.texts?.mission ?? item.base.mission),
      toolIds: edit.toolIds ?? item.base.tool_ids, delegate: edit.delegate ?? item.base.delegate_policy, modelOverrides: overrides,
      capabilities: item.base.capability_ceiling, specialty: specialtyOf(overrides), legacy: false,
      managerAgentId: null, jobTitle: null, characterName: null,
      concurrencyPolicy: item.base.concurrency_policy ?? null,
    } satisfies Effective;
  });
  return [...saved, ...created];
}

/** 同時実行上限の短い表記（例: 「同時 1」「同時 4（上限 8）」）。未設定なら null。 */
export function concurrencyLabel(policy: AgentRevision["concurrency_policy"] | null | undefined): string | null {
  if (!policy) return null;
  const runs = typeof policy.max_parallel_runs === "number" && policy.max_parallel_runs > 0 ? policy.max_parallel_runs : null;
  const tasks = typeof policy.max_parallel_tasks === "number" && policy.max_parallel_tasks > 0 ? policy.max_parallel_tasks : null;
  if (runs && tasks && tasks !== runs) return `同時 ${runs}（上限 ${tasks}）`;
  if (runs) return `同時 ${runs}`;
  if (tasks) return `同時 ${tasks}`;
  return null;
}
/** The one-line role shown on a box: the list API's redaction marks are dropped (only for display). */
export function shortText(value: string | null | undefined): string {
  return (value ?? "").replaceAll(REDACTION_MARKER, "").replace(/\s+/g, " ").trim();
}
function specialtyOf(overrides: AgentModelOverrides | null | undefined): string | null {
  const value = (overrides as Record<string, unknown> | null | undefined)?.specialty_team;
  return typeof value === "string" && value ? value : null;
}

// ── 依頼の決まり（裏側の revision_allows_agent_delegate と同じ読み方） ──
export type DelegateMode =
  | { kind: "list"; agents: string[]; hasTool: boolean }
  | { kind: "any"; hasTool: boolean }
  /** No P2 fields: the historical behaviour lets it delegate to anyone. */
  | { kind: "legacy" }
  /** No revision, or only part of the P2 fields: it cannot delegate. */
  | { kind: "none" };

export function delegateMode(agent: Pick<Effective, "toolIds" | "delegate" | "legacy" | "version" | "isNew">): DelegateMode {
  if (agent.legacy) return { kind: "legacy" };
  if (agent.version == null && !agent.isNew && !agent.delegate) return { kind: "none" };
  if (!agent.toolIds || !agent.delegate) return { kind: "none" };
  const hasTool = agent.toolIds.some(id => id.trim().toLowerCase() === "delegate");
  return agent.delegate.agents === "any_owned" ? { kind: "any", hasTool } : { kind: "list", agents: agent.delegate.agents, hasTool };
}
/** Who `from` may hand work to among `pool` (same owner, active, not itself), as the server would decide. */
export function reachable(from: Effective, pool: Effective[]): string[] {
  const mode = delegateMode(from);
  const candidates = pool.filter(item => item.id !== from.id && item.owner === from.owner && item.state === "active");
  if (mode.kind === "legacy") return candidates.map(item => item.id);
  if (mode.kind === "any") return mode.hasTool ? candidates.map(item => item.id) : [];
  if (mode.kind === "list") return mode.hasTool ? candidates.filter(item => mode.agents.includes(item.id)).map(item => item.id) : [];
  return [];
}

export type GraphEdge = { id: string; source: string; target: string; kind: "agent"; inert: boolean; mutual: boolean };
/** Drawn lines: explicit agent lists. `any` / `legacy` are shown on the box, not as lines. */
export function graphEdges(list: Effective[], visible: Set<string>): GraphEdge[] {
  const edges: GraphEdge[] = [];
  const explicit = new Map<string, Set<string>>();
  for (const agent of list) {
    const mode = delegateMode(agent);
    if (mode.kind === "list") explicit.set(agent.id, new Set(mode.agents));
  }
  for (const agent of list) {
    if (!visible.has(agent.id)) continue;
    const mode = delegateMode(agent);
    if (mode.kind === "list") for (const target of mode.agents) {
      if (target === agent.id || !visible.has(target)) continue;
      edges.push({ id: `e:${agent.id}>${target}`, source: agent.id, target, kind: "agent", inert: !mode.hasTool, mutual: !!explicit.get(target)?.has(agent.id) });
    }
  }
  return edges;
}

// ── まとまり（チーム） ──
export type GroupKind = "entry" | "direct" | "user" | "shared" | "unassigned" | "inactive";
export type MapAssignment = { agentId: string; roles: TeamMember[]; teamIds: string[]; active: boolean };
export type MapRelation = { source: string; target: string; kind: "direct" | "hierarchy" | "member" | "reference"; teamId?: string };
export type MapGroup = {
  id: string;
  kind: GroupKind;
  name: string;
  note: string;
  color: string;
  members: string[];
  locked: boolean;
  assignments: MapAssignment[];
  references: MapAssignment[];
  leaderId: string | null;
  commanderId?: string | null;
  directRoles?: Record<string, DirectRole>;
  relations: MapRelation[];
};

const COMMANDER_SLUG = "mediaops-media-director";
const SECRETARY_SLUGS = new Set(["ops-task-recorder", "ops-secretary"]);
const LIBRARIAN_SLUG = "ops-librarian";
const DIRECT_ROLE_ORDER: Record<DirectRole, number> = { secretary: 0, librarian: 1, staff: 2, commander: 3 };

/**
 * 窓口（AoiDots）の直属スタッフの役割を判定する。
 * backend が `manager_agent_id` を返す場合はそれを優先し、未返却の現行 API では設計書 3.4 の既知 slug でフォールバックする。
 */
export function directRoleOf(agent: Pick<Effective, "slug" | "managerAgentId">, entryId: string | null): DirectRole | null {
  if (agent.slug === COMMANDER_SLUG) return "commander";
  if (SECRETARY_SLUGS.has(agent.slug)) return !agent.managerAgentId || (entryId != null && agent.managerAgentId === entryId) ? "secretary" : null;
  if (agent.slug === LIBRARIAN_SLUG) return !agent.managerAgentId || (entryId != null && agent.managerAgentId === entryId) ? "librarian" : null;
  if (entryId && agent.managerAgentId === entryId) return "staff";
  return null;
}

const STANDARD_TEAM_COLORS = new Map<string, string>([
  ["development", "#0f766e"],
  ["writing", "#1d4ed8"],
  ["writing_research", "#1d4ed8"],
  ["research", "#0369a1"],
  ["image", "#b45309"],
  ["media", "#b45309"],
  ["video", "#c2410c"],
  ["operations", "#0e7490"],
  ["crowdworks", "#7c3aed"],
  ["sns", "#4d7c0f"],
  ["adult", "#be185d"],
]);
/** Standard teams use their key; other colors remain stable by ID. */
export function teamColor(id: string, key?: string | null): string {
  const standard = key ? STANDARD_TEAM_COLORS.get(key) : undefined;
  if (standard) return standard;
  let hash = 2166136261;
  for (const char of id) hash = Math.imul(hash ^ char.charCodeAt(0), 16777619);
  return TEAM_COLORS[(hash >>> 0) % TEAM_COLORS.length];
}
const roleRank: Record<TeamMember["role"], number> = { leader: 0, worker: 1, reviewer: 2, verifier: 3 };
/** Display projection only: these relations do not change delegation permissions. */
export function groupAgents(list: Effective[], teams: MapTeam[], options: { foldInactive: boolean }): MapGroup[] {
  const byId = new Map(list.map(a => [a.id, a]));
  const ordered = [...teams].sort((a, b) => a.sort_order - b.sort_order || a.id.localeCompare(b.id));
  const uses = new Map<string, Set<string>>();
  for (const team of ordered) for (const m of team.members) if (byId.has(m.agent_id)) {
    const ids = uses.get(m.agent_id) ?? new Set<string>(); ids.add(team.id); uses.set(m.agent_id, ids);
  }
  const shared = new Set<string>();
  for (const [id, ids] of uses) if (ids.size > 1 && ordered.some(t => t.members.some(m => m.agent_id === id && (m.role === "reviewer" || m.role === "verifier" || (m.role === "worker" && ["設計担当", "設計相談"].includes(m.label ?? "")))))) shared.add(id);
  const placed = new Set<string>(); const groups: MapGroup[] = [];
  const add = (group: Omit<MapGroup, "assignments" | "references" | "leaderId" | "relations"> & Partial<Pick<MapGroup, "assignments" | "references" | "leaderId" | "relations" | "commanderId" | "directRoles">>) =>
    groups.push({ assignments: [], references: [], leaderId: null, relations: [], ...group });
  const take = (predicate: (a: Effective) => boolean) => list.filter(a => !placed.has(a.id) && predicate(a)).map(a => { placed.add(a.id); return a.id; });

  const entry = take(a => a.isDefault);
  const entryId = entry[0] ?? null;
  if (entry.length) add({ id: "g:entry", kind: "entry", name: "窓口", note: "直接対話", color: "#2f7fb5", members: entry, locked: true });

  const directCandidates = list
    .filter(a => {
      if (placed.has(a.id)) return false;
      if (options.foldInactive && a.state !== "active") return false;
      const role = directRoleOf(a, entryId);
      if (!role) return false;
      if (role !== "commander" && uses.has(a.id)) return false;
      return true;
    })
    .map(a => ({ agent: a, role: directRoleOf(a, entryId)! }))
    .sort((a, b) => DIRECT_ROLE_ORDER[a.role] - DIRECT_ROLE_ORDER[b.role] || a.agent.name.localeCompare(b.agent.name, "ja"));
  const directIds = directCandidates.map(({ agent }) => { placed.add(agent.id); return agent.id; });
  const directRoles: Record<string, DirectRole> = Object.fromEntries(directCandidates.map(({ agent, role }) => [agent.id, role]));
  const commanderId = directCandidates.find(({ role }) => role === "commander")?.agent.id ?? null;
  if (directIds.length) {
    add({
      id: "g:direct",
      kind: "direct",
      name: "AoiDots 直属",
      note: `${directIds.length} 役`,
      color: "#2f7fb5",
      members: directIds,
      locked: true,
      leaderId: commanderId,
      commanderId,
      directRoles,
      relations: entryId ? directIds.map(id => ({ source: entryId, target: id, kind: "direct" as const })) : [],
    });
  }

  if (options.foldInactive) {
    const inactive = take(a => a.state !== "active");
    if (inactive.length) add({ id: "g:inactive", kind: "inactive", name: "停止中・下書き", note: "使っていない Agent", color: "#94a3b8", members: inactive, locked: false });
  }
  const sharedIds = take(a => shared.has(a.id));
  if (sharedIds.length) add({ id: "g:shared", kind: "shared", name: "共有の役割", note: "チームをまたいで使う", color: "#5b8fb9", members: sharedIds, locked: true, assignments: sharedIds.map(id => ({ agentId: id, roles: ordered.flatMap(t => t.members.filter(m => m.agent_id === id)), teamIds: [...(uses.get(id) ?? [])], active: byId.get(id)?.state === "active" })) });
  for (const team of ordered) {
    const sorted = [...team.members].filter(m => byId.has(m.agent_id)).sort((a, b) => roleRank[a.role] - roleRank[b.role] || a.sort_order - b.sort_order);
    const ids = [...new Set(sorted.map(m => m.agent_id))];
    const assignments = ids.map(id => ({ agentId: id, roles: sorted.filter(m => m.agent_id === id), teamIds: [...(uses.get(id) ?? [])], active: byId.get(id)?.state === "active" }));
    const members: string[] = []; const references: MapAssignment[] = [];
    for (const assignment of assignments) if (placed.has(assignment.agentId)) references.push(assignment); else { placed.add(assignment.agentId); members.push(assignment.agentId); }
    const leaderId = assignments.find(a => a.roles.some(r => r.role === "leader"))?.agentId ?? null;
    const relations: MapRelation[] = [];
    if (commanderId && leaderId && commanderId !== leaderId) relations.push({ source: commanderId, target: leaderId, kind: "hierarchy", teamId: team.id });
    if (leaderId) for (const a of assignments) if (a.agentId !== leaderId) relations.push({ source: leaderId, target: a.agentId, kind: references.includes(a) ? "reference" : "member", teamId: team.id });
    add({ id: `team:${team.id}`, kind: "user", name: team.name, note: team.description ?? "", color: teamColor(team.id, team.key), members, locked: false, assignments, references, leaderId, relations });
  }
  // 自動グループ（slug 接頭辞によるまとまり）は廃止。未所属は 1 つの「チーム未所属」トレイへ集約する。
  const unassigned = take(() => true);
  if (unassigned.length) add({ id: "g:unassigned", kind: "unassigned", name: "チーム未所属", note: "どのチームにも入っていない", color: "#64748b", members: unassigned, locked: false });
  return groups;
}
export const nextTeamColor = (teams: MapTeam[]) => TEAM_COLORS[teams.length % TEAM_COLORS.length];

// ── 下書きの操作 ──
export type ConnectResult = { ok: true; draft: GraphDraft; message: string; warning?: string } | { ok: false; message: string };
const withEdit = (draft: GraphDraft, id: string, patch: Partial<AgentEdit>): GraphDraft => ({ ...draft, edits: { ...draft.edits, [id]: { ...draft.edits[id], ...patch } } });
const withTool = (tools: string[] | null, tool: string) => tools?.some(item => item.toLowerCase() === tool) ? tools : [...(tools ?? []), tool];

export function lockReason(agent: Effective): string | null {
  if (agent.state === "retired") return "退職した Agent は変えられません。";
  if (agent.isDefault) {
    const mode = delegateMode(agent);
    if (mode.kind !== "list") return "会話の既定の Agent（窓口）の依頼先と道具は固定です（自分の Agent なら誰にでも依頼できます）。";
  }
  return null;
}

/** Draws 「source may hand work to target」. Self lines, other owners and locked sources are refused. */
export function connect(draft: GraphDraft, list: Effective[], sourceId: string, targetId: string): ConnectResult {
  const source = list.find(item => item.id === sourceId); const byId = new Map(list.map(item => [item.id, item]));
  if (!source) return { ok: false, message: "依頼元が見つかりません。" };
  const locked = lockReason(source); if (locked) return { ok: false, message: locked };
  const target = byId.get(targetId);
  if (!target) return { ok: false, message: "相手が見つかりません。" };
  if (sourceId === targetId) return { ok: false, message: "自分自身には線を引けません（自分への委任は実行時に止められます）。" };
  if (source.owner !== target.owner) return { ok: false, message: "持ち主が違う Agent には依頼できません。" };
  if (target.state === "retired") return { ok: false, message: "退職した Agent には依頼できません。" };
  if (source.isDefault && !directRoleOf(target, source.id)) {
    return { ok: false, message: "窓口（AoiDots）はチームへ直接依頼せず、「統括」を挟みます。" };
  }
  const mode = delegateMode(source);
  if (mode.kind === "any" || mode.kind === "legacy") return { ok: false, message: `${source.name} は自分の Agent なら誰にでも依頼できます。相手を絞るには「線でつないだ相手だけ」に切り替えます。` };
  const current = mode.kind === "list" ? mode.agents : [];
  if (current.includes(targetId) && (mode.kind !== "list" || mode.hasTool)) return { ok: false, message: `${source.name} はもう ${target.name} に依頼できます。` };
  const delegate = { agents: [...new Set([...current, targetId])] };
  const warnings: string[] = [];
  if (target.state !== "active") warnings.push(`${target.name} は${target.state === "paused" ? "一時停止中" : "下書き"}です。有効にするまで依頼は届きません。`);
  if (target.specialty && !source.specialty) warnings.push(`${target.name} は専門チームの担当です。ほかの担当の仕事からは割り当てられません。`);
  const back = delegateMode(target);
  if (back.kind === "list" && back.agents.includes(sourceId)) warnings.push(`${source.name} と ${target.name} は互いに依頼できます（依頼の循環は実行時に止められます）。`);
  return { ok: true, draft: withEdit(draft, sourceId, { delegate, toolIds: withTool(source.toolIds, "delegate") }), message: `${source.name} が ${target.name} に依頼できるようにしました`, ...(warnings.length ? { warning: warnings.join(" ") } : {}) };
}

export function disconnect(draft: GraphDraft, list: Effective[], sourceId: string, targetId: string): ConnectResult {
  const source = list.find(item => item.id === sourceId);
  if (!source) return { ok: false, message: "依頼元が見つかりません。" };
  const locked = lockReason(source); if (locked) return { ok: false, message: locked };
  const mode = delegateMode(source);
  if (mode.kind !== "list") return { ok: false, message: "この Agent には個別の線がありません。" };
  const name = list.find(item => item.id === targetId)?.name ?? "相手";
  return { ok: true, draft: withEdit(draft, sourceId, { delegate: { agents: mode.agents.filter(id => id !== targetId) } }), message: `${source.name} から ${name} への線を外しました` };
}

/**
 * 「誰にでも」⇄「線でつないだ相手だけ」。個別へ切り替えるときは、いま依頼できる相手をそのまま線にする
 * （切り替えだけでは、依頼できる相手は変わらない）。
 */
export function setDelegateScope(draft: GraphDraft, list: Effective[], sourceId: string, scope: "any" | "list"): ConnectResult {
  const source = list.find(item => item.id === sourceId);
  if (!source) return { ok: false, message: "Agent が見つかりません。" };
  const locked = lockReason(source); if (locked) return { ok: false, message: locked };
  if (scope === "any") return { ok: true, draft: withEdit(draft, sourceId, { delegate: { agents: "any_owned" }, toolIds: withTool(source.toolIds, "delegate") }), message: `${source.name} を「自分の Agent なら誰にでも依頼できる」にしました` };
  const agents = reachable(source, list);
  return { ok: true, draft: withEdit(draft, sourceId, { delegate: { agents }, toolIds: withTool(source.toolIds, "delegate") }), message: `${source.name} を「線でつないだ相手だけ」にしました（いまの相手 ${agents.length} 件を線にしました）` };
}

export function editAgent(draft: GraphDraft, id: string, patch: Partial<AgentEdit>): GraphDraft { return withEdit(draft, id, patch); }

/** Puts an Agent into a team of the map (or out of teams when `teamId` is `null`). When `fromTeamId` is set, moves out of that team first. */
export function moveToTeam(draft: GraphDraft, agentId: string, teamId: string | null, fromTeamId?: string | null): GraphDraft {
  if (teamId === null) {
    return {
      ...draft,
      teams: draft.teams.map(team => {
        if (fromTeamId && team.id !== fromTeamId) return team;
        const nextMembers = team.members.filter(member => member.agent_id !== agentId);
        return nextMembers.length === team.members.length ? team : { ...team, members: nextMembers };
      }),
    };
  }
  return {
    ...draft,
    teams: draft.teams.map(team => {
      if (fromTeamId && team.id === fromTeamId && team.id !== teamId) {
        const nextMembers = team.members.filter(member => member.agent_id !== agentId);
        return nextMembers.length === team.members.length ? team : { ...team, members: nextMembers };
      }
      if (team.id !== teamId) return team;
      if (fromTeamId && team.members.some(member => member.agent_id === agentId)) return team;
      if (team.members.some(member => member.agent_id === agentId && member.role === "worker")) return team;
      return {
        ...team,
        members: [
          ...team.members,
          { agent_id: agentId, role: "worker", label: null, sort_order: team.members.reduce((max, member) => Math.max(max, member.sort_order + 1), 0) },
        ],
      };
    }),
  };
}

/** The primary chat model of an Agent (the first `chat` route); the other roles inherit it unless set. */
export function primaryRoute(agent: Pick<Effective, "modelOverrides">, revision?: AgentRevision | null): ModelRoute | null {
  return agent.modelOverrides?.chat?.routes?.[0] ?? revision?.effective_model_routes?.chat?.route ?? null;
}
/** The Agent has its own chat model (「この Agent だけの指定」); otherwise it follows the global rules. */
export const hasOwnModel = (agent: Pick<Effective, "modelOverrides">) => !!agent.modelOverrides?.chat?.routes?.length;
/**
 * 「全体の決まりに従う（指定を外す）」: drops the Agent's own chat routes (the other roles stay). Returns undefined when
 * the result is what is saved already (nothing to save), so removing a model picked only in the draft leaves no change.
 */
export function withoutPrimaryRoute(overrides: AgentModelOverrides | null, saved: AgentModelOverrides | null | undefined): AgentModelOverrides | undefined {
  const next = { ...(overrides ?? {}) } as AgentModelOverrides;
  delete next.chat;
  if (sameJson(next, saved) || (saved == null && Object.keys(next).length === 0)) return undefined;
  return next;
}
/** The commander uses the Job model ledger, not the global conversation model. */
export function automaticSupervisor(agent: Pick<Effective, "slug" | "modelOverrides" | "specialty" | "legacy">): boolean {
  return agent.slug.startsWith(COMMANDER_SLUG) && !agent.specialty && !agent.legacy && agent.modelOverrides?.difficulty_routing !== false;
}

/**
 * The chat model the Agent uses and where it comes from. Without an own model it is the model of the global rules
 * (経路と実行手段): the saved version's resolved route when that version follows them too, else `globalRoute` (the
 * resolved route of any Agent that follows the global rules: the rules are the same for every Agent).
 */
export function modelSource(agent: Pick<Effective, "modelOverrides" | "specialty">, revision: AgentRevision | null | undefined, globalRoute: ModelRoute | null): { route: ModelRoute | null; own: boolean } {
  if (hasOwnModel(agent)) return { route: agent.modelOverrides!.chat!.routes[0], own: true };
  const effective = revision?.effective_model_routes?.chat;
  const savedOwn = !!revision?.model_overrides?.chat?.routes?.length;
  if (effective && !savedOwn && (!agent.specialty || effective.source === "specialty_team")) return { route: effective.route, own: false };
  return { route: globalRoute, own: false };
}
/** The global chat route, read off any Agent whose version follows the global rules. */
export function globalChatRoute(revisions: (AgentRevision | null | undefined)[]): ModelRoute | null {
  for (const revision of revisions) {
    const chat = revision?.effective_model_routes?.chat;
    if (chat?.source === "global" && chat.route) return chat.route;
  }
  return null;
}
export function withPrimaryRoute(overrides: AgentModelOverrides | null, route: ModelRoute): AgentModelOverrides {
  const base = { ...(overrides ?? {}) } as AgentModelOverrides;
  const chat = base.chat;
  const same = (item: ModelRoute) => JSON.stringify(item) === JSON.stringify(route);
  base.chat = { ...(chat ?? {}), routes: [route, ...(chat?.routes ?? []).slice(1).filter(item => !same(item))] };
  return base;
}

// ── 会話の経路（通常と予備の 2 つの並び） ──
/** The chat routes in order: the first `primaryCount` are tried as usual, the rest only when every usual one is unusable. */
export type ChatRouteList = { routes: ModelRoute[]; primaryCount: number };
export type ChatRouteSection = "primary" | "backup";
export const MAX_CHAT_ROUTES = 64;
const clampCount = (count: unknown, length: number) => Math.max(1, Math.min(length, typeof count === "number" && Number.isInteger(count) ? count : 1));
const routeList = (routes: ModelRoute[] | null | undefined, count: unknown): ChatRouteList | null => routes?.length ? { routes, primaryCount: clampCount(count, routes.length) } : null;
/** The same route: provider, model, effort (and 課金, which the picker offers as its own row). */
export const sameChatRoute = (a: ModelRoute, b: ModelRoute) => a.kind === "pool" || b.kind === "pool" ? a.kind === b.kind && (a as { pool_id?: string }).pool_id === (b as { pool_id?: string }).pool_id
  : a.provider === b.provider && a.model === b.model && (a.effort ?? null) === (b.effort ?? null) && (a.billing === "paid") === (b.billing === "paid");
/** Select the representative role in the displayed membership, using the same order as the group layout. */
export function roleRoutes(agent: Effective, roles: TeamMember[]): ChatRouteList | null {
  if (agent.isDefault || agent.specialty || agent.modelOverrides?.difficulty_routing !== false) return null;
  const role = [...roles].sort((a, b) => roleRank[a.role] - roleRank[b.role])[0]?.role;
  if (role !== "reviewer" && role !== "verifier") return null;
  const review = agent.modelOverrides.review;
  return routeList(review?.routes, review?.primary_count);
}
/** The Agent's own chat routes (`primary_count` missing → 1, more than the routes → the number of routes). */
export function ownChatRoutes(overrides: AgentModelOverrides | null | undefined): ChatRouteList | null {
  return routeList(overrides?.chat?.routes, overrides?.chat?.primary_count);
}
/** What the saved version actually tries (`effective_model_routes.chat`: `candidates` and `primary_count`). */
export function effectiveChatRoutes(revision: AgentRevision | null | undefined): ChatRouteList | null {
  const chat = revision?.effective_model_routes?.chat;
  if (!chat) return null;
  return routeList(chat.candidates?.length ? chat.candidates : chat.route ? [chat.route] : [], chat.primary_count);
}
/** The routes of the global rules (全体の既定のモデル + its backups), read off any Agent that follows them: 1 usual. */
export function globalChatRoutes(revisions: (AgentRevision | null | undefined)[]): ChatRouteList | null {
  for (const revision of revisions) {
    const chat = revision?.effective_model_routes?.chat;
    if (chat?.source === "global" && chat.route) return routeList(chat.candidates?.length ? chat.candidates : [chat.route], 1);
  }
  return null;
}
/**
 * 「↑」「↓」. Inside a list two rows change places; 「↓」 on the last usual row and 「↑」 on the first backup only move the
 * boundary (the order stays). The usual list never becomes empty.
 */
export function canMoveChatRoute(list: ChatRouteList, index: number, step: 1 | -1): boolean {
  const { routes, primaryCount } = list;
  if (index < 0 || index >= routes.length) return false;
  if (step === 1 && index === primaryCount - 1) return primaryCount > 1;
  if (step === -1 && index === primaryCount) return true;
  const to = index + step;
  return to >= 0 && to < routes.length;
}
export function moveChatRoute(list: ChatRouteList, index: number, step: 1 | -1): ChatRouteList | null {
  if (!canMoveChatRoute(list, index, step)) return null;
  const { routes, primaryCount } = list;
  if (step === 1 && index === primaryCount - 1) return { routes, primaryCount: primaryCount - 1 };
  if (step === -1 && index === primaryCount) return { routes, primaryCount: primaryCount + 1 };
  const next = [...routes]; [next[index], next[index + step]] = [next[index + step], next[index]];
  return { routes: next, primaryCount };
}
/** Adds at the end of the usual or the backup list. A route already in the list, or a 65th, is refused (null). */
export function addChatRoute(list: ChatRouteList, route: ModelRoute, section: ChatRouteSection): ChatRouteList | null {
  if (list.routes.length >= MAX_CHAT_ROUTES || list.routes.some(item => sameChatRoute(item, route))) return null;
  if (section === "backup") return { routes: [...list.routes, route], primaryCount: list.primaryCount };
  return { routes: [...list.routes.slice(0, list.primaryCount), route, ...list.routes.slice(list.primaryCount)], primaryCount: list.primaryCount + 1 };
}
/** Removing a usual row makes the usual list one shorter (never empty: the first backup becomes usual). The last route stays. */
export function removeChatRoute(list: ChatRouteList, index: number): ChatRouteList | null {
  if (list.routes.length <= 1 || index < 0 || index >= list.routes.length) return null;
  const routes = list.routes.filter((_, at) => at !== index);
  return { routes, primaryCount: clampCount(index < list.primaryCount ? list.primaryCount - 1 : list.primaryCount, routes.length) };
}
export function replaceChatRoute(list: ChatRouteList, index: number, route: ModelRoute): ChatRouteList | null {
  if (list.routes.some((item, at) => at !== index && sameChatRoute(item, route))) return null;
  return { routes: list.routes.map((item, at) => at === index ? route : item), primaryCount: list.primaryCount };
}
/** The draft's `model_overrides` with `{chat: {routes, primary_count}}`; the other fields of chat and the other roles stay. */
export function withChatRoutes(overrides: AgentModelOverrides | null | undefined, list: ChatRouteList): AgentModelOverrides {
  return { ...(overrides ?? {}), chat: { ...(overrides?.chat ?? {}), routes: list.routes, primary_count: clampCount(list.primaryCount, list.routes.length) } } as AgentModelOverrides;
}
/** The small chip after the first route on a box: 「＋(the other usual) ／ 予備 (backups)」, the empty parts left out. */
export function chatRouteMore(list: ChatRouteList | null): string | null {
  if (!list) return null;
  const rest = list.primaryCount - 1, backup = list.routes.length - list.primaryCount;
  const parts = [rest > 0 ? `＋${rest}` : "", backup > 0 ? `予備 ${backup}` : ""].filter(Boolean);
  return parts.length ? parts.join(" ／ ") : null;
}
/** The whole order for a title: 「1. … → 2. … ／ 予備: 3. … → 4. …」. */
export function chatRouteOrder(list: ChatRouteList, name: (route: ModelRoute) => string): string {
  const line = (routes: ModelRoute[], from: number) => routes.map((route, i) => `${from + i + 1}. ${name(route)}`).join(" → ");
  const backup = list.routes.slice(list.primaryCount);
  return `${line(list.routes.slice(0, list.primaryCount), 0)}${backup.length ? ` ／ 予備: ${line(backup, list.primaryCount)}` : ""}`;
}

// ── 変更の一覧と保存 ──
const sameJson = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
const routeText = (route: ModelRoute | null | undefined) => !route ? "既定" : route.kind === "pool" ? `共有枠 ${route.pool_id}` : `${route.model}${route.effort ? `（${route.effort}）` : ""}${route.billing === "paid" ? " 従量課金" : ""}`;

export type ChangeGroup = { id: string; title: string; items: string[]; warnings: string[] };
export function describeChanges(agents: GraphAgent[], draft: GraphDraft, savedTeams: MapTeam[], modelName: (route: ModelRoute | null | undefined) => string = routeText): ChangeGroup[] {
  const list = effectiveAgents(agents, draft);
  const byId = new Map(list.map(item => [item.id, item]));
  const nameOf = (id: string) => byId.get(id)?.name ?? "（見えない Agent）";
  const groups: ChangeGroup[] = [];
  for (const created of draft.created) {
    const item = byId.get(created.id)!;
    groups.push({ id: created.id, title: `${item.name}（新しい Agent）`, items: [`作成して最初の版 v1 を作る${created.copyOf ? `（${nameOf(created.copyOf)} の複製）` : ""}`, item.state === "active" ? "保存したら有効にする" : "下書きのまま置く", ...delegateDiff(null, item.delegate, nameOf)], warnings: [] });
  }
  for (const agent of agents) {
    const edit = draft.edits[agent.id]; if (!edit) continue;
    const r = agent.revision; const now = byId.get(agent.id)!;
    const items: string[] = []; const warnings: string[] = [];
    if (edit.name !== undefined && edit.name !== (r?.display_name ?? agent.display_name)) items.push(`名前 ${r?.display_name ?? agent.display_name} → ${edit.name}`);
    for (const field of TEXT_FIELDS) {
      const value = edit.texts?.[field]; const base = edit.textBase?.[field];
      if (value !== undefined && base !== undefined && value !== base) items.push(`${TEXT_LABELS[field]}を変更（${value.length - base.length >= 0 ? "+" : ""}${value.length - base.length} 文字）`);
    }
    if (edit.modelOverrides && !sameJson(edit.modelOverrides, r?.model_overrides)) {
      const before = modelName(r?.model_overrides?.chat?.routes?.[0] ?? r?.effective_model_routes?.chat?.route);
      const after = ownChatRoutes(edit.modelOverrides);
      const chatChanged = !sameJson(edit.modelOverrides.chat, r?.model_overrides?.chat);
      if (after && chatChanged) items.push(`会話の経路: 通常 ${after.primaryCount} 本・予備 ${after.routes.length - after.primaryCount} 本（先頭 ${modelName(after.routes[0])}）`);
      else if (!after && r?.model_overrides?.chat?.routes?.length) items.push(`モデル ${before} の指定を外し、全体の決まりに従う`);
      else items.push("モデル以外の役割の指定を変更");
    }
    if (edit.toolIds && !sameJson(edit.toolIds, r?.tool_ids)) {
      const before = new Set(r?.tool_ids ?? []); const after = new Set(edit.toolIds);
      const added = edit.toolIds.filter(id => !before.has(id)); const removed = (r?.tool_ids ?? []).filter(id => !after.has(id));
      items.push([added.length ? `道具を足す: ${added.join("、")}` : "", removed.length ? `道具を外す: ${removed.join("、")}` : ""].filter(Boolean).join("／"));
    }
    if (edit.delegate && !sameJson(edit.delegate, r?.delegate_policy)) items.push(...delegateDiff(r?.delegate_policy ?? null, edit.delegate, nameOf));
    if (edit.state && edit.state !== agent.state) items.push(`状態 ${stateLabel(agent.state)} → ${stateLabel(edit.state)}`);
    const mode = delegateMode(now);
    if (mode.kind === "list") for (const target of mode.agents) {
      const other = byId.get(target);
      if (other && other.state !== "active" && !(r?.delegate_policy && Array.isArray(r.delegate_policy.agents) && r.delegate_policy.agents.includes(target))) warnings.push(`${other.name} は${stateLabel(other.state)}です。有効にするまで依頼は届きません。`);
    }
    if (!items.length) continue;
    // A state change alone makes no new version.
    const revisionItems = items.filter(item => !item.startsWith("状態 "));
    const reversion = !revisionItems.length ? "" : r ? `（v${r.version} → v${r.version + 1}）` : "（最初の版 v1）";
    groups.push({ id: agent.id, title: `${now.name}${reversion}`, items, warnings });
  }
  const teamItems = teamDiff(savedTeams, draft.teams, nameOf);
  if (teamItems.length) groups.push({ id: "teams", title: "チーム（図のまとまり）", items: teamItems, warnings: [] });
  return groups;
}
export const stateLabel = (state: string) => ({ active: "有効", paused: "一時停止", draft: "下書き", retired: "退職" } as Record<string, string>)[state] ?? state;
function delegateDiff(before: AgentDelegatePolicy | null, after: AgentDelegatePolicy | null, nameOf: (id: string) => string): string[] {
  if (!after) return [];
  const items: string[] = [];
  const b = before?.agents; const a = after.agents;
  if (a === "any_owned" && b !== "any_owned") items.push("依頼できる相手を「自分の Agent なら誰にでも」に");
  else if (a !== "any_owned") {
    if (b === "any_owned") items.push(`依頼できる相手を「線でつないだ相手だけ」（${a.length <= 5 ? a.map(nameOf).join("、") || "なし" : `${a.length} 件`}）に`);
    const prev = Array.isArray(b) ? b : [];
    const added = a.filter(id => !prev.includes(id)); const removed = prev.filter(id => !a.includes(id));
    if (b !== "any_owned" && added.length) items.push(`依頼できる相手に追加: ${added.map(nameOf).join("、")}`);
    if (b !== "any_owned" && removed.length) items.push(`依頼できる相手から外す: ${removed.map(nameOf).join("、")}`);
  }
  return items;
}
function teamDiff(before: MapTeam[], after: MapTeam[], nameOf: (id: string) => string): string[] {
  const items: string[] = [];
  for (const team of after) {
    const prev = before.find(item => item.id === team.id);
    const start = items.length;
    if (!prev) { items.push(`チーム「${team.name}」を作る${team.members.length ? `（${team.members.map(member => nameOf(member.agent_id)).join("、")}）` : ""}`); continue; }
    if (!sameJson(prev, team) && prev.name === team.name && sameJson(prev.members, team.members)) items.push(`チーム「${team.name}」を変更`);
    if (prev.name !== team.name) items.push(`チーム「${prev.name}」の名前を「${team.name}」に`);
    const added = team.members.filter(member => !prev.members.some(old => old.agent_id === member.agent_id && old.role === member.role)); const removed = prev.members.filter(member => !team.members.some(next => next.agent_id === member.agent_id && next.role === member.role));
    if (added.length) items.push(`「${team.name}」に入れる: ${added.map(member => nameOf(member.agent_id)).join("、")}`);
    if (removed.length) items.push(`「${team.name}」から出す: ${removed.map(member => nameOf(member.agent_id)).join("、")}`);
    if (items.length === start && !sameJson(prev, team)) items.push(`チーム「${team.name}」を変更`);
  }
  for (const team of before) if (!after.some(item => item.id === team.id)) items.push(`チーム「${team.name}」をなくす（Agent はそのまま）`);
  return items;
}

export type RevisionBody = { display_name?: string; mission?: string; responsibility_summary?: string; operational_instructions?: string; model_overrides?: AgentModelOverrides; tool_ids?: string[]; delegate_policy?: AgentDelegatePolicy; capability_ceiling?: string[]; budget_policy?: AgentRevision["budget_policy"]; concurrency_policy?: AgentRevision["concurrency_policy"]; version: number };
export type SaveStep =
  | { kind: "create"; tempId: string; name: string; createKey: string; body: RevisionBody; activate: boolean }
  | { kind: "revision"; agentId: string; name: string; body: RevisionBody; fields: string[] }
  | { kind: "state"; agentId: string; name: string; from: AgentRecord["state"]; to: "active" | "paused" }
  | { kind: "team-create" | "team-patch" | "team-delete"; team: MapTeam };

export class RedactedTextError extends Error {}
/**
 * The requests of one save. A revision carries only what changed (the server keeps every omitted field from the
 * previous version); texts are sent only when read from `editable` and changed, and never with the redaction marker.
 */
export function buildSavePlan(agents: GraphAgent[], draft: GraphDraft, savedTeams: MapTeam[]): SaveStep[] {
  const steps: SaveStep[] = [];
  for (const item of draft.created) {
    const edit = draft.edits[item.id] ?? {};
    const texts = Object.fromEntries(TEXT_FIELDS.map(field => [field, edit.texts?.[field] ?? item.base[field]])) as Record<TextField, string>;
    assertNoRedaction(texts, item.name);
    steps.push({ kind: "create", tempId: item.id, name: edit.name ?? item.name, createKey: item.createKey, activate: (edit.state ?? (item.activate ? "active" : "paused")) === "active", body: {
      display_name: edit.name ?? item.name, ...texts, capability_ceiling: item.base.capability_ceiling,
      model_overrides: edit.modelOverrides ?? item.base.model_overrides, tool_ids: edit.toolIds ?? item.base.tool_ids, delegate_policy: edit.delegate ?? item.base.delegate_policy,
      budget_policy: item.base.budget_policy, concurrency_policy: item.base.concurrency_policy, version: 1 } });
  }
  for (const agent of agents) {
    const edit = draft.edits[agent.id]; if (!edit) continue;
    const r = agent.revision;
    const body: RevisionBody = { version: (r?.version ?? 0) + 1 };
    const fields: string[] = [];
    if (edit.name !== undefined && edit.name.trim() && edit.name !== (r?.display_name ?? agent.display_name)) { body.display_name = edit.name.trim(); fields.push("名前"); }
    if (edit.texts && edit.textBase && (!r || edit.textRevision === r.id)) for (const field of TEXT_FIELDS) {
      const value = edit.texts[field];
      if (value === undefined || value === edit.textBase[field]) continue;
      assertNoRedaction({ [field]: value }, agent.display_name);
      body[field] = value; fields.push(TEXT_LABELS[field]);
    }
    if (edit.modelOverrides && !sameJson(edit.modelOverrides, r?.model_overrides)) { body.model_overrides = edit.modelOverrides; fields.push("モデル"); }
    if (edit.toolIds && !sameJson(edit.toolIds, r?.tool_ids)) { body.tool_ids = edit.toolIds; fields.push("道具"); }
    if (edit.delegate && !sameJson(edit.delegate, r?.delegate_policy)) { body.delegate_policy = edit.delegate; fields.push("依頼できる相手"); }
    if (fields.length) steps.push({ kind: "revision", agentId: agent.id, name: body.display_name ?? r?.display_name ?? agent.display_name, body, fields });
  }
  for (const agent of agents) {
    const to = draft.edits[agent.id]?.state;
    if (to && to !== agent.state) steps.push({ kind: "state", agentId: agent.id, name: agent.display_name, from: agent.state, to });
  }
  for (const team of draft.teams) { const previous = savedTeams.find(item => item.id === team.id); if (!previous) steps.push({ kind: "team-create", team }); else if (!sameJson(previous, team)) steps.push({ kind: "team-patch", team: { ...team, updated_at: previous.updated_at } }); }
  for (const team of savedTeams) if (!draft.teams.some(item => item.id === team.id)) steps.push({ kind: "team-delete", team });
  return steps;
}
function assertNoRedaction(texts: Partial<Record<TextField, string>>, name: string) {
  for (const field of TEXT_FIELDS) if (texts[field]?.includes(REDACTION_MARKER)) throw new RedactedTextError(`${name} の${TEXT_LABELS[field]}に伏せ字（${REDACTION_MARKER}）が入っています。編集の面で本文を読み込み直してください。`);
}
/** Temporary ids of new Agents in a delegate list become the real ids once those Agents exist. */
export function resolveTempIds(policy: AgentDelegatePolicy | undefined, ids: Map<string, string>): AgentDelegatePolicy | undefined {
  if (!policy || policy.agents === "any_owned") return policy;
  return { ...policy, agents: policy.agents.flatMap(id => isNewId(id) ? (ids.has(id) ? [ids.get(id)!] : []) : [id]) };
}
export function draftIsEmpty(agents: GraphAgent[], draft: GraphDraft, savedTeams: MapTeam[]): boolean {
  return describeChanges(agents, draft, savedTeams).length === 0;
}
