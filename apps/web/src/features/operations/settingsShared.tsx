import { Show } from 'solid-js';
import type { JSX } from '@solidjs/web';

import css from './dots.module.css';
import type { ScreenProps } from '../../platform';
import { PaneHead, PaneScroll } from './Frame';
import { clock, isToday, moment } from './domain';
import { ReadState } from './shared';
import type { Saved } from './settingsStore';

export const items = {
  selection: '担当の選び方', providers: 'プロバイダー', models: '利用モデル', skills: '学んだスキル', automation: '自動化', resources: 'リソース',
  connections: '外部連携', advanced: '詳細設定',
} as const;
export type Item = keyof typeof items;
export type Go = (item?: Item, key?: string) => void;
/** 設定の各項目に渡すもの。id は、その項目の中で開いている対象。 */
export interface ItemProps { screen: ScreenProps; id: string | undefined; go: Go }

/** 今日なら時刻、それ以外は月日と時刻。 */
export const when = (at?: string | null) => at ? isToday(at) ? clock(at) : [moment(at), clock(at)].filter(Boolean).join(' ') : '';

/** 読み込みと保存の状態。値を1度読めた後は、読み直しの間も画面を消さない。 */
export function StoreState<T>(props: { store: Saved<T> }) {
  return <>
    <ReadState busy={props.store.loading()} error={props.store.loadError()} retry={() => void props.store.reload()} present={props.store.data() !== undefined} />
    <Show when={props.store.error()}><p class={[css.none, css.bd]} role="alert">{props.store.error()}</p></Show>
  </>;
}

/** 右の詳細。狭い画面では、戻るボタンで中央に戻る。 */
export function SettingsPane(props: { item: Item; path?: string | undefined; title: string; go: Go; close?: boolean | undefined; children: JSX.Element }) {
  return <>
    <PaneHead back={items[props.item]} onBack={() => props.go(props.item)} path={['設定', items[props.item], props.path ?? props.title]}
      title={props.title} close={props.close ? () => props.go(props.item) : undefined} />
    <PaneScroll>{props.children}</PaneScroll>
  </>;
}

export const adminOnly = '変更権限なし';
export function Note(props: { children: JSX.Element }) { return <p class={css.dimt}>{props.children}</p>; }
