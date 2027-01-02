import { createEffect, createMemo, createSignal, untrack } from 'solid-js';

import { api, ApiError, autonomous, type ScreenProps } from '../../platform';
import { createLiveRefresh, createQuery } from './async';
import { dayOf, type Automation, type Schema } from './domain';
import type { Level, Tab } from './Frame';
import { createActions } from '../apps/review/Replies';
import { createResident } from './resident';
import type { Pending } from './protocol';
import { serviceName } from '../settings/assignees/settingsLinks';

export type ActionItem = Schema['ActionListItemResponse'];

/** 「確認」に並ぶ1件。key は開いている対象としてURLに入る。 */
export interface Ask {
  key: string;
  group: 'wait' | 'bad' | 'late';
  source: string;
  title: string;
  note: string;
  at?: string | null | undefined;
}
export interface Answered { key: string; title: string; source: string; answer: string; at: string }

const actionTitles: Record<string, string> = {
  'engagement.submit_application': '応募',
  'media.publish_content': '投稿', 'media.update_content': '投稿の変更', 'media.delete_content': '投稿の削除',
  'media.release_product': '商品の公開',
};
export const actionKind = (type?: string | null) => type && Object.hasOwn(actionTitles, type) ? actionTitles[type]! : '外部操作';
const actionSource = (row: ActionItem) => row.action_type?.startsWith('media.') ? 'SNS' : '案件';
const failedRun = (state?: string) => state === 'failed' || state === 'dead_letter';

function approval(request: Pending): Pick<Ask, 'title' | 'source'> {
  const item = request.item;
  switch (item.kind) {
    case 'question': return { title: item.question, source: 'AoiDots' };
    case 'tool': return { title: item.name + 'の実行', source: 'AoiDots' };
    case 'review': return { title: item.destination + 'への送信', source: 'AoiDots' };
    case 'plan': return { title: '計画の確認', source: 'AoiDots' };
  }
}

function answers(user: string | undefined) {
  const key = 'aoitalk-dots-answered:' + (user ?? '');
  const today = () => new Date().toDateString();
  function read(): Answered[] {
    try {
      const saved = JSON.parse(localStorage.getItem(key) ?? '[]') as Answered[];
      return Array.isArray(saved) ? saved.filter(row => row?.key && dayOf(row.at) === today()) : [];
    } catch { return []; }
  }
  const [list, setList] = createSignal<Answered[]>(read());
  function add(row: Omit<Answered, 'at'>) {
    const next = [{ ...row, at: new Date().toISOString() }, ...read().filter(old => old.key !== row.key)].slice(0, 60);
    setList(next);
    try { localStorage.setItem(key, JSON.stringify(next)); } catch { /* private storage */ }
  }
  return { list: () => list().filter(row => dayOf(row.at) === today()), add };
}

/** 案件・SNS・確認の移動と窓口への相談。 */
export function createDots(props: ScreenProps) {
  const auto = untrack(() => autonomous(props.capabilities));
  const desk = auto ? createResident(props) : undefined;
  const reachable = () => props.online && !desk?.blocked();

  const tab = createMemo<Tab>(() => {
    switch (props.route.id) {
      case 'confirm': return 'confirm';
      case 'opportunities': return 'work';
      case 'sns': return 'sns';
      default: return auto ? 'desk' : 'sns';
    }
  });
  const target = createMemo(() => tab() === 'desk' ? props.route.id : props.route.sub);

  // 狭い画面で見せる欄。移動した先の深さに合わせ、押した場所が分かる時はそちらを優先する。
  const natural = (where: Tab, id?: string): Level => where === 'desk' ? 'main' :
    !id ? 'list' : where === 'sns' && id.includes('~') ? 'sub' : 'main';
  const [level, setLevel] = createSignal<Level>(untrack(() => natural(tab(), target())));
  let wanted: { where: Tab; id: string | undefined; level: Level } | undefined;
  createEffect(() => [tab(), target()] as const, ([where, id], previous) => {
    // 移動を取り消した時の指定が、後の移動に残らないようにする。
    if (previous) setLevel(wanted?.where === where && wanted.id === id ? wanted.level : natural(where, id));
    wanted = undefined;
  });
  const places: Record<Tab, string | undefined> = {
    desk: undefined, confirm: 'confirm', work: 'opportunities', sns: 'sns',
  };
  function open(where: Tab | 'settings', id?: string, at?: Level) {
    if (where === 'settings') { props.navigate('settings', 'assignees', id); return; }
    const next = at ?? natural(where, id);
    if (tab() === where && target() === id) { setLevel(next); return; }
    wanted = { where, id, level: next };
    if (where === 'desk') props.navigate('operations', id);
    else props.navigate('operations', places[where], id);
  }

  const actions = createActions(() => tab() !== 'desk');
  const automations = createQuery<Automation[]>(() => auto && tab() === 'confirm' ? '/api/automations' : undefined, async (url, signal) => {
    const value = await api<{ automations: Automation[] }>(url, { signal });
    if (!Array.isArray(value?.automations)) throw new ApiError(502, '自動化の一覧を読み取れませんでした。');
    return value.automations;
  });
  createLiveRefresh(reachable, () => {
    if (!actions.busy()) void actions.reload();
    if (!automations.busy()) void automations.reload();
  }, 60_000);

  const done = answers(untrack(() => props.user?.id));
  const asks = createMemo<Ask[]>(() => {
    const list: Ask[] = [];
    for (const request of desk?.approvals.queue() ?? []) {
      list.push({ key: 'req~' + request.id, group: 'wait', ...approval(request), note: '回答待ち' });
    }
    for (const row of actions.data() ?? []) {
      const status = row.status ?? '';
      if (!['proposed', 'approved', 'attempting', 'uncertain', 'failed'].includes(status)) continue;
      const kind = actionKind(row.action_type);
      const step = { proposed: kind + 'の承認待ち', approved: kind + 'は承認済み · 実行の記録待ち', attempting: kind + 'を実行中 · 結果の記録待ち',
        uncertain: kind + 'の結果の照合が必要', failed: kind + 'に失敗' }[status]!;
      list.push({ key: 'act~' + row.id, source: actionSource(row), title: row.title || row.platform && serviceName(row.platform) || kind + '（対象不明）',
        group: status === 'failed' ? 'bad' : row.deadline_passed && status === 'proposed' ? 'late' : 'wait',
        note: [row.platform && serviceName(row.platform), step].filter(Boolean).join(' · '), at: row.created_at });
    }
    for (const row of automations.data() ?? []) {
      if (row.enabled && failedRun(row.last_run?.state)) {
        list.push({ key: 'auto~' + row.id, group: 'bad', source: '自動化', title: row.name, note: '前回の実行に失敗',
          at: row.last_run?.finished_at ?? row.last_run?.created_at });
      }
    }
    return list;
  });
  const openCard = (id: string) => props.navigate('work', id);

  /** 会話の入力欄に文を入れて開く。送るのは本人。 */
  function consult(text: string) {
    if (desk && !desk.draft().trim() && !desk.files().length && !desk.input.task()) desk.setDraft(text);
    open('desk');
  }

  /** 確認の画面で書いた希望を、そのままAoiDotsへ送る。 */
  function tell(text: string) {
    if (!desk?.threadId() || !props.online || desk.outgoing.busy()) return false;
    desk.send('desk', text);
    return true;
  }

  return {
    auto, desk, tell, tab, target, level, setLevel, open, openCard, consult,
    actions, automations,
    asks, answered: done.list, markAnswered: done.add,
  };
}

export type Dots = ReturnType<typeof createDots>;
export interface TabProps { screen: ScreenProps; dots: Dots }
