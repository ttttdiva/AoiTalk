import { For, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';

import css from './dots.module.css';

/** 狭い画面とサイドバーで表示する欄。広い画面では3つとも並ぶ。 */
export type Level = 'list' | 'main' | 'sub';
export const tabs = { desk: 'AoiDots', confirm: '確認', work: '案件探し', sns: 'SNS' } as const;
export type Tab = keyof typeof tabs;

export function Frame(props: {
  title: string; drawer?: boolean; online: boolean; children: JSX.Element;
}) {
  return <section class={css.app} data-drawer={props.drawer ? '' : undefined} aria-label={props.title}>
    <Show when={!props.drawer || !props.online}><header class={css.head}>
      <Show when={!props.drawer}><h1>{props.title}</h1></Show>
      <Show when={!props.online}><span class={css.live} role="status">オフライン</span></Show>
    </header></Show>
    {props.children}
  </section>;
}

/** 左の一覧、中央、右の詳細。reader の時は中央を細い索引にし、残りの幅を右の長文に使う。 */
export function Body(props: { level: Level; reader?: boolean; list: JSX.Element; main: JSX.Element; pane?: JSX.Element }) {
  return <div class={css.body} data-level={props.level} data-reader={props.reader ? '' : undefined}>
    <section class={css.list} aria-label="一覧">{props.list}</section>
    <section class={css.main} aria-label="本体">{props.main}</section>
    <section class={css.pane} aria-label="詳細">{props.pane}</section>
  </div>;
}

function Path(props: { path: string[] }) {
  return <p class={css.path}><For each={props.path}>{(name, i) => <>{i() ? <i>›</i> : null}{name}</>}</For></p>;
}

export function MainHead(props: {
  back: string; onBack: () => void; path?: string[]; title: string; status?: string | undefined; action?: JSX.Element;
}) {
  return <div class={css.mh}><div class={css.col}>
    <button type="button" class={css.back} onClick={() => props.onBack()}>‹ {props.back}</button>
    <Show when={props.path}>{path => <Path path={path()} />}</Show>
    <div class={css.headRow}><h2>{props.title}</h2>{props.action}</div>
    <Show when={props.status}><p class={css.status}>{props.status}</p></Show>
  </div></div>;
}

/** 右の詳細の見出し。close がある時だけ、広い画面で最初の表示に戻る×を出す。 */
export function PaneHead(props: {
  back: string; onBack: () => void; path?: string[]; title: string; action?: JSX.Element; close?: (() => void) | undefined; children?: JSX.Element;
}) {
  return <div class={css.ph}>
    <button type="button" class={css.back} onClick={() => props.onBack()}>‹ {props.back}</button>
    <Show when={props.path}>{path => <Path path={path()} />}</Show>
    <div class={css.headRow}>
      <h2>{props.title}</h2>
      {props.action}
      <Show when={props.close}>{close =>
        <button type="button" class={css.x} aria-label="閉じる" title="閉じる" onClick={() => close()()}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"
            stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" /></svg>
        </button>}
      </Show>
    </div>
    {props.children}
  </div>;
}

export function MainScroll(props: { children: JSX.Element }) {
  return <div class={css.scroll}><div class={[css.col, css.ct]}>{props.children}</div></div>;
}
export function PaneScroll(props: { children: JSX.Element }) {
  return <div class={css.scroll}><div class={css.pb}>{props.children}</div></div>;
}
