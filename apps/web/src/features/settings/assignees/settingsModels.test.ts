import { expect, test } from 'vitest';

import type { Policy } from '../selection';
import { deadline } from './settingsRules';
import {
  availability, byDifficulty, concurrency, editRole, entries, hasDetail, keepModel, kept, moveTo, moved, prioritisable, providerGroups, providerName, providerStatus, ranking, routeName, routeText, setEffort, setPurpose, shownScore, type Team,
} from './settingsModels';
import { localAt, zoned } from './schedule';

const route = (id: string, model_id: string, executor: string, more: object = {}) => ({ id, model_id, executor, label: id, route: { provider: executor }, cost_tier: 'subscription', ...more });
const rule = { minimum: 80, efforts: { opus: 'high' }, banned: ['banned'], reserve: ['spare'] };
const policy = { version: 2, roles: { coding: rule, desk: rule }, role_order: { coding: [['away'], ['opus']] } } as unknown as Policy;
const model = (label: string, score: number | null) => ({ label, score, input_usd_per_1m: null, output_usd_per_1m: null });
const team = {
  disabled_models: [], model_selection: policy,
  model_catalog: { opus: model('Opus', 90), sol: model('Sol', 85), luna: model('Luna', 80), away: model('Away', 70), duet: model('Duet', 60), unused: model('使わない', 99) },
  model_ledger: [route('a', 'opus', 'claude_code', { concurrency_limit: 2 }), route('b', 'sol', 'codex', { concurrency_limit: null }), route('c', 'luna', 'codex', { route: { provider: 'codex', effort: 'low' } }),
    route('c2', 'luna', 'codex', { route: { provider: 'codex', effort: 'high' } }), route('d', 'away', 'groq'), route('e', 'duet', 'claude_duet', { score: 88, observed_model_id: 'x' })],
  model_job_harness_scope_groups: [{ id: 'claude_code', label: '', ledger_ids: ['a'] }],
  auto_routes: { coding: { standard: [
    { ledger_id: 'd', model_id: 'away', exclusion: 'quota_exhausted', resets_at: '2999-01-01T00:00:00Z' }, { ledger_id: 'b', model_id: 'sol', selection_reason: 'temporary' },
    { ledger_id: 'a', model_id: 'opus', selection_reason: 'explicit' }, { ledger_id: 'c', model_id: 'luna', selection_reason: 'automatic' },
    { ledger_id: 'c2', model_id: 'luna', exclusion: 'effort_unavailable' }, { ledger_id: 'e', model_id: 'duet', selection_reason: 'reserve' }] } },
} as unknown as Team;

test('順位は実際に試す順で出し、使えないモデルと理由を分ける', () => {
  const { use, out } = ranking(team, 'coding');
  expect(use.map(row => [row.id, row.why, row.movable])).toEqual([['sol', '期間限定で優先', false], ['opus', '固定', true], ['luna', 'スコア順', true], ['duet', '予備', false]]);
  expect(out).toEqual([{ id: 'away', why: '枠切れ' }]);
  const model_selection = editRole(policy, 'coding', { banned: ['away'] });
  expect(ranking({ ...team, model_selection }, 'coding').out[0]?.why).toBe('枠切れ · 禁止');
});

test('並べ替えは隣と入れ替え、今は使えないモデルの順位を残す', () => {
  expect(moved([['away'], ['opus']], ['opus', 'luna'], 'luna', -1)).toEqual([['away'], ['luna'], ['opus']]);
  expect(moved([], ['a', 'b', 'c'], 'c', -1)).toEqual([['a'], ['c'], ['b']]);
  expect(moved([], ['a', 'b', 'c'], 'a', 1)).toEqual([['b'], ['a']]);
  expect(moved([['a', 'b', 'c']], ['a', 'b', 'c'], 'a', 1)).toEqual([['b'], ['a'], ['c']]);
  expect(moved([['a']], ['a', 'b'], 'a', -1)).toEqual([['a']]);
  expect(moveTo(policy, team, 'coding', 'standard', 'luna', 'opus').role_order).toEqual({ coding: [['away'], ['luna'], ['opus']] });
});

test('変更した項目だけを書き換え、ほかの役割と設定を残す', () => {
  expect(editRole(policy, 'desk', { minimum: 70 }).roles.desk).toEqual({ ...rule, minimum: 70 });
  expect(setEffort(policy, 'coding', 'opus', '').roles.coding!.efforts).toEqual({});
  expect(setEffort(policy, 'coding', 'opus', 'low').roles.coding).toEqual({ ...rule, efforts: { opus: 'low' } });
  const keep = keepModel(policy, 'opus', true);
  expect(kept(keep, 'opus')).toBe(true);
  expect(kept(keep, 'sol')).toBe(false);
  expect(setPurpose(policy, { id: 'g', executor: 'g', ledger_ids: [], desk_min_tps_default: null } as never, { mode: 'split' }).purpose_allowance_policy).toEqual({ g: { mode: 'split', desk_min_tps: null } });
});

test('モデルは経路のある物だけをスコア順に並べ、動いているモデルのスコアを使う', () => {
  const rows = entries(team);
  expect(rows.map(row => row.id)).toEqual(['opus', 'duet', 'sol', 'luna', 'away']);
  expect(shownScore(rows[1]!)).toBe(88);
  expect(concurrency(rows[0]!)).toBe('2');
  expect(concurrency(rows[2]!)).toBe('制限なし');
  const luna = rows[3]!;
  expect(luna.rows.map(row => routeName(row, luna.rows))).toEqual(['Codex（low）', 'Codex（high）']);
  expect(availability(team, rows[4]!, at => at.slice(0, 4))).toEqual({ text: '2999に回復', ok: false });
  expect(availability(team, rows[0]!, String)).toEqual({ text: '利用可', ok: true });
});

test('接続や枠の状態を経路のスイッチと区別する', () => {
  const data = { ...team, providers: [
    { id: 'claude_code', status_label: '未ログイン' }, { id: 'codex', quota: { recovery_pending: true } },
    { id: 'groq', quota: { exhausted_until: '2999-01-01T00:00:00Z' } }, { id: 'gemini', status_label: 'キーなし' },
  ] };
  expect(providerGroups(team).map(group => [group.name, group.ids])).toEqual([['定額プラン', ['claude_code', 'codex', 'claude_duet']], ['無料枠', ['groq']]]);
  expect(providerName('pool')).toBe('Gemini API（無料枠）');
  expect(providerName('gemini')).toBe('Gemini API（従量課金）');
  expect(data.providers.map(row => providerStatus(data, row.id))).toEqual(['未ログイン', 'クールタイム', '枠切れ', 'キーなし']);
  expect(providerName('requesty')).toBe('Requesty');
  const opus = entries(data)[0]!;
  for (const status_label of ['サーバーエラー', 'クールタイム']) {
    const row = { ...opus.rows[0]!, status_label };
    expect(routeText(data, [], row, opus.rows)).toBe('Claude Code · ' + status_label);
    expect(availability(data, { ...opus, rows: [row] }, String)).toEqual({ text: status_label, ok: false });
  }
  expect(routeText(data, [], opus.rows[0]!, opus.rows)).toBe('Claude Code · 未ログイン');
  expect(routeText(data, ['claude_code'], opus.rows[0]!, opus.rows)).toBe('Claude Code · 経路が無効');
  const away = entries(team).find(row => row.id === 'away')!;
  expect(routeText(team, [], away.rows[0]!, away.rows)).toBe('Groq · 枠切れ');
  expect(availability({ ...team, disabled_models: ['opus'] }, opus, String).text).toBe('モデルが無効');
  expect(hasDetail(team, 'claude_code')).toBe(true);
  expect(hasDetail(team, 'codex')).toBe(false);
});

test('期間限定の優先は、使える組み合わせと先の期限だけを受け付ける', () => {
  expect(prioritisable(team, 'coding').map(row => row.id)).toEqual(['a', 'b', 'c', 'c2', 'd', 'e']);
  expect(prioritisable({ ...team, model_selection: { ...policy, job_harness_scope: { claude_code: 'lead_only' } } } as Team, 'coding').map(row => row.id)).toEqual(['b', 'c', 'c2', 'd', 'e']);
  const now = new Date('2026-12-22T12:00:00');
  expect(deadline('today', '', now)).toEqual({ expires_at: new Date('2026-12-23T00:00:00').toISOString() });
  expect(() => deadline('date' as never, '2026-12-21T00:00', now)).toThrow(/先の日時/);
  expect(() => deadline('date' as never, '2027-03-01T00:00', now)).toThrow(/31日/);
});

test('1回だけの実行日時は、選んだタイムゾーンの時計で読み書きする', () => {
  expect(zoned('2027-03-01T10:00', 'Asia/Tokyo')).toBe('2027-03-01T10:00:00+09:00');
  expect(zoned('2027-07-01T10:00', 'America/New_York')).toBe('2027-07-01T10:00:00-04:00');
  expect(localAt('2027-03-01T01:00:00Z', 'Asia/Tokyo')).toBe('2027-03-01T10:00');
  expect(zoned('', 'Asia/Tokyo')).toBe('');
});

test('担当に頼む仕事は、用途によらず難しさで順位を分ける', () => {
  expect(['coding', 'research', 'worker', 'review'].every(byDifficulty)).toBe(true);
  expect(['desk', 'design', 'secretary', 'librarian'].some(byDifficulty)).toBe(false);
});

test('離れた順位まで一度に移動し、固定外の順位と予備を守る', () => {
  const original = team.auto_routes!.coding!.standard!;
  const routes = [original[0]!,original[2]!,{...original[1]!,selection_reason:'automatic'},...original.slice(3)];
  const data = {...team, auto_routes:{...team.auto_routes,coding:{standard:routes}}} as Team;
  expect(moveTo(policy,data,'coding','standard','luna','opus').role_order.coding).toEqual([['away'],['luna'],['opus'],['sol']]);
  expect(moveTo(policy,team,'coding','standard','luna','sol')).toBe(policy);
});
