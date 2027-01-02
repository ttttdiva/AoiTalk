/**
 * Mobile 組織図（Operations → Agent）の純粋なデータ構築・判定ロジック。
 *
 * - 窓口（AoiDots）→ 直属（秘書・司書・指揮）→ 指揮の配下のチーム（リーダー → メンバー）→ 共有の役割 → チーム未所属
 * - 直属判定は backend の `manager_agent_id` を優先し、未返却時は設計書 3.4 の slug でフォールバックする。
 * - 自動グループ（slug 接頭辞による分類）は作らない。未所属は単一トレイへ集約する。
 * - 内部 ID（UUID / slug）は画面表示用の文字列に混ぜない。
 */

import type {
  AgentDelegatePolicy,
  AgentModelOverrides,
  AgentRecord,
  AgentRevision,
  AgentTeam,
  ModelCatalog,
  ModelRoute,
  OrgSettingsResponse,
  RevisionPatchInput,
  TeamMember,
  TeamPatchInput,
  TeamRole,
} from '../../lib/agents-api';

export const REDACTION_MARKER = '[REDACTED]';

const COMMANDER_SLUG = 'mediaops-media-director';
const SECRETARY_SLUGS = new Set(['ops-task-recorder', 'ops-secretary']);
const LIBRARIAN_SLUG = 'ops-librarian';

const TEAM_COLORS = [
  '#0f766e',
  '#1d4ed8',
  '#0369a1',
  '#b45309',
  '#c2410c',
  '#0e7490',
  '#7c3aed',
  '#4d7c0f',
  '#be185d',
];

const STANDARD_TEAM_COLORS = new Map<string, string>([
  ['development', '#0f766e'],
  ['writing', '#1d4ed8'],
  ['writing_research', '#1d4ed8'],
  ['research', '#0369a1'],
  ['image', '#b45309'],
  ['media', '#b45309'],
  ['video', '#c2410c'],
  ['operations', '#0e7490'],
  ['crowdworks', '#7c3aed'],
  ['sns', '#4d7c0f'],
  ['adult', '#be185d'],
]);

export type DirectRole = 'secretary' | 'librarian' | 'staff' | 'commander';

const DIRECT_ROLE_ORDER: Record<DirectRole, number> = {
  secretary: 0,
  librarian: 1,
  staff: 2,
  commander: 3,
};

const ROLE_RANK: Record<TeamRole, number> = {
  leader: 0,
  worker: 1,
  reviewer: 2,
  verifier: 3,
};

export type OrgAgent = AgentRecord & {
  revision: AgentRevision | null;
};

export type DelegateMode =
  | { kind: 'list'; agents: string[]; hasTool: boolean }
  | { kind: 'any'; hasTool: boolean }
  | { kind: 'legacy' }
  | { kind: 'none' };

export type DelegateScope = 'lock' | 'any' | 'legacy' | 'list' | 'none';

export type ChatRouteList = {
  routes: ModelRoute[];
  primaryCount: number;
};

export type OrgOwnerOption = {
  id: string;
  name: string;
  isMine: boolean;
  count: number;
};

export type BuildOrgTreeOptions = {
  ownerId?: string | null;
  isMine?: boolean;
  catalog?: ModelCatalog | null;
  specialtyTeamCount?: number | null;
  supervisorPreview?: ModelRoute | null;
};

export type FormatModelOptions = {
  roles?: TeamMember[];
  catalog?: ModelCatalog | null;
  globalRoute?: ModelRoute | null;
  specialtyTeamCount?: number | null;
  supervisorPreview?: ModelRoute | null;
};

export type FormattedModelInfo = {
  label: string;
  more: string | null;
  tone: 'default' | 'auto' | 'nsfw';
  own: boolean;
};

export type OrgNode = {
  id: string;
  name: string;
  state: string;
  owner: string;
  isDefault: boolean;
  slug: string;
  summary: string;
  roleLabel: string;
  badgeTone: 'front' | 'staff' | 'commander' | 'leader' | 'review' | 'verify' | 'neutral';
  directRole: DirectRole | null;
  modelLabel: string;
  modelMore: string | null;
  modelTone: 'default' | 'auto' | 'nsfw';
  modelOwn: boolean;
  concurrencyLabel: string | null;
  delegateMode: DelegateMode;
  delegateScope: DelegateScope;
  delegateTargetIds: string[];
  delegateCount: number;
  teamIds: string[];
  teamRoles: TeamMember[];
  sharedTeamCount: number;
  characterName: string | null;
  agent: OrgAgent;
};

export type OrgTeamNode = {
  id: string;
  key: string | null;
  name: string;
  description: string | null;
  color: string;
  updatedAt: string;
  sortOrder: number;
  leader: OrgNode | null;
  members: OrgNode[];
  sharedReferences: OrgNode[];
  totalCount: number;
  raw: AgentTeam;
};

export type OrgTree = {
  frontDesk: OrgNode | null;
  directStaff: OrgNode[];
  commanderId: string | null;
  teams: OrgTeamNode[];
  sharedRoles: OrgNode[];
  unassigned: OrgNode[];
  inactive: OrgNode[];
  nodesById: Record<string, OrgNode>;
};

export function teamColor(id: string, key?: string | null): string {
  const standard = key ? STANDARD_TEAM_COLORS.get(key) : undefined;
  if (standard) return standard;
  let hash = 2166136261;
  for (const char of id) {
    hash = Math.imul(hash ^ char.charCodeAt(0), 16777619);
  }
  return TEAM_COLORS[(hash >>> 0) % TEAM_COLORS.length];
}

export function cleanSummary(value: string | null | undefined): string {
  return (value ?? '').replaceAll(REDACTION_MARKER, '').replace(/\s+/g, ' ').trim();
}

export function stateLabel(state: string): string {
  switch (state) {
    case 'active':
      return '有効';
    case 'paused':
      return '一時停止';
    case 'draft':
      return '下書き';
    case 'retired':
      return '退職';
    default:
      return '確認中';
  }
}

export function teamRoleLabel(role: TeamRole): string {
  switch (role) {
    case 'leader':
      return 'リーダー';
    case 'worker':
      return '作業';
    case 'reviewer':
      return 'レビュー';
    case 'verifier':
      return '検証';
  }
}

export function directRoleLabel(role: DirectRole): string {
  switch (role) {
    case 'commander':
      return '直属・統括';
    case 'secretary':
    case 'librarian':
    case 'staff':
      return '直属';
  }
}

function getManagerAgentId(agent: AgentRecord): string | null {
  const top = agent.manager_agent_id;
  if (typeof top === 'string' && top.trim()) return top.trim();
  const nested = agent.organization_profile?.manager_agent_id;
  if (typeof nested === 'string' && nested.trim()) return nested.trim();
  return null;
}

function getJobTitle(agent: AgentRecord): string | null {
  const top = agent.job_title;
  if (typeof top === 'string' && top.trim()) return top.trim();
  const nested = agent.organization_profile?.job_title;
  if (typeof nested === 'string' && nested.trim()) return nested.trim();
  return null;
}

/**
 * 窓口（AoiDots）の直属スタッフの役割を判定する。
 *
 * - backend が `manager_agent_id` を返す場合はそれを最優先する。
 * - `manager_agent_id` が無い場合のみ、設計書 3.4 の既知 slug
 *   （ops-task-recorder / ops-secretary / ops-librarian / mediaops-media-director）で判定する。
 */
export function directRoleOf(
  agent: Pick<AgentRecord, 'slug' | 'manager_agent_id' | 'job_title' | 'organization_profile'>,
  entryId: string | null,
): DirectRole | null {
  const slug = (agent.slug ?? '').trim();
  const managerId = getManagerAgentId(agent as AgentRecord);
  const jobTitle = getJobTitle(agent as AgentRecord);

  if (managerId) {
    if (entryId && managerId === entryId) {
      if (slug === COMMANDER_SLUG || ['統括', '指揮'].includes(jobTitle ?? '')) return 'commander';
      if (SECRETARY_SLUGS.has(slug) || jobTitle === '秘書') return 'secretary';
      if (slug === LIBRARIAN_SLUG || jobTitle === '司書') return 'librarian';
      return 'staff';
    }
    return null;
  }

  if (slug === COMMANDER_SLUG) return 'commander';
  if (SECRETARY_SLUGS.has(slug)) return 'secretary';
  if (slug === LIBRARIAN_SLUG) return 'librarian';
  return null;
}

export function delegateModeOf(revision: AgentRevision | null): DelegateMode {
  if (!revision) return { kind: 'none' };
  const legacy =
    revision.model_overrides == null &&
    revision.tool_ids == null &&
    revision.delegate_policy == null;
  if (legacy) return { kind: 'legacy' };
  if (!revision.tool_ids || !revision.delegate_policy) return { kind: 'none' };
  const hasTool = revision.tool_ids.some((id) => id.trim().toLowerCase() === 'delegate');
  const agents = revision.delegate_policy.agents;
  if (agents === 'any_owned') return { kind: 'any', hasTool };
  if (Array.isArray(agents)) {
    return {
      kind: 'list',
      agents: agents.filter((id): id is string => typeof id === 'string' && id.trim().length > 0),
      hasTool,
    };
  }
  return { kind: 'none' };
}

const EFFORT_LABELS: Record<string, string> = {
  none: 'none',
  minimal: 'minimal',
  low: 'low',
  medium: 'medium',
  high: 'high',
  xhigh: 'xhigh',
  max: 'max',
  ultra: 'ultra',
  fast: 'Fast',
  thinking: 'Thinking',
  always: 'Always',
};

export function effortLabel(value: string): string {
  return EFFORT_LABELS[value] ?? value;
}

export function ownerIdOf(agent: Pick<AgentRecord, 'created_by' | 'created_by_user_id'>): string {
  const raw = agent.created_by?.trim() || agent.created_by_user_id || '';
  return typeof raw === 'string' ? raw.trim() : String(raw ?? '').trim();
}

export function buildOwnerOptions(
  agents: OrgAgent[],
  meId: string | null | undefined,
  users: Record<string, string> = {},
  meFallbackName?: string | null,
): OrgOwnerOption[] {
  const live = agents.filter((agent) => agent.state !== 'retired');
  const counts = new Map<string, number>();
  for (const agent of live) {
    const id = ownerIdOf(agent);
    counts.set(id, (counts.get(id) ?? 0) + 1);
  }
  const cleanMeId = typeof meId === 'string' ? meId.trim() : '';
  const ids = [...counts.keys()].sort((a, b) => {
    if (cleanMeId && a === cleanMeId && b !== cleanMeId) return -1;
    if (cleanMeId && b === cleanMeId && a !== cleanMeId) return 1;
    const aName = (users[a] ?? '').trim();
    const bName = (users[b] ?? '').trim();
    return aName.localeCompare(bName, 'ja') || a.localeCompare(b);
  });

  return ids.map((id) => {
    const isMine = Boolean(cleanMeId) && id === cleanMeId;
    const resolvedName = (users[id] ?? (isMine ? meFallbackName ?? '' : '')).trim();
    const name = isMine
      ? resolvedName
        ? `自分（${resolvedName}）`
        : '自分'
      : resolvedName || '持ち主';
    return {
      id,
      name,
      isMine,
      count: counts.get(id) ?? 0,
    };
  });
}

export function resolveSelectedOwnerId(
  selectedOwnerId: string | null,
  meId: string | null | undefined,
  owners: OrgOwnerOption[],
): string {
  const cleanMeId = typeof meId === 'string' ? meId.trim() : '';
  if (!cleanMeId) return '';
  if (selectedOwnerId && owners.some((item) => item.id === selectedOwnerId)) {
    return selectedOwnerId;
  }
  return cleanMeId;
}

function specialtyTeamOf(overrides: AgentModelOverrides | null | undefined): string | null {
  const raw = overrides as Record<string, unknown> | null | undefined;
  const value = raw?.specialty_team;
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

function clampCount(count: unknown, length: number): number {
  return Math.max(
    1,
    Math.min(length, typeof count === 'number' && Number.isInteger(count) ? count : 1),
  );
}

function routeList(routes: ModelRoute[] | null | undefined, count: unknown): ChatRouteList | null {
  return routes?.length ? { routes, primaryCount: clampCount(count, routes.length) } : null;
}

/** Web 版 agent-graph-model.ts の ownChatRoutes と同じ読み方。 */
export function ownChatRoutes(overrides: AgentModelOverrides | null | undefined): ChatRouteList | null {
  return routeList(overrides?.chat?.routes, overrides?.chat?.primary_count);
}

/** Web 版 agent-graph-model.ts の roleRoutes と同じ読み方（レビュー・検証の review 経路）。 */
export function roleRoutes(
  agent: Pick<OrgAgent, 'is_default_chat_agent' | 'revision'>,
  roles: TeamMember[],
): ChatRouteList | null {
  const overrides = agent.revision?.model_overrides;
  if (agent.is_default_chat_agent || specialtyTeamOf(overrides) || overrides?.difficulty_routing !== false) {
    return null;
  }
  const primaryRole = [...roles].sort((a, b) => ROLE_RANK[a.role] - ROLE_RANK[b.role])[0]?.role;
  if (primaryRole !== 'reviewer' && primaryRole !== 'verifier') return null;
  const review = overrides.review;
  return routeList(review?.routes, review?.primary_count);
}

/** Web 版 agent-graph-model.ts の chatRouteMore と同じ表記（「＋2 ／ 予備 1」等）。 */
export function chatRouteMore(list: ChatRouteList | null): string | null {
  if (!list) return null;
  const rest = list.primaryCount - 1;
  const backup = list.routes.length - list.primaryCount;
  const parts = [rest > 0 ? `＋${rest}` : '', backup > 0 ? `予備 ${backup}` : ''].filter(Boolean);
  return parts.length ? parts.join(' ／ ') : null;
}

/** Web 版 agent-graph-model.ts の globalChatRoute と同じ読み方。 */
export function globalChatRoute(revisions: (AgentRevision | null | undefined)[]): ModelRoute | null {
  for (const revision of revisions) {
    const chat = revision?.effective_model_routes?.chat;
    if (chat?.source === 'global' && chat.route) return chat.route;
  }
  return null;
}

/** Web 版 specialtyMembers と同じく、成人向けチームの担当数を数える。 */
export function specialtyTeamMemberCount(
  settings: OrgSettingsResponse | null | undefined,
  id = 'nsfw',
): number | null {
  const specialty = settings?.settings?.job_team?.specialty_teams?.[id];
  if (!specialty || !Array.isArray(specialty.members)) return null;
  const members = specialty.members.filter((item) => item !== 'deepinfra');
  return members.length + (specialty.paid_fallback ? 1 : 0);
}

export function formatRouteLabel(
  route: ModelRoute | null | undefined,
  catalog?: ModelCatalog | null,
): string | null {
  if (!route) return null;
  if (route.kind === 'pool') return route.pool_id ? `共有枠 ${route.pool_id}` : '共有枠';
  const provider = catalog?.providers?.find((item) => item.id === route.provider);
  const name = provider?.models?.find((item) => item.id === route.model)?.label || route.model;
  const effort = route.effort ? effortLabel(route.effort) : null;
  const paid = route.billing === 'paid' ? ' · 従量課金' : '';
  return `${name}${effort ? ` ${effort}` : ''}${paid}`;
}

/**
 * Web 版 AgentGraphView の modelChip / modelSource / roleRoutes と同じ情報源・組み立て方で
 * カードのモデル表示を作る。
 */
export function formatModelInfo(
  agent: OrgAgent,
  options: FormatModelOptions = {},
): FormattedModelInfo {
  const rev = agent.revision;
  const roles = options.roles ?? [];
  const catalog = options.catalog ?? null;
  const globalRoute = options.globalRoute ?? null;
  const specialtyCount = options.specialtyTeamCount ?? null;

  const specialty = specialtyTeamOf(rev?.model_overrides);
  if (specialty) {
    if (specialty === 'nsfw' && specialtyCount != null) {
      return {
        label: `成人向けチーム（${specialtyCount} 担当）`,
        more: null,
        tone: 'nsfw',
        own: false,
      };
    }
    const effective = rev?.effective_model_routes?.chat;
    if (effective?.source === 'specialty_team' && effective.route) {
      return {
        label: formatRouteLabel(effective.route, catalog) ?? '成人向けチーム',
        more: null,
        tone: 'nsfw',
        own: false,
      };
    }
    return {
      label: specialty === 'nsfw' ? '成人向けチーム' : `専門チーム（${specialty}）`,
      more: null,
      tone: 'nsfw',
      own: false,
    };
  }

  if (agent.slug?.startsWith(COMMANDER_SLUG) && rev && !(rev.model_overrides == null && rev.tool_ids == null && rev.delegate_policy == null) && rev.model_overrides?.difficulty_routing !== false) {
    const candidate = formatRouteLabel(options.supervisorPreview, catalog);
    return { label: candidate ? `自動候補: ${candidate}` : '統括・自動選択', more: null, tone: 'auto', own: false };
  }

  const roleList = roleRoutes(agent, roles);
  if (roleList) {
    return {
      label: formatRouteLabel(roleList.routes[0], catalog) ?? '指定モデル',
      more: chatRouteMore(roleList),
      tone: 'default',
      own: true,
    };
  }

  const ownList = ownChatRoutes(rev?.model_overrides);
  if (ownList) {
    return {
      label: formatRouteLabel(ownList.routes[0], catalog) ?? '指定モデル',
      more: chatRouteMore(ownList),
      tone: 'default',
      own: true,
    };
  }

  const effective = rev?.effective_model_routes?.chat;
  const savedOwn = Boolean(rev?.model_overrides?.chat?.routes?.length);
  const route =
    effective && !savedOwn && (!specialty || effective.source === 'specialty_team')
      ? effective.route
      : globalRoute;
  const head = formatRouteLabel(route, catalog);
  if (head) {
    return {
      label: head,
      more: null,
      tone: 'auto',
      own: false,
    };
  }

  return { label: '全体の決まり', more: null, tone: 'auto', own: false };
}

export function formatConcurrencyLabel(revision: AgentRevision | null): string | null {
  const policy = revision?.concurrency_policy;
  if (!policy || typeof policy !== 'object') return null;
  const runs =
    typeof policy.max_parallel_runs === 'number' && policy.max_parallel_runs > 0
      ? policy.max_parallel_runs
      : null;
  const tasks =
    typeof policy.max_parallel_tasks === 'number' && policy.max_parallel_tasks > 0
      ? policy.max_parallel_tasks
      : null;
  if (runs && tasks && tasks !== runs) return `同時 ${runs}（上限 ${tasks}）`;
  if (runs) return `同時 ${runs}`;
  if (tasks) return `同時 ${tasks}`;
  return null;
}

function badgeToneForTeamRole(role: TeamRole): OrgNode['badgeTone'] {
  if (role === 'leader') return 'leader';
  if (role === 'reviewer') return 'review';
  if (role === 'verifier') return 'verify';
  return 'neutral';
}

export function buildOrgTree(
  agents: OrgAgent[],
  teams: AgentTeam[],
  options: BuildOrgTreeOptions = {},
): OrgTree {
  const filterOwner = typeof options.ownerId === 'string' ? options.ownerId.trim() : null;
  const liveAgents = agents.filter(
    (agent) => agent.state !== 'retired' && (filterOwner === null || ownerIdOf(agent) === filterOwner),
  );
  const byId = new Map(liveAgents.map((agent) => [agent.id, agent]));
  const effectiveTeams = options.isMine === false ? [] : teams;
  const activeTeams = [...effectiveTeams]
    .filter((team) => !team.archived_at)
    .sort((a, b) => a.sort_order - b.sort_order || a.name.localeCompare(b.name, 'ja'));
  const globalRoute = globalChatRoute(agents.map((agent) => agent.revision));

  // チームごとの利用回数を集計
  const teamUses = new Map<string, string[]>();
  const rolesByAgent = new Map<string, TeamMember[]>();
  for (const team of activeTeams) {
    for (const member of team.members) {
      if (!byId.has(member.agent_id)) continue;
      const list = teamUses.get(member.agent_id) ?? [];
      if (!list.includes(team.id)) list.push(team.id);
      teamUses.set(member.agent_id, list);

      const roles = rolesByAgent.get(member.agent_id) ?? [];
      roles.push(member);
      rolesByAgent.set(member.agent_id, roles);
    }
  }

  // 共有の役割（複数チームに参照される reviewer / verifier / 設計相談）
  const sharedIds = new Set<string>();
  for (const [agentId, usedTeamIds] of teamUses) {
    if (usedTeamIds.length <= 1) continue;
    const isSharedRole = activeTeams.some((team) =>
      team.members.some(
        (m) =>
          m.agent_id === agentId &&
          (m.role === 'reviewer' || m.role === 'verifier' || (m.role === 'worker' && ['設計担当', '設計相談'].includes(m.label ?? ''))),
      ),
    );
    if (isSharedRole) sharedIds.add(agentId);
  }

  // 窓口 Agent
  const frontDeskAgent = liveAgents.find((agent) => agent.is_default_chat_agent) ?? null;
  const entryId = frontDeskAgent?.id ?? null;

  const placed = new Set<string>();
  if (frontDeskAgent) placed.add(frontDeskAgent.id);

  // 直属スタッフ（秘書・司書・その他直属・指揮）
  const directPairs = liveAgents
    .filter((agent) => {
      if (placed.has(agent.id)) return false;
      if (agent.state !== 'active') return false;
      const role = directRoleOf(agent, entryId);
      if (!role) return false;
      if (role !== 'commander' && teamUses.has(agent.id)) return false;
      return true;
    })
    .map((agent) => ({ agent, role: directRoleOf(agent, entryId)! }))
    .sort(
      (a, b) =>
        DIRECT_ROLE_ORDER[a.role] - DIRECT_ROLE_ORDER[b.role] ||
        (a.agent.revision?.display_name ?? a.agent.display_name).localeCompare(
          b.agent.revision?.display_name ?? b.agent.display_name,
          'ja',
        ),
    );
  for (const item of directPairs) placed.add(item.agent.id);
  const directRoleMap = new Map(directPairs.map((item) => [item.agent.id, item.role]));
  const commanderId = directPairs.find((item) => item.role === 'commander')?.agent.id ?? null;

  // 停止中・下書き
  const inactiveAgents = liveAgents.filter((agent) => !placed.has(agent.id) && agent.state !== 'active');
  for (const agent of inactiveAgents) placed.add(agent.id);

  // 共有の役割
  const sharedAgents = liveAgents
    .filter((agent) => !placed.has(agent.id) && sharedIds.has(agent.id))
    .sort((a, b) => {
      const aRoles = rolesByAgent.get(a.id) ?? [];
      const bRoles = rolesByAgent.get(b.id) ?? [];
      const aRank = Math.min(...aRoles.map((r) => ROLE_RANK[r.role]), 9);
      const bRank = Math.min(...bRoles.map((r) => ROLE_RANK[r.role]), 9);
      return aRank - bRank || a.display_name.localeCompare(b.display_name, 'ja');
    });
  for (const agent of sharedAgents) placed.add(agent.id);

  // 全ノードを生成するヘルパー
  const makeNode = (
    agent: OrgAgent,
    overrides?: { roleLabel?: string; badgeTone?: OrgNode['badgeTone'] },
  ): OrgNode => {
    const rev = agent.revision;
    const displayName = (rev?.display_name ?? agent.display_name).trim() || '名称未設定';
    const summary =
      cleanSummary(rev?.responsibility_summary) ||
      cleanSummary(rev?.mission) ||
      cleanSummary(agent.organization_profile?.responsibility_summary) ||
      '役割の説明は未設定です';
    const directRole = directRoleMap.get(agent.id) ?? null;
    const usedTeamIds = teamUses.get(agent.id) ?? [];
    const roles = rolesByAgent.get(agent.id) ?? [];
    const model = formatModelInfo(agent, {
      roles,
      catalog: options.catalog ?? null,
      globalRoute,
      specialtyTeamCount: options.specialtyTeamCount ?? null,
      supervisorPreview: options.isMine === false ? null : options.supervisorPreview ?? null,
    });
    const mode = delegateModeOf(rev);
    const owner = ownerIdOf(agent);

    let delegateTargetIds: string[] = [];
    if (mode.kind === 'list') {
      delegateTargetIds = [...new Set(mode.agents)].filter(
        (targetId) => targetId !== agent.id && byId.has(targetId),
      );
    } else if (mode.kind === 'any' && mode.hasTool) {
      delegateTargetIds = liveAgents
        .filter((other) => other.id !== agent.id && other.state === 'active' && (!owner || ownerIdOf(other) === owner))
        .map((other) => other.id);
    } else if (mode.kind === 'legacy') {
      delegateTargetIds = liveAgents
        .filter((other) => other.id !== agent.id && other.state === 'active' && (!owner || ownerIdOf(other) === owner))
        .map((other) => other.id);
    }

    const delegateScope: DelegateScope =
      agent.is_default_chat_agent && mode.kind !== 'list'
        ? 'lock'
        : mode.kind === 'any'
          ? 'any'
          : mode.kind === 'legacy'
            ? 'legacy'
            : mode.kind === 'none'
              ? 'none'
              : 'list';

    const primaryRole = [...roles].sort((a, b) => ROLE_RANK[a.role] - ROLE_RANK[b.role])[0];

    let defaultRoleLabel = '未所属';
    let defaultBadgeTone: OrgNode['badgeTone'] = 'neutral';
    if (agent.is_default_chat_agent) {
      defaultRoleLabel = '窓口';
      defaultBadgeTone = 'front';
    } else if (directRole) {
      defaultRoleLabel = directRoleLabel(directRole);
      defaultBadgeTone = directRole === 'commander' ? 'commander' : 'staff';
    } else if (primaryRole) {
      defaultRoleLabel = teamRoleLabel(primaryRole.role);
      defaultBadgeTone = badgeToneForTeamRole(primaryRole.role);
    } else if (agent.state !== 'active') {
      defaultRoleLabel = stateLabel(agent.state);
      defaultBadgeTone = 'neutral';
    }

    return {
      id: agent.id,
      name: displayName,
      state: agent.state,
      owner,
      isDefault: Boolean(agent.is_default_chat_agent),
      slug: agent.slug ?? '',
      summary,
      roleLabel: overrides?.roleLabel ?? defaultRoleLabel,
      badgeTone: overrides?.badgeTone ?? defaultBadgeTone,
      directRole,
      modelLabel: model.label,
      modelMore: model.more,
      modelTone: model.tone,
      modelOwn: model.own,
      concurrencyLabel: formatConcurrencyLabel(rev),
      delegateMode: mode,
      delegateScope,
      delegateTargetIds,
      delegateCount: delegateTargetIds.length,
      teamIds: usedTeamIds,
      teamRoles: roles,
      sharedTeamCount: sharedIds.has(agent.id) ? usedTeamIds.length : 0,
      characterName: agent.character_name ?? null,
      agent,
    };
  };

  const nodesById: Record<string, OrgNode> = {};
  const registerNode = (node: OrgNode) => {
    nodesById[node.id] = node;
    return node;
  };

  const frontDesk = frontDeskAgent ? registerNode(makeNode(frontDeskAgent)) : null;
  const directStaff = directPairs.map(({ agent }) => registerNode(makeNode(agent)));
  const sharedRoles = sharedAgents.map((agent) => registerNode(makeNode(agent)));
  const inactive = inactiveAgents.map((agent) => registerNode(makeNode(agent)));

  // 各チームの構築
  const teamNodes: OrgTeamNode[] = activeTeams.map((team) => {
    const sortedMembers = [...team.members]
      .filter((m) => byId.has(m.agent_id))
      .sort((a, b) => ROLE_RANK[a.role] - ROLE_RANK[b.role] || a.sort_order - b.sort_order);

    const seenInTeam = new Set<string>();
    let leader: OrgNode | null = null;
    const members: OrgNode[] = [];
    const sharedReferences: OrgNode[] = [];

    for (const member of sortedMembers) {
      if (seenInTeam.has(member.agent_id)) continue;
      seenInTeam.add(member.agent_id);
      const agent = byId.get(member.agent_id);
      if (!agent) continue;

      if (sharedIds.has(agent.id)) {
        const refNode = nodesById[agent.id] ?? registerNode(makeNode(agent));
        sharedReferences.push(refNode);
        continue;
      }

      if (placed.has(agent.id)) {
        // 既に別チームや直属に置かれた Agent は参照として扱う
        const refNode = nodesById[agent.id] ?? registerNode(makeNode(agent));
        if (member.role === 'leader' && !leader) {
          leader = refNode;
        } else {
          sharedReferences.push(refNode);
        }
        continue;
      }

      placed.add(agent.id);
      const node = registerNode(
        makeNode(agent, {
          roleLabel: teamRoleLabel(member.role),
          badgeTone: badgeToneForTeamRole(member.role),
        }),
      );
      if (member.role === 'leader' && !leader) {
        leader = node;
      } else {
        members.push(node);
      }
    }

    const totalCount = (leader ? 1 : 0) + members.length + sharedReferences.length;
    return {
      id: team.id,
      key: team.key,
      name: team.name,
      description: team.description,
      color: teamColor(team.id, team.key),
      updatedAt: team.updated_at,
      sortOrder: team.sort_order,
      leader,
      members,
      sharedReferences,
      totalCount,
      raw: team,
    };
  });

  // 未所属（自動グループなし）
  const unassigned = liveAgents
    .filter((agent) => !placed.has(agent.id))
    .map((agent) =>
      registerNode(
        makeNode(agent, {
          roleLabel: '未所属',
          badgeTone: 'neutral',
        }),
      ),
    )
    .sort((a, b) => a.name.localeCompare(b.name, 'ja'));

  return {
    frontDesk,
    directStaff,
    commanderId,
    teams: teamNodes,
    sharedRoles,
    unassigned,
    inactive,
    nodesById,
  };
}

export function matchesQuery(node: OrgNode, rawQuery: string): boolean {
  const q = rawQuery.trim().toLowerCase();
  if (!q) return true;
  return (
    node.name.toLowerCase().includes(q) ||
    node.summary.toLowerCase().includes(q) ||
    node.roleLabel.toLowerCase().includes(q) ||
    node.modelLabel.toLowerCase().includes(q)
  );
}

export function filterOrgTree(tree: OrgTree, rawQuery: string): OrgTree {
  const q = rawQuery.trim().toLowerCase();
  if (!q) return tree;

  const frontDesk = tree.frontDesk && matchesQuery(tree.frontDesk, q) ? tree.frontDesk : null;
  const directStaff = tree.directStaff.filter((node) => matchesQuery(node, q));
  const sharedRoles = tree.sharedRoles.filter((node) => matchesQuery(node, q));
  const unassigned = tree.unassigned.filter((node) => matchesQuery(node, q));
  const inactive = tree.inactive.filter((node) => matchesQuery(node, q));
  const teams = tree.teams.filter((team) => {
    if (team.name.toLowerCase().includes(q)) return true;
    if (team.leader && matchesQuery(team.leader, q)) return true;
    if (team.members.some((m) => matchesQuery(m, q))) return true;
    if (team.sharedReferences.some((r) => matchesQuery(r, q))) return true;
    return false;
  });

  return {
    ...tree,
    frontDesk,
    directStaff,
    teams,
    sharedRoles,
    unassigned,
    inactive,
  };
}

/** 依頼先として選択可能な相手一覧を返す（自己・退職済み・窓口から非直属を除外）。 */
export function delegateCandidatesFor(source: OrgNode, tree: OrgTree): OrgNode[] {
  const all = Object.values(tree.nodesById);
  return all
    .filter((target) => {
      if (target.id === source.id) return false;
      if (target.state === 'retired') return false;
      if (source.owner && target.owner && source.owner !== target.owner) return false;
      if (source.isDefault && !target.directRole) return false;
      return true;
    })
    .sort((a, b) => {
      const aSelected = source.delegateTargetIds.includes(a.id) ? 0 : 1;
      const bSelected = source.delegateTargetIds.includes(b.id) ? 0 : 1;
      if (aSelected !== bSelected) return aSelected - bSelected;
      return a.name.localeCompare(b.name, 'ja');
    });
}

export type DelegatePatchResult =
  | { ok: true; body: RevisionPatchInput; nextTargets: string[]; message: string }
  | { ok: false; message: string };

/**
 * 依頼できる相手の追加・解除を行う新しい revision ペイロードを組み立てる。
 */
export function buildDelegateRevisionPatch(
  source: OrgNode,
  targetId: string,
  enable: boolean,
  tree: OrgTree,
  idempotencyKey: string,
): DelegatePatchResult {
  if (source.state === 'retired') {
    return { ok: false, message: '退職した Agent は変更できません。' };
  }
  const target = tree.nodesById[targetId];
  if (!target) {
    return { ok: false, message: '対象の Agent が見つかりません。' };
  }
  if (target.id === source.id) {
    return { ok: false, message: '自分自身には依頼できません。' };
  }
  if (target.state === 'retired') {
    return { ok: false, message: '退職した Agent には依頼できません。' };
  }
  if (source.isDefault && enable && !target.directRole) {
    return { ok: false, message: '窓口はチームへ直接依頼せず、直属（統括など）を挟みます。' };
  }

  const currentList =
    source.delegateMode.kind === 'list'
      ? [...source.delegateMode.agents]
      : [...source.delegateTargetIds];

  const nextTargets = enable
    ? [...new Set([...currentList, targetId])]
    : currentList.filter((id) => id !== targetId);

  const existingTools = source.agent.revision?.tool_ids ?? [];
  const nextTools = enable
    ? existingTools.some((t) => t.trim().toLowerCase() === 'delegate')
      ? [...existingTools]
      : [...existingTools, 'delegate']
    : [...existingTools];

  const version = (source.agent.revision?.version ?? 0) + 1;
  const delegatePolicy: AgentDelegatePolicy = { agents: nextTargets };

  const body: RevisionPatchInput = {
    version,
    ...(source.agent.revision ? {} : { display_name: source.name }),
    tool_ids: nextTools,
    delegate_policy: delegatePolicy,
    idempotency_key: idempotencyKey,
  };

  return {
    ok: true,
    body,
    nextTargets,
    message: enable
      ? `${target.name} への依頼を追加しました。`
      : `${target.name} への依頼を外しました。`,
  };
}

export type TeamPatchStep = {
  teamId: string;
  teamName: string;
  body: TeamPatchInput;
};

/**
 * チームへの出し入れに必要な `PATCH /api/agent-teams/{team_id}` の手順を組み立てる。
 *
 * - `targetTeamId === null`: 所属している全チームから外す（未所属へ）。
 * - `targetTeamId !== null`: 他チームから外し、指定チームへ `role` で所属させる。
 */
export function planTeamAssignment(
  agentId: string,
  targetTeamId: string | null,
  role: TeamRole,
  teams: AgentTeam[],
): TeamPatchStep[] {
  const activeTeams = teams.filter((team) => !team.archived_at);
  const steps: TeamPatchStep[] = [];

  for (const team of activeTeams) {
    const hasAgent = team.members.some((m) => m.agent_id === agentId);

    if (targetTeamId === null || team.id !== targetTeamId) {
      if (!hasAgent) continue;
      const nextMembers = team.members.filter((m) => m.agent_id !== agentId);
      steps.push({
        teamId: team.id,
        teamName: team.name,
        body: {
          expected_updated_at: team.updated_at,
          members: nextMembers,
        },
      });
      continue;
    }

    // 対象チームへ追加または役割変更
    const existing = team.members.find((m) => m.agent_id === agentId);
    if (existing && existing.role === role) continue;

    let nextMembers: TeamMember[];
    if (existing) {
      nextMembers = team.members.map((m) =>
        m.agent_id === agentId ? { ...m, role } : m,
      );
    } else {
      const nextOrder = team.members.reduce((max, m) => Math.max(max, m.sort_order + 1), 0);
      nextMembers = [
        ...team.members,
        { agent_id: agentId, role, label: null, sort_order: nextOrder },
      ];
    }
    steps.push({
      teamId: team.id,
      teamName: team.name,
      body: {
        expected_updated_at: team.updated_at,
        members: nextMembers,
      },
    });
  }

  return steps;
}
