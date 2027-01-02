import { createMemo, createSignal } from 'solid-js';

import { api } from '../../../platform';
import { createQuery } from '../../operations/async';
import { media, mediaItem } from '../opportunities/business';
import { clock, moment, timestamp, type Schema } from '../../operations/domain';
import type { ActionItem, TabProps } from '../../operations/dots';
import { digest, mediaLabels, productionList, type Content, type Portfolio } from './media';
import type { Tone } from '../../operations/parts';

export type Channel = Schema['PersonaSummaryResponse'];
export type Stock = Schema['StockItemResponse'];
export type Routine = Schema['ResearchRoutineSummaryResponse'];
export type Event = Schema['MediaCalendarEvent'];
export type ItemRow = Schema['ContentItemSummaryResponse'];
export const portfolioPath = media + '/brand-portfolio';
const day = 86400000;

const parts = ['profile', 'rules', 'resources', 'new', 'research'];
/** sns/<対象> の読み方。企画と調査は対象の種類を先に、チャンネルの項目は後ろに付ける。 */
export function place(target?: string) {
  const [first = '', second = '', third = ''] = target?.split('~') ?? [];
  if (first === 'item') return { kind: 'item' as const, id: second, part: ['assets', 'generation', 'variants'].includes(third) ? third as 'assets' | 'generation' | 'variants' : 'plan' as const };
  if (first === 'research') return { kind: 'research' as const, id: second, part: '' };
  if (first === 'setup') return { kind: 'setup' as const, id: '', part: '' };
  return { kind: 'channel' as const, id: first, part: parts.includes(second) ? second : '' };
}

export function when(value?: string | null) {
  const at = timestamp(value);
  if (!Number.isFinite(at)) return '';
  const days = Math.round((new Date(at).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / day);
  return days === 0 ? '今日 ' + clock(value) : days === 1 ? '明日 ' + clock(value) : moment(value);
}

const steps: Record<string, [string, Tone]> = {
  proposed: ['確認待ち', 'wait'], pending_approval: ['確認待ち', 'wait'], approved: ['承認済み', 'ok'], attempting: ['投稿中', 'ok'],
  uncertain: ['結果の照合が必要', 'bad'], failed: ['投稿に失敗', 'bad'],
};
/** 企画の状態。確認待ちや失敗がある時は、企画そのものの段階より先に出す。 */
export function itemState(row: Pick<ItemRow, 'id' | 'status'>, stock: Stock | undefined, actions: readonly ActionItem[]): { text: string; tone: Tone; action?: string } {
  const own = actions.filter(action => action.content_item_id === row.id);
  for (const key of ['uncertain', 'failed', 'proposed', 'pending_approval', 'attempting', 'approved']) {
    const found = own.find(action => action.status === key);
    if (found) return { text: steps[key]![0], tone: steps[key]![1], action: found.id };
  }
  if (row.status === 'published' || own.some(action => action.status === 'succeeded')) return { text: '投稿済み', tone: 'ok' };
  if (row.status === 'archived') return { text: '保管済み', tone: undefined };
  if (row.status === 'in_progress') return { text: '制作中', tone: 'ok' };
  if (row.status === 'ready') return { text: '採用済み', tone: 'ok' };
  return stock?.stock_status === 'awaiting_adoption' ? { text: '採用待ち', tone: 'wait' } : { text: '下書き', tone: undefined };
}

export const platforms = (channel: Pick<Channel, 'current_revision'>) => (channel.current_revision.platforms ?? []).map(id => mediaLabels[id]).join(' · ');

/** 予定から、そのチャンネルで次に起きることを1つ選ぶ。 */
export function nextEvent(events: readonly Event[], name: string, now = Date.now()) {
  return events.filter(row => (row.persona_label || row.character) === name && timestamp(row.starts_at) >= now)
    .sort((a, b) => timestamp(a.starts_at) - timestamp(b.starts_at))[0];
}

export function createSns(props: TabProps) {
  const user = () => props.screen.user?.id;
  const target = createMemo(() => place(props.dots.target()));
  const portfolio = createQuery<Portfolio>(() => portfolioPath);
  const owned = createMemo(() => !!user() && portfolio.data()?.owner_user_id === user() && !portfolio.error());
  const people = createQuery<Channel[]>(() => owned() ? media + '/personas?limit=100' : undefined);
  const channels = createMemo(() => {
    const owner = portfolio.data(), rows = people.data();
    return owner && owned() && rows && !people.error() ? productionList(owner, user(), rows) : [];
  });
  const stock = createQuery<Stock[]>(() => media + '/stock?limit=500');
  const routines = createQuery<Routine[]>(() => media + '/research-routines?limit=100');
  const from = new Date().setHours(0, 0, 0, 0);
  const coming = createQuery<Schema['MediaCalendarResponse']>(() => media + '/calendar?' + new URLSearchParams({
    start: new Date(from).toISOString(), end: new Date(from + 31 * day).toISOString(), limit: '100' }));
  const item = createQuery<Content>(() => target().kind === 'item' && target().id ? mediaItem('content-items', target().id) : undefined,
    async (url, signal) => api<Content>(url, { signal }));

  const byProject = (id?: string | null) => channels().find(row => row.project_id && row.project_id === id);
  const inChannel = (row: { project_id?: string | null }) => !!byProject(row.project_id);
  // 企画や調査を読み込んでいる間は、前に見ていたチャンネルを中央に残す。
  const [last, setLast] = createSignal('');
  const channel = createMemo<Channel | undefined>(() => {
    const { kind, id } = target();
    if (kind === 'channel' && id) return channels().find(row => row.id === id);
    if (kind === 'item') {
      const row = stock.data()?.find(entry => entry.id === id) ?? item.data();
      if (row) return byProject(row.project_id);
    }
    if (kind === 'research') {
      const row = routines.data()?.find(entry => entry.id === id);
      if (row) return channels().find(entry => entry.id === row.persona_id) ?? byProject(row.project_id);
    }
    return channels().find(row => row.id === last()) ?? channels()[0];
  });
  const strayItems = createMemo(() => channels().length || people.data() ? (stock.data() ?? []).filter(row => !inChannel(row)) : []);
  const strayRoutines = createMemo(() => channels().length || people.data()
    ? (routines.data() ?? []).filter(row => !channels().some(entry => entry.id === row.persona_id) && !inChannel(row)) : []);
  const next = (row: Channel) => {
    const event = nextEvent(coming.data()?.items ?? [], row.current_revision.display_name);
    if (event) return (event.kind === 'publication' ? '次の投稿 ' : '次の予定 ') + when(event.starts_at);
    return coming.data() ? '投稿予定なし' : '';
  };
  function open(id?: string, level?: 'list' | 'main' | 'sub') { props.dots.open('sns', id, level); }
  function refresh() {
    void portfolio.reload(); void people.reload(); void stock.reload(); void routines.reload(); void coming.reload();
    if (target().kind === 'item') void item.reload();
  }
  return {
    target, portfolio, owned, people, channels, channel, stock, routines, coming, item, strayItems, strayRoutines, next, open, refresh,
    remember: setLast, stockOf: (id: string) => stock.data()?.find(row => row.id === id && digest(row.content_hash)),
  };
}
export type Sns = ReturnType<typeof createSns>;
export interface SnsProps extends TabProps { sns: Sns }
