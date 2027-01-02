import { createEffect, onSettled, Show, untrack } from 'solid-js';
import type { ScreenProps } from '../../platform';
import type { ChatRow } from './api';
import css from './work.module.css';
import list from './List.module.css';
const names={queued:'空き待ち',running:'進行中',blocked:'返事がいる',done:'完了',failed:'失敗',cancelled:'止めた'};
export const stopped = (row:ChatRow) => row.status==='blocked' && !row.asks;

export const word = (row:ChatRow, paused?:boolean) => stopped(row)?'止まっている':
  row.status==='queued' && (paused ?? row.paused)?'一時停止中':names[row.status];

export type MarkState = 'running'|'ready'|'waiting'|'resting'|'asking'|'halted'|'done'|'failed'|'stopped';
/** 状態の印。色だけでなく形で分け、進行中と待ちの物だけが動く。 */
export function StateMark(props:{state:MarkState;title?:string|undefined}) {
  const is=(...states:MarkState[])=>states.includes(props.state);
  return <span class={css.mark} data-state={props.state} title={props.title} aria-hidden="true">
    <svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <Show when={is('running')}><circle cx="9" cy="9" r="6.6" opacity=".25"/><path data-part="turn" d="M9 2.4a6.6 6.6 0 0 1 6.6 6.6"/></Show>
      <Show when={is('ready')}><circle data-part="slow" cx="9" cy="9" r="6.4" stroke-dasharray="2.2 4.5"/></Show>
      <Show when={is('waiting')}><g data-part="glass" stroke-width="1.7">
        <path d="M4.6 2.6h8.8M4.6 15.4h8.8M5.7 2.8c0 3.4 2.2 4.4 3.3 6.2 1.1-1.8 3.3-2.8 3.3-6.2M5.7 15.2c0-3.4 2.2-4.4 3.3-6.2 1.1 1.8 3.3 2.8 3.3 6.2"/>
        <path d="M7.4 14.2h3.2" stroke-width="2.2"/></g></Show>
      <Show when={is('resting')}><path data-part="breath" d="M14.6 10.7A6.2 6.2 0 1 1 7.3 3.4a5 5 0 0 0 7.3 7.3z"/></Show>
      <Show when={is('asking')}><path data-part="beat" d="M4.4 3.4h9.2a1.6 1.6 0 0 1 1.6 1.6v5.4a1.6 1.6 0 0 1-1.6 1.6H9.2l-3.4 2.8V12H4.4a1.6 1.6 0 0 1-1.6-1.6V5a1.6 1.6 0 0 1 1.6-1.6z"/></Show>
      <Show when={is('halted')}><path d="M6.6 4.4v9.2M11.4 4.4v9.2"/></Show>
      <Show when={is('done')}><path d="M3.8 9.6l3.5 3.5 7-7.4"/></Show>
      <Show when={is('failed')}><path d="M5 5l8 8M13 5l-8 8"/></Show>
      <Show when={is('stopped')}><circle cx="9" cy="9" r="6.4"/><path d="M7.2 7.2h3.6v3.6H7.2z" fill="currentColor" stroke-width="1.2"/></Show>
    </svg>
  </span>;
}
export const markOf = (row:ChatRow,paused?:boolean):MarkState => stopped(row) || row.status==='queued' && (paused ?? row.paused)?'halted':
  ({queued:'waiting',running:'running',blocked:'asking',done:'done',failed:'failed',cancelled:'stopped'} as const)[row.status];

export function Status(props:{row:ChatRow;paused?:boolean|undefined}) {
  return <span class={css.status} data-state={props.row.status}>{word(props.row,props.paused)}</span>;
}

export function summary(row:ChatRow, paused?:boolean) {
  if (row.status==='cancelled') return names.cancelled;
  if (row.status!=='queued') return row.line;
  if (paused ?? row.paused) return '一時停止中';
  return row.paused ? '開始を待っています' : row.line;
}

export function watchLimits(props:{screen:ScreenProps}) {
  const refresh=()=>{if (props.screen.online) void props.screen.work?.updateLimits();};
  createEffect(()=>[props.screen.work,props.screen.online],()=>untrack(refresh));
  onSettled(()=>{
    window.addEventListener('focus',refresh);
    return ()=>window.removeEventListener('focus',refresh);
  });
}

export function Resume(props:{screen:ScreenProps}) {
  const work=()=>props.screen.work!;
  watchLimits(props);
  return <div class={list.pause}>
    <span>仕事を一時停止中</span>
    <Show when={work().limits()?.can_update}>
      <button class="outline" disabled={!props.screen.online || work().updating()} title="待っている仕事をすべて再開"
        onClick={()=>void work().updateLimits({paused:false})}>{work().updating()?'更新中…':'再開'}</button>
    </Show>
    <Show when={work().limitsError()}><span role="alert">{work().limitsError()}
      <button disabled={!props.screen.online || work().updating()} onClick={()=>void work().updateLimits()}>再試行</button>
    </span></Show>
  </div>;
}
