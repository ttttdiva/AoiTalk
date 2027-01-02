import { clock, isToday, moment, span, timestamp } from '../../operations/domain';
import type { ChatRow, Schema } from '../api';
import { startsAt } from '../Time';

export type Run = Schema['TimelineRun'];
export type Lane = Schema['TimelineLane'];
export interface Window { from: number; to: number }
export interface Part { start: number; end: number; tone: 'run' | 'done' | 'bad' | 'off'; tip: string }
export interface Track {
  chat: ChatRow;
  lanes: Lane[];
  /** 1段目は責任者、2段目からはほかの担当。同時に動いた分は段を分ける。 */
  rows: Part[][];
  running: boolean;
  time: string;
}

export const states: Record<Run['state'], string> = { running: '実行中', done: '完了', failed: '失敗', cancelled: '中止', interrupted: '中断', limited: '交代' };
const reasons: Record<string, string> = {
  quota_exhausted: '利用上限', rate_limited: '混雑', unavailable: '混雑・利用不可', authentication: '認証切れ', timeout_pre_effect: '応答なし', timeout: '応答なし',
  invalid_output: '出力の形式違い', context_length: '入力が長すぎる', tool_denied: '道具の拒否', ethics_filter_declined: '回答を拒否', budget_exceeded: '予算超過',
};
/** どう終わったか。理由は、知っている言葉にできる時だけ添える。 */
export const ending = (row: { state?: Run['state'] | null | undefined; reason?: string | null | undefined }) => (row.state ? states[row.state] : '終了') +
  (row.reason && Object.hasOwn(reasons, row.reason) ? '（' + reasons[row.reason]! + '）' : '');

/** 赤は仕事の失敗だけ。再起動での中断や、枠切れで次のモデルに代わったものは別の色にする。 */
const tone = (run: Run) => run.state === 'running' ? 'run' : run.state === 'done' ? 'done' : run.state === 'failed' ? 'bad' : 'off';

export const partsOf = (lane: Lane, now: number): Part[] => (lane.runs ?? []).map(run => {
  const start = timestamp(run.started_at), end = Math.max(start, run.state === 'running' ? now : timestamp(run.ended_at ?? run.started_at));
  return { start, end, tone: tone(run), tip: lane.label + '：' + ending(run) + '\n' +
    (isToday(run.started_at) ? '' : moment(run.started_at) + ' ') + clock(run.started_at) + '–' + (run.state === 'running' ? '' : clock(end)) + '（' + span(end - start) + '）' };
});

/** 重なりを除いた、実際に動いていた時間。 */
export function activeTime(parts: readonly Part[]) {
  let total = 0, until = -Infinity;
  for (const part of parts.toSorted((a, b) => a.start - b.start)) {
    total += Math.max(0, part.end - Math.max(part.start, until));
    until = Math.max(until, part.end);
  }
  return total;
}

/** 重ならないように、空いている段へ順に入れる。 */
export function packed(parts: readonly Part[]) {
  const rows: Part[][] = [];
  for (const part of parts.toSorted((a, b) => a.start - b.start)) {
    const free = rows.find(row => row.at(-1)!.end <= part.start);
    if (free) free.push(part); else rows.push([part]);
  }
  return rows;
}

/** 動いている間は今の回の長さ、終わった後は動いていた時間の合計。 */
export function laneTime(lane: Lane, now: number) {
  const parts = partsOf(lane, now), live = parts.filter(part => part.tone === 'run');
  return live.length ? span(now - Math.min(...live.map(part => part.start))) : span(activeTime(parts));
}

function waiting(chat: ChatRow, now: number, paused: boolean | undefined) {
  if (chat.status === 'blocked') return chat.asks ? '返事待ち' : '止まっている';
  if (paused ?? chat.paused) return '一時停止中';
  return chat.waits_until && timestamp(chat.waits_until) > now ? startsAt(chat.waits_until) : '空き待ち';
}

const order = { running: 0, blocked: 1, queued: 2, done: 3, failed: 3, cancelled: 3 };
/** 動いているもの、返事を待つもの、空きを待つもの、最近動いたものの順に並べる。 */
export function tracks(rows: readonly Schema['TimelineChat'][], now: number, paused?: boolean): Track[] {
  return rows.map(row => {
    const lanes = row.lanes ?? [], lead = lanes.filter(lane => lane.lead), rest = lanes.filter(lane => !lane.lead);
    const parts = lanes.flatMap(lane => partsOf(lane, now)), live = parts.filter(part => part.tone === 'run');
    const open = row.chat.status === 'queued' || row.chat.status === 'blocked';
    return { chat: row.chat, lanes, running: !!live.length, last: Math.max(0, ...parts.map(part => part.end)),
      rows: [...packed(lead.flatMap(lane => partsOf(lane, now))), ...packed(rest.flatMap(lane => partsOf(lane, now)))],
      time: live.length ? span(now - Math.min(...live.map(part => part.start))) : open ? waiting(row.chat, now, paused) : span(activeTime(parts)) };
  }).sort((a, b) => Number(b.running) - Number(a.running) || order[a.chat.status] - order[b.chat.status] || b.last - a.last);
}

/** 選んだ時間のうち、記録が始まってから今まで。記録が無い左側は詰める。 */
export function windowOf(since: number, rows: readonly Track[], now: number): Window {
  const starts = rows.flatMap(row => row.rows.flat()).map(part => part.start);
  if (!starts.length) return { from: since, to: now };
  return { from: Math.max(since, Math.min(now - 60_000, ...starts)), to: now };
}

/** 選んだ時間より前に終わった実行を外す。残りが無く、もう終わっているチャットは出さない。 */
export function within(rows: readonly Schema['TimelineChat'][], from: number): Schema['TimelineChat'][] {
  return rows.map(row => ({ ...row, lanes: (row.lanes ?? []).map(lane => ({ ...lane,
    runs: (lane.runs ?? []).filter(run => run.state === 'running' || timestamp(run.ended_at ?? run.started_at) >= from) })).filter(lane => lane.runs.length) }))
    .filter(row => row.lanes.length || ['running', 'blocked', 'queued'].includes(row.chat.status));
}
