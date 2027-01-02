import { createEffect, createMemo, For, Show } from 'solid-js';
import { api, ApiError, autonomous, type ScreenProps } from '../../../platform';
import { createLiveRefresh, createQuery } from '../../operations/async';
import type { ActionItem } from '../../operations/dots';
import css from '../../today/today.module.css';

export function canReview(capabilities:ScreenProps['capabilities']) {
  return import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' && capabilities?.profile === 'personal' &&
    (autonomous(capabilities) || capabilities.features.autonomous_agent_runtime === false);
}

const expiredApplication = (item:ActionItem) =>
  item.status === 'proposed' && item.action_type === 'engagement.submit_application' && item.deadline_passed;
export const needsReply = (item:ActionItem) =>
  (item.status === 'proposed' && !expiredApplication(item)) ||
  item.status === 'uncertain' ||
  (item.execution_mode === 'manual' && (item.status === 'approved' || item.status === 'attempting'));
export const isMedia = (item:ActionItem) => !!item.action_type?.startsWith('media.');

export function createActions(enabled:()=>boolean) {
  return createQuery<ActionItem[]>(() => enabled() ? '/api/operations/actions?limit=100' : undefined,
    async (url,signal) => {
      const rows = new Map<string,ActionItem>();
      for (let offset=0; ; offset+=100) {
        const page = await api<ActionItem[]>(url+(offset ? '&offset='+offset : ''),{signal});
        const size = rows.size;
        for (const row of page) rows.set(row.id,row);
        if (page.length < 100 || signal.aborted) break;
        if (rows.size === size) throw new ApiError(502,'確認待ちの続きを読み取れませんでした。');
      }
      return [...rows.values()];
    });
}

export function Replies(props:ScreenProps & {empty?:boolean}) {
  const enabled = () => canReview(props.capabilities);
  const actions = createActions(enabled);
  // 「今日」を開いたまま締切を迎えたら、通知件数もサーバーから取り直す。
  createEffect(actions.data, items => {
    const work = props.work;
    if (!work || work.loading() || !items) return;
    const expired = new Set(items.filter(expiredApplication).map(item => item.id));
    if (work.asks().some(ask => ask.place === 'desk' && expired.has(ask.id))) void work.reload();
  });
  const waiting = createMemo(() => {
    // External confirmations already listed by /today must only appear once.
    const listed = new Set(props.work?.asks().filter(a => a.place==='desk').map(a => a.id));
    return actions.data()?.filter(item => needsReply(item) && !listed.has(item.id));
  });
  const reload = () => { if (!actions.busy()) void actions.reload(); };
  createLiveRefresh(() => enabled() && props.online, reload, 60000);
  createEffect(() => props.online, (online,before) => { if (online && before === false) reload(); });
  return <>
    <Show when={!props.work && waiting()?.length}><h2>返事がいる</h2></Show>
    <Show when={props.empty && !actions.error() && !waiting()?.length}>
      <p class={css.empty} role="status">{actions.busy()?'確認中…':'返事が必要なものはありません。'}</p>
    </Show>
    <For each={waiting()} keyed={item => item.id}>{item =>
      <button type="button" class={css.confirm} onClick={() => props.navigate('confirm','act~'+item().id)}>
        <div><strong>{item().title || (isMedia(item()) ? '投稿内容の確認' : '応募内容の確認')}</strong>
          <span>{isMedia(item()) ? 'SNS' : '案件探し'} ・ {item().status === 'proposed' ? '内容を確認' : item().status === 'approved' ? '送信を確認' : '送信結果を確認'}</span>
        </div>
      </button>}
    </For>
    <Show when={actions.error()}>
      <p role="status">案件とSNSの確認待ちを更新できませんでした。
        <button type="button" class="outline" onClick={reload} disabled={actions.busy() || !props.online}>再試行</button>
      </p>
    </Show>
  </>;
}
