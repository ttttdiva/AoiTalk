import { createEffect, lazy, Loading, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { Icon } from '../../../Icon';
import type { ScreenProps } from '../../../platform';
import { PanelSplit } from '../../../shell/PanelSplit';
import { Skeleton } from '../Skeleton';
import { createView, type View } from './view';
import css from './Overview.module.css';

const Overview = lazy(async () => ({ default: (await import('./Overview')).Overview }));

/** 今動いている件数。押すと「実行中・タイムライン・ログ」を開閉する。 */
export function Entrance(props: { view: View }) {
  return <button type="button" class={css.entrance} aria-expanded={props.view.open() ? 'true' : 'false'} title="実行中・タイムライン・ログ" onClick={() => props.view.toggle()}>
    <span>実行中 {props.view.running()}件</span><Icon name="reports" />
  </button>;
}

/** 会話・カンバン・仕事のチャットの右に、すべてのチャットの流れを並べる。画面を移っても、開閉と選んだ表示は変えない。
 * 幅が足りない所では、左の画面と入れ替えて出す。 */
export function Beside(props: { screen: ScreenProps; children: (view: View) => JSX.Element }) {
  let box!: HTMLDivElement;
  const view = createView(props);
  view.watch(() => box);
  const drawer = () => !!props.screen.dotsDrawer;
  createEffect(() => props.screen.route.section + '/' + (props.screen.route.id ?? '') + '/' + (props.screen.route.sub ?? ''), (place, before) => {
    if (before !== undefined && place !== before && !drawer()) view.reveal();
  });
  return <div ref={box} class={css.beside} data-wide={view.wide() ? '' : undefined} data-drawer={drawer() ? '' : undefined}>
    <div class={css.talk} hidden={view.open() && !view.wide()}>
      <Show when={drawer() && props.screen.work}><Entrance view={view} /></Show>
      {props.children(view)}
    </div>
    <Show when={view.open()}>
      <Show when={view.wide()}><PanelSplit edge="start" storageKey="aoitalk:panel-width:work-overview" label="仕事の流れの幅"
        variable="--overview-width" min={340} initial={480} max={1100} reserve={480} /></Show>
      <Loading fallback={<div class={css.pane}><Skeleton /></div>}>
        <Overview screen={props.screen} view={view} shown={props.screen.dotsDrawer !== 'closed'} />
      </Loading>
    </Show>
  </div>;
}
