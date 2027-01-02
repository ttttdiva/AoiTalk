import type { ChatRow, WorkApi } from './api';

export const lanes = ['blocked', 'running', 'queued', 'finished'] as const;
export type Lane = typeof lanes[number];
export const labels = { blocked: '返事待ち', running: '動いている', queued: '空き待ち', finished: '今日の結果' };

export function dayOf(at: string) {
  return new Date(at).toDateString();
}

const age = (a: ChatRow, b: ChatRow) => Date.parse(a.created_at) - Date.parse(b.created_at) || a.id.localeCompare(b.id);

export function groupChats(rows: ChatRow[], day: string, project: string) {
  const groups: Record<Lane, ChatRow[]> = { blocked: [], running: [], queued: [], finished: [] };
  for (const row of rows) {
    if (project && row.project_id !== project) continue;
    const status = row.status;
    if (status === 'done' || status === 'failed' || status === 'cancelled') {
      if (dayOf(row.finished_at ?? row.updated_at) === day) groups.finished.push(row);
    } else groups[status].push(row);
  }
  groups.queued.sort((a, b) => b.priority - a.priority || age(a, b));
  groups.finished.sort((a, b) => Date.parse(b.finished_at ?? b.updated_at) - Date.parse(a.finished_at ?? a.updated_at));
  return groups;
}

// Equal priorities are FIFO. Reserve a distinct level only where the requested order breaks FIFO.
export function reorder(queue: ChatRow[], from: number, to: number) {
  const rows = queue.slice();
  rows.splice(to, 0, ...rows.splice(from, 1));
  const floor = Array<number>(rows.length).fill(-10);
  for (let i = rows.length - 2; i >= 0; i--) floor[i] = floor[i+1]! + Number(age(rows[i]!, rows[i+1]!) > 0);
  if (floor[0]! > 10) throw new Error('優先度の範囲内でこの順にできません。');
  // Try preserving each end. Moving the second of 500 peers up should touch one chat.
  const fit = (reverse: boolean) => {
    const changes = [];
    let low = 0, high = 10 - floor[0]!;
    for (let n = 0; n < rows.length; n++) {
      const i = reverse ? rows.length - 1 - n : n;
      const row = rows[i]!;
      const desired = i === to ? queue[to]!.priority : row.priority;
      const offset = Math.max(low, Math.min(high, desired - floor[i]!));
      const priority = floor[i]! + offset;
      if (priority !== row.priority) changes.push({ id: row.id, priority });
      if (reverse) low = offset;
      else high = offset;
    }
    return changes;
  };
  const forward = fit(false), backward = fit(true);
  return forward.length < backward.length ? forward : backward;
}

export async function boardExtras(api: WorkApi, rows: ChatRow[], more: boolean, day: string, signal: AbortSignal) {
  const older = new Map<string, ChatRow>();
  let cursor = rows.at(-1);
  while (more && cursor && !signal.aborted) {
    const activeOnly = dayOf(cursor.updated_at) !== day;
    const page = await api.chats({ before: cursor.id, limit: 300, ...(activeOnly && {status:'blocked,running,queued'}) });
    for (const row of page.chats) older.set(row.id, row);
    const next = page.chats.at(-1);
    if (next?.id === cursor.id) break;
    cursor = next;
    more = page.more;
  }
  return {older};
}
