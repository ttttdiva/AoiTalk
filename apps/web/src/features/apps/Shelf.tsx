import { createEffect, createMemo, createSignal, For, Show, untrack } from 'solid-js';
import { Icon, type IconName } from '../../Icon';
import type { ScreenProps } from '../../platform';
import { moveNavigationFocus } from '../../shell/navigationFocus';
import { shortDateTime } from '../../shell/Read';
import { createLiveRefresh, createQuery } from '../operations/async';
import type { Automation } from '../operations/domain';
import type { ActionItem } from '../operations/dots';
import { canReview, createActions, isMedia, needsReply } from './review/Replies';
import css from './shelf.module.css';

type Entry = [title:string, icon:IconName, section:string, id?:string];
type Counts = Record<string,number>;
type Status = {waiting?:number; failed:number; next?:string};

function historyFor(key:string): Counts {
  try {
    const value = JSON.parse(localStorage.getItem(key) ?? '{}');
    return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
  } catch { return {}; }
}

function summary(items:ActionItem[], sns:boolean) {
  const rows = items.filter(row => isMedia(row) === sns);
  const waiting = rows.filter(needsReply).length;
  const failed = rows.filter(row => row.status === 'failed').length;
  return {waiting,failed};
}

function schedule(items:Automation[]) {
  const enabled = items.filter(item => item.enabled);
  const failed = enabled.filter(item => ['failed','dead_letter'].includes(item.last_run?.state ?? '')).length;
  const next = enabled.map(item => item.next_run_at).filter(time => time && Number.isFinite(Date.parse(time)))
    .sort((a,b) => Date.parse(a!)-Date.parse(b!))[0];
  return {failed,...(next && {next:shortDateTime(next)})};
}

export function Shelf(props:ScreenProps) {
  const key = 'aoitalk:apps:visits:'+untrack(() => props.user?.id);
  const visits = historyFor(key);
  const [query,setQuery]=createSignal('');
  const visible=()=>entries().filter(([name])=>name.normalize('NFKC').toLowerCase().includes(query().trim().normalize('NFKC').toLowerCase()));
  const available = () => canReview(props.capabilities);
  const entries = createMemo(() => {
    const rows:Entry[] = [
      ['自分のApp','apps','apps','library'], ['アプリ開発','projects','apps','repositories'],
      ['家計','reports','personal','finance'], ['健康','personal','personal','health'],
      ['仕事の記録','docs','personal','career'], ['キャラクター','people','characters'],
    ];
    if (props.user?.role === 'admin') rows.push(['モデルラボ','server','model-lab']);
    if (available()) rows.push(['案件探し','tasks','opportunities'], ['SNS','jobs','sns'], ['自動化','automation','settings','assignees']);
    return rows.sort(([a],[b]) => (visits[b] ?? 0) - (visits[a] ?? 0));
  });
  const actions = createActions(available);
  const runs = createQuery<{automations:Automation[]}>(() => available() ? '/api/automations' : undefined);
  const reload = () => {
    if (!actions.busy()) void actions.reload();
    if (!runs.busy()) void runs.reload();
  };
  createLiveRefresh(() => props.online && available(), reload, 60000);
  createEffect(() => props.online, (online,previous) => { if (online && previous === false) reload(); });
  const state = createMemo<Record<string,Status>>(() => ({
    opportunities: summary(actions.data() ?? [], false), sns: summary(actions.data() ?? [], true),
    settings: schedule(runs.data()?.automations ?? []),
  }));
  function open([title,,section,id]:Entry) {
    props.navigate(section,id,section === 'settings' ? 'automation' : undefined);
    const counts = historyFor(key);
    counts[title] = (counts[title] ?? 0) + 1;
    try { localStorage.setItem(key, JSON.stringify(counts)); } catch { /* private storage */ }
  }
  function move(event:KeyboardEvent & {currentTarget:HTMLElement}) {
    const rows = Array.from(event.currentTarget.querySelectorAll('button'));
    const focused = document.activeElement;
    if (focused instanceof HTMLButtonElement && ['ArrowUp','ArrowDown'].includes(event.key)) {
      moveNavigationFocus(event, rows.filter(row => row.offsetLeft === focused.offsetLeft));
    } else moveNavigationFocus(event, rows, true);
  }
  return <main class={css.shelf}><div>
    <h1>Apps</h1>
    <input type="search" aria-label="アプリを検索" placeholder="アプリを検索" value={query()} onInput={e=>setQuery(e.currentTarget.value)}/>
    <nav aria-label="Apps" onKeyDown={move}>
      <For each={visible()} fallback={<p>一致するアプリはありません。</p>}>{entry =>
        <button type="button" onClick={() => open(entry)}>
          <Icon name={entry[1]}/><span>{entry[0]}</span>
          <Show when={state()[entry[2]]}>{status =>
            <small>
              <Show when={status().waiting}><span class={css.waiting}>返事待ち {status().waiting}件</span></Show>
              <Show when={status().failed}><span class={css.failed}>失敗 {status().failed}件</span></Show>
              <Show when={status().next}><span>次は{status().next}</span></Show>
            </small>}
          </Show>
        </button>}
      </For>
    </nav>
    <Show when={available()}>
      <p role="status">
        <Show when={props.online} fallback="オフラインです。状態を更新できません。">
          <Show when={actions.error() || runs.error()} fallback={actions.busy() || runs.busy() ? '状態を更新中…' : ''}>
            {[actions.error() && '案件とSNS',runs.error() && '自動化'].filter(Boolean).join('・')}の状態を更新できませんでした。
            <button type="button" class="outline" disabled={actions.busy() || runs.busy()} onClick={reload}>再試行</button>
          </Show>
        </Show>
      </p>
    </Show>
  </div></main>;
}
