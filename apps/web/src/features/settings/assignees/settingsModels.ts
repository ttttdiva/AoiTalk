import { api } from '../../../platform';
import { fundingLabel, jobScope, restrictedByRoute, scopeId, status,
  type Candidate, type CatalogModel, type JobScope, type Model, type Policy, type PurposeGroup, type PurposeRule, type Role, type Team } from '../selection';
import { type Schema } from '../../operations/domain';
import { createSaved, saveSetting, type Saved } from '../../operations/settingsStore';

export type Rule = Schema['ModelPriorityRuleResponse'];
export type { Team };
export type Models = Saved<Team>;

export const createModels = (on: () => boolean) => createSaved<Team>(() => on() ? '/api/settings?section=models' : undefined, async (url, signal) => {
  const team = (await api<{ settings?: { job_team?: Team } }>(url, { signal }))?.settings?.job_team;
  return team?.model_catalog && team.model_selection && Array.isArray(team.model_ledger) && Array.isArray(team.disabled_models) ? team : undefined;
});

/* ---- 役割 ---- */
export type RoleKey = 'desk' | 'design' | 'coding' | 'research' | 'worker' | 'review' | 'secretary' | 'librarian';
export const roleNames: Record<RoleKey, string> = {
  desk: '会話', design: '計画', coding: '実装', research: '調査', worker: '作業', review: '確認', secretary: '秘書', librarian: '司書',
};
export const roleKeys = Object.keys(roleNames) as RoleKey[];
export const isRole = (role: string): role is RoleKey => Object.hasOwn(roleNames, role);
export const roleTitle = (role: string) => isRole(role) ? roleNames[role] : role === 'aux' ? 'チャットの補助' : role;
/** 依頼の難しさで順位が変わる役割。仕事のチャットで担当に頼むもの全部。 */
export type Difficulty = 'standard' | 'light' | 'hard';
export const difficulties = [['standard', '標準'], ['light', '軽作業'], ['hard', '高難度']] as const satisfies readonly (readonly [Difficulty, string])[];
export const byDifficulty = (role: string) => ['coding', 'research', 'worker', 'review'].includes(role);

/* ---- 提供元 ---- */
const providers: Record<string, string> = {
  claude_code: 'Claude Code', codex: 'Codex', antigravity: 'Antigravity', muse: 'Muse', cue: 'Cue (Manus)', grok: 'Grok Build',
  grok_bot: 'Grok Bot', 'opencode-go': 'OpenCode Go', mistral_vibe: 'Mistral Vibe', claude_duet: 'Claude Duet', gpt_dots: 'GPT dots',
  gemini_web: 'Gemini Web', opencode_free: 'OpenCode Free', 'nvidia-nim': 'NVIDIA NIM', groq: 'Groq',
  cloudflare: 'Cloudflare Workers AI', pool: 'Gemini API（無料枠）', pickle: 'Pickle', sakana_web: 'Sakana Web', sakana_code: 'Sakana Code',
  kilo: 'Kilo Gateway', blockrun: 'BlockRun', ovh: 'OVHcloud', zai: 'Z.ai', 'vercel-gateway': 'Vercel AI Gateway',
  'vercel-credits': 'Vercel AI Gateway（付与枠）', cohere: 'Cohere', requesty: 'Requesty',
  openai: 'OpenAI API', openrouter: 'OpenRouter API', deepseek: 'DeepSeek API', kimi: 'Kimi API', mistral: 'Mistral API', gemini: 'Gemini API（従量課金）',
  hiapi: 'HiAPI', deepinfra: 'DeepInfra', anthropic: 'Anthropic API', local_llm: 'ローカル',
};
export const providerName = (id: string) => providers[id] ?? id;
const groups = ['定額プラン', '無料枠', '従量課金', 'ローカル'] as const;
type ProviderGroup = typeof groups[number];
const placed: Record<string, ProviderGroup> = {
  ...Object.fromEntries(['claude_code', 'codex', 'antigravity', 'muse', 'cue', 'grok', 'grok_bot', 'opencode-go', 'mistral_vibe', 'claude_duet', 'gpt_dots'].map(id => [id, '定額プラン'])),
  ...Object.fromEntries(['gemini_web', 'opencode_free', 'nvidia-nim', 'groq', 'cloudflare', 'pool', 'pickle', 'sakana_web', 'sakana_code', 'kilo', 'blockrun', 'ovh', 'zai',
    'vercel-gateway', 'vercel-credits', 'cohere', 'requesty'].map(id => [id, '無料枠'])),
  ...Object.fromEntries(['openai', 'openrouter', 'deepseek', 'kimi', 'mistral', 'gemini', 'hiapi', 'deepinfra', 'anthropic'].map(id => [id, '従量課金'])),
  local_llm: 'ローカル',
};
function groupOf(id: string, rows: Model[]): ProviderGroup {
  const known = placed[id];
  if (known) return known;
  const kind = rows.map(row => row.funding_class || row.cost_tier);
  if (kind.includes('local_gpu')) return 'ローカル';
  if (kind.some(tier => tier === 'subscription')) return '定額プラン';
  return kind.some(tier => tier.startsWith('free') || tier === 'promo_credit') ? '無料枠' : '従量課金';
}
export function providerGroups(team: Team) {
  const rows = new Map<string, Model[]>();
  for (const row of team.model_ledger) rows.set(row.executor, [...rows.get(row.executor) ?? [], row]);
  const order = Object.keys(providers);
  const rank = (id: string) => order.includes(id) ? order.indexOf(id) : order.length;
  return groups.map(name => ({ name, ids: [...rows].filter(([id, list]) => groupOf(id, list) === name).map(([id]) => id).sort((a, b) => rank(a) - rank(b) || a.localeCompare(b)) }))
    .filter(group => group.ids.length);
}
export function providerStatus(team: Team, id: string) {
  const provider = team.providers?.find(item => item.id === id), quota = provider?.quota;
  const pending = (at?: string | null) => at && Date.parse(at) > Date.now();
  if (pending(quota?.exhausted_until) || (quota?.used_ratio ?? 0) >= 1 && pending(quota?.resets_at)) return '枠切れ';
  if (quota?.recovery_pending) return 'クールタイム';
  return provider?.status_label ?? (provider?.available === false ? 'サーバーエラー' : provider?.available ? '接続可' : '未確認');
}
/** 右側に、有効・無効のほかの設定がある提供元。 */
export const hasDetail = (team: Team, id: string) => id === 'muse' || id === 'gpt_dots' || !!scopeGroup(team, id) || !!purposeGroup(team, id);
export const scopeGroup = (team: Team, id: string) => team.model_job_harness_scope_groups?.find(group => group.id === id);
export const purposeGroup = (team: Team, id: string) => team.purpose_allowance_groups?.find(group => group.executor === id);

/* ---- モデル ---- */
export interface Entry { id: string; model: CatalogModel; rows: Model[] }
const scoreOf = (entry: Entry) => shownScore(entry) ?? -1;
export const observed = (entry: Entry) => entry.rows.find(row => row.observed_model_id && row.score != null);
export const shownScore = (entry: Entry) => observed(entry)?.score ?? entry.model.score;
/** 使う経路が登録されているモデルだけを、スコアの高い順に並べる。 */
export function entries(team: Team): Entry[] {
  const rows = new Map<string, Model[]>();
  for (const row of team.model_ledger) rows.set(row.model_id, [...rows.get(row.model_id) ?? [], row]);
  return Object.entries(team.model_catalog).flatMap(([id, model]) => rows.has(id) ? [{ id, model, rows: rows.get(id)! }] : [])
    .sort((a, b) => scoreOf(b) - scoreOf(a) || labelOf(a).localeCompare(labelOf(b), 'ja'));
}
export const labelOf = (entry: Pick<Entry, 'id' | 'model'>) => entry.model.label || entry.id;
export const modelLabel = (team: Team, id: string) => team.model_catalog[id]?.label || id;
export const routeDetail = (row: Model) => [providerName(row.executor), fundingLabel(row), row.route.effort].filter(Boolean).join(' · ');
/** 同じ提供元に同じモデルの経路が複数ある時だけ、区別する語を足す。 */
export function routeName(row: Model, rows: readonly Model[]) {
  const same = rows.filter(other => other.executor === row.executor);
  if (same.length < 2) return providerName(row.executor);
  const effort = row.route.effort && new Set(same.map(other => other.route.effort)).size === same.length ? row.route.effort : '';
  const funding = new Set(same.map(other => fundingLabel(other))).size === same.length ? fundingLabel(row) : '';
  if (effort || funding) return providerName(row.executor) + '（' + (effort || funding) + '）';
  // 名前の末尾の括弧だけが違う経路は、その部分だけを見せる
  const tail = (label: string) => /[（(]([^（）()]+)[）)]\s*$/.exec(label)?.[1] ?? '';
  const tails = same.map(other => tail(other.label));
  const own = new Set(tails).size === same.length ? tail(row.label) : row.label;
  return own ? providerName(row.executor) + '（' + own + '）' : providerName(row.executor);
}
const routeStates: Record<string, string> = {
  server_error: 'サーバーエラー', cooldown: 'クールタイム',
  quota_exhausted: '枠切れ', provider_authentication_required: '未ログイン', free_cloud_key_not_configured: 'キーなし',
  metered_billing_disabled: '課金未許可', balance_unknown: '残高を確認できない', api_billing_policy: '課金条件外', gemini_free_unavailable: '無料枠を利用不可',
};
export function routeText(team: Team, paused: readonly string[], row: Model, rows: Model[]) {
  const state = Object.values(team.auto_routes ?? {}).map(levels =>
    routeStates[levels.standard?.find(item => item.ledger_id === row.id)?.exclusion ?? '']).find(Boolean);
  const credit = row.credit_allowance_status;
  return routeName(row, rows) + ' · ' + (paused.includes(row.executor) ? '経路が無効' :
    row.status_label || (credit?.open === false ? (credit.reason_label || 'クレジット停止中') : state || providerStatus(team, row.executor)));
}
export function concurrency(entry: Entry) {
  const limits = entry.rows.map(row => (row as Model & { concurrency_limit?: number | null }).concurrency_limit);
  if (!limits.length) return '—';
  return limits.some(limit => limit == null) ? '制限なし' : String(limits.reduce<number>((sum, limit) => sum + (limit ?? 0), 0));
}

const words: Record<string, string> = {
  server_error: 'サーバーエラー', cooldown: 'クールタイム',
  role_banned: '禁止', model_disabled: 'モデルが無効', harness_paused: '経路が無効', local_cards_only: '担当「ローカル」の時だけ',
  job_model_reserved: '温存', job_harness_reserved: '提供元を温存', quota_exhausted: '枠切れ', concurrency_limit: '同時実行の上限',
  duplicate_effort: '同じ経路と重複', harness_unavailable: 'サーバーエラー',
  route_unconfigured: '接続の設定がありません', effort_unavailable: '推論強度が使えません', metered_billing_disabled: '課金の許可がありません', balance_unknown: '残高を確認できません',
  api_billing_policy: '課金の条件に合いません', purpose_requires_neon: 'この役割はNeonのみ', purpose_requires_helium: 'この役割はHeliumのみ',
  purpose_unclassified: '難易度が未定', purpose_desk_speed: '会話の最低速度に届きません', purpose_desk_speed_unmeasured: '会話の速度が未測定',
  purpose_desk_quality: '会話の最低スコアに届きません', free_cloud_disabled_by_owner: '経路が無効', below_minimum: 'スコア不足', role_reserved: '予備',
  conversation_tools_unavailable: 'AoiTalkの道具を使えないので、自動では選びません',
};
export const exclusionText = (row: Candidate) => row.exclusion ? words[row.exclusion] ?? status(row) : '';
const chosen: Record<string, string> = {
  temporary: '期間限定で優先', surplus: '期限の近い枠を優先', explicit: '固定', automatic: 'スコア順', sparing: '軽いモデルを優先', easy_free: '無料枠を優先',
  reserve: '予備', desk_free: '無料の予備',
};
export interface Ranked { id: string; row: Candidate; why: string; movable: boolean }
/** 保存済みの設定で、その役割が実際に試す順。同じモデルの経路は1つにまとめる。 */
export function ranking(team: Team, role: string, level: Difficulty = 'standard') {
  const rows = team.auto_routes?.[role]?.[level] ?? [];
  const source = new Map(team.model_ledger.map(row => [row.id, row.model_id]));
  const use = new Map<string, Ranked>(), out = new Map<string, string>();
  for (const pass of [false, true]) for (const row of rows) {
    const id = source.get(row.ledger_id) ?? row.model_id;
    if (row.exclusion || !!row.alternative !== pass || use.has(id)) continue;
    const reason = row.selection_reason ?? (row.route_stage === 'reserve' ? 'reserve' : 'automatic');
    use.set(id, { id, row, why: row.alternative ? '同じ枠の代替' : chosen[reason] ?? 'スコア順',
      movable: ['explicit', 'automatic', 'sparing', 'easy_free'].includes(reason) });
  }
  const at = new Map(rows.map((row, i) => [row, i]));
  for (const row of rows) {
    const id = source.get(row.ledger_id) ?? row.model_id;
    if (use.has(id) || !row.exclusion) continue;
    const text = exclusionText(row);
    if (!out.has(id) || row.exclusion === 'job_model_reserved') out.set(id, text);
  }
  const rule = team.model_selection.roles[role];
  for (const [id, reason] of out) {
    const saved = rule?.banned.includes(id) ? '禁止' : rule?.reserve.includes(id) ? '予備' : '';
    if (saved && saved !== reason) out.set(id, reason + ' · ' + saved);
  }
  return { use: [...use.values()].sort((a, b) => at.get(a.row)! - at.get(b.row)!),
    out: [...out].map(([id, why]) => ({ id, why })).filter(item => team.model_catalog[item.id]).sort((a, b) =>
      (team.model_catalog[b.id]?.score ?? -1) - (team.model_catalog[a.id]?.score ?? -1)) };
}
/** 今すぐ使えるか。使えない時は、使えるようになる見込みが一番近い理由を返す。 */
export function availability(team: Team, entry: Entry, clock: (at: string) => string): { text: string; ok: boolean } {
  const ids = new Set(entry.rows.map(row => row.id));
  const rows = Object.entries(team.auto_routes ?? {})
    .flatMap(([, levels]) => (levels.standard ?? []).filter(row => ids.has(row.ledger_id)));
  if (team.disabled_models.includes(entry.id)) return { text: 'モデルが無効', ok: false };
  const blocked = new Map(entry.rows.filter(row => row.status_label).map(row => [row.id, row.status_label]));
  if (rows.some(row => !row.exclusion && !blocked.has(row.ledger_id))) return { text: '利用可', ok: true };
  const state = blocked.values().next().value;
  if (state) return { text: state, ok: false };
  const quota = rows.filter(row => row.exclusion === 'quota_exhausted');
  if (quota.length) {
    const reset = quota.map(row => row.resets_at).filter((at): at is string => !!at && Date.parse(at) > Date.now()).sort()[0];
    return { text: reset ? clock(reset) + 'に回復' : '枠切れ', ok: false };
  }
  const reasons = rows.filter(row => row.exclusion && !['role_banned', 'job_model_reserved', 'job_harness_reserved', 'model_disabled'].includes(row.exclusion));
  const first = reasons[0] ?? rows[0];
  return { text: first ? exclusionText(first) : '未確認', ok: false };
}

/* ---- 選出の設定 ---- */
export const savePolicy = (models: Models, edit: (policy: Policy, team: Team) => Policy) => models.change(
  team => ({ ...team, model_selection: edit(team.model_selection, team) }),
  async (base, next) => { await saveSetting('agent_jobs.model_selection', { settings: next.model_selection, expected: base.model_selection }); }, undefined, { label: '担当の選び方', display: '新しい条件' });

export const editRole = (policy: Policy, role: string, patch: Partial<Role>): Policy =>
  ({ ...policy, roles: { ...policy.roles, [role]: { ...policy.roles[role]!, ...patch } } });
const without = (order: readonly string[][], id: string) => order.map(group => group.filter(item => item !== id)).filter(group => group.length);
/** 隣と入れ替える。順位を持たない行は、動かした位置までを今の並びのまま固定する。今は使えないモデルの順位も残す。 */
export function moved(order: readonly string[][], shown: readonly string[], id: string, step: -1 | 1): string[][] {
  const index = shown.indexOf(id), neighbour = shown[index + step];
  if (index < 0 || !neighbour) return order.map(group => [...group]);
  const list = order.map(group => [...group]);
  const fixed = new Set(list.flat());
  for (const item of shown.slice(0, Math.max(index, index + step) + 1)) if (!fixed.has(item)) list.push([item]);
  const rest = without(list, id);
  const at = rest.findIndex(group => group.includes(neighbour));
  const place = (item: string) => shown.indexOf(item), limit = place(neighbour);
  const before = rest[at]!.filter(item => step < 0 ? place(item) < limit : place(item) <= limit);
  const after = rest[at]!.filter(item => !before.includes(item));
  return [...rest.slice(0, at), ...[before, [id], after].filter(group => group.length), ...rest.slice(at + 1)];
}
/** Move across several visible ranks with a single saved policy; unavailable ranks stay intact. */
export function moveTo(policy: Policy, team: Team, role: string, level: Difficulty, id: string, target: string): Policy {
  const shown = ranking(team, role, level).use;
  const from = shown.findIndex(row => row.id === id), to = shown.findIndex(row => row.id === target);
  if (from < 0 || to < 0 || from === to || !shown.slice(Math.min(from,to), Math.max(from,to)+1).every(row => row.movable)) return policy;
  const ids = shown.filter(row => row.movable).map(row => row.id);
  let order = policy.role_order[role] ?? [];
  const dest = ids.indexOf(target), step: -1 | 1 = ids.indexOf(id) < dest ? 1 : -1;
  for (let index = ids.indexOf(id); index !== dest; index += step) {
    order = moved(order, ids, id, step);
    [ids[index], ids[index + step]] = [ids[index + step]!, ids[index]!];
  }
  return { ...policy, role_order: { ...policy.role_order, [role]: order } };
}
export const kept = (policy: Policy, id: string) => jobScope(policy, id) === 'lead_only';
const scope = (on: boolean): JobScope => on ? 'lead_only' : 'all_jobs';
export const keepModel = (policy: Policy, id: string, on: boolean): Policy =>
  ({ ...policy, job_model_scope: { ...policy.job_model_scope, [scopeId(id)]: scope(on) } });
export const keepProvider = (policy: Policy, id: string, on: boolean): Policy =>
  ({ ...policy, job_harness_scope: { ...policy.job_harness_scope, [id]: scope(on) } });
export const purposeRule = (policy: Policy, group: PurposeGroup): PurposeRule =>
  policy.purpose_allowance_policy?.[group.id] ?? { mode: 'legacy', desk_min_tps: group.desk_min_tps_default };
export const setPurpose = (policy: Policy, group: PurposeGroup, patch: Partial<PurposeRule>): Policy =>
  ({ ...policy, purpose_allowance_policy: { ...policy.purpose_allowance_policy, [group.id]: { ...purposeRule(policy, group), ...patch } } });
export function setEffort(policy: Policy, role: string, id: string, effort: string): Policy {
  const efforts = { ...policy.roles[role]!.efforts };
  if (effort) efforts[id] = effort; else delete efforts[id];
  return editRole(policy, role, { efforts });
}
export const effortsOf = (policy: Policy, role: string, entry: Entry) => [...new Set([policy.roles[role]?.efforts[entry.id],
  ...entry.rows.flatMap(row => [row.route.effort, ...row.priority_effort_options ?? []])].filter((effort): effort is string => !!effort))];

export const saveCatalog = (models: Models, id: string, patch: Partial<CatalogModel>, done?: () => void) => models.change(
  team => ({ ...team, model_catalog: { ...team.model_catalog, [id]: { ...team.model_catalog[id]!, ...patch } } }),
  async (base, next) => { await saveSetting('agent_jobs.model_catalog', { settings: next.model_catalog, expected: base.model_catalog }); }, done,
  { label: id + 'のスコア', display: String(patch.score ?? '未設定') });

export const enableModel = (models: Models, id: string, enabled: boolean, done: () => void) => models.change(
  team => ({ ...team, disabled_models: enabled ? team.disabled_models.filter(item => item !== id) : [...new Set([...team.disabled_models, id])] }),
  async (base, next) => {
    await saveSetting('agent_jobs.team', { disabled_models: next.disabled_models, expected_disabled_models: base.disabled_models });
  }, done, { label: id, display: enabled ? '有効' : '無効' });

/** 期間限定の優先を付けられる経路。禁止や温存で使えない組み合わせは、選択肢に出さない。 */
export function prioritisable(team: Team, role: string) {
  const policy = team.model_selection, banned = policy.roles[role]?.banned ?? [];
  return team.model_ledger.filter(row =>
    !restrictedByRoute(policy, role, row, team.model_job_harness_scope_groups) &&
    !banned.includes(row.model_id));
}
