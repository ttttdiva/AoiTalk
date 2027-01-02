import { expect, test } from 'vitest';
import type { ChatRow } from '../api';
import { ending, laneTime, partsOf, tracks, windowOf, within, type Lane, type Run } from './lanes';

const at = (minute: number) => new Date(Date.UTC(2026, 11, 28, 1, minute)).toISOString();
const now = Date.UTC(2026, 11, 28, 1, 40);
const run = (from: number, to?: number, over: Partial<Run> = {}): Run => ({ run_id: 'r' + from, model: 'm', state: to === undefined ? 'running' : 'done', started_at: at(from), ended_at: to === undefined ? null : at(to), ...over });
const lane = (runs: Run[], over: Partial<Lane> = {}): Lane => ({ member_id: 'a', label: 'Codex', logo: '', lead: false, runs, ...over });
const chat = (id: string, over: Partial<ChatRow> = {}): ChatRow => ({ id, card_id: id, local: false, title: '仕事' + id, status: 'done', line: '', source: '', priority: 0, asks: 0, unread: false, pinned: false,
  created_at: at(0), updated_at: at(0), ...over });

test('どのモデルがいつ動き、どう終わったかを、記録の時刻だけで出す', () => {
  const row = lane([run(0, 5, { model: 'one', state: 'limited', reason: 'quota_exhausted' }), run(10, 12, { state: 'failed', reason: '知らない理由' }), run(20)]);
  expect(partsOf(row, now).map(part => [part.tone, part.end - part.start])).toEqual([['off', 300000], ['bad', 120000], ['run', 1200000]]);
  expect(partsOf(row, now)[0]!.tip).toMatch(/^Codex：交代（利用上限）\n.*（5分）$/);
  expect(ending({ state: 'failed', reason: '知らない理由' })).toBe('失敗');
  expect(laneTime(row, now)).toBe('20分');
});

test('責任者は1段目、同時に動いた担当は段を分ける。動いているものから並べる', () => {
  const list = tracks([
    { chat: chat('old'), lanes: [lane([run(30, 38)], { lead: true })] },
    { chat: chat('wait', { status: 'queued' }), lanes: [] },
    { chat: chat('ask', { status: 'blocked', asks: 1 }), lanes: [] },
    { chat: chat('p', { status: 'running' }), lanes: [lane([run(0, 2)], { lead: true }), lane([run(3, 10), run(12, 14)]), lane([run(5, 8), run(20)])] }], now);
  expect(list.map(row => [row.chat.id, row.running, row.time])).toEqual([['p', true, '20分'], ['ask', false, '返事待ち'], ['wait', false, '空き待ち'], ['old', false, '8分']]);
  expect(list[0]!.rows.map(row => row.length)).toEqual([1, 3, 1]);
  expect(windowOf(Date.parse(at(-300)), list, now)).toEqual({ from: Date.parse(at(0)), to: now });
  expect(windowOf(Date.parse(at(20)), list, now).from).toBe(Date.parse(at(20)));
});

test('実行記録のない待機中のチャットだけなら選択した時間を表示する', () => {
  const rows = tracks([{ chat: chat('wait', { status: 'queued' }), lanes: [] }], now);
  for (const minutes of [10, 60, 360, 1440]) {
    const from = now - minutes * 60_000;
    expect(windowOf(from, rows, now)).toEqual({ from, to: now });
  }
});

test('選んだ時間より前に終わった実行を外す', () => {
  const kept = within([{ chat: chat('old'), lanes: [lane([run(0, 29)])] }, { chat: chat('ask', { status: 'blocked' }), lanes: [lane([run(0, 5)])] },
    { chat: chat('p', { status: 'running' }), lanes: [lane([run(0, 5), run(10, 35), run(20)])] }], now - 600_000);
  expect(kept.map(row => [row.chat.id, row.lanes!.flatMap(item => item.runs!.map(part => part.run_id))])).toEqual([['ask', []], ['p', ['r10', 'r20']]]);
});

test('一時停止中と、枠が戻る時刻を待つチャットを見分ける', () => {
  const later = chat('q', { status: 'queued', waits_until: new Date(now + 600_000).toISOString() });
  expect(tracks([{ chat: later, lanes: [] }], now)[0]!.time).toMatch(/から$/);
  expect(tracks([{ chat: { ...later, waits_until: at(0) }, lanes: [] }], now)[0]!.time).toBe('空き待ち');
  expect(tracks([{ chat: later, lanes: [] }], now, true)[0]!.time).toBe('一時停止中');
});
