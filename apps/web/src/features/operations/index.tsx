import { createMemo, lazy, Loading, Match, Show, Switch } from 'solid-js';

import { autonomous, type ScreenProps } from '../../platform';
import css from './dots.module.css';
import { createDots } from './dots';
import { Frame, tabs } from './Frame';

// AoiDotsと話している間は、ほかのタブの画面を読み込まない。
const DeskTab = lazy(() => import('./DeskTab'));
const ConfirmTab = lazy(() => import('../apps/review/ConfirmTab'));
const WorkTab = lazy(() => import('../apps/opportunities/WorkTab'));
const SnsTab = lazy(() => import('../apps/sns/SnsTab'));

function Work(props: ScreenProps) {
  const dots = createDots(props);
  return <Frame title={tabs[dots.tab()]} drawer={!!props.dotsDrawer} online={props.online}>
    <Loading on={dots.tab()} fallback={<div class={css.body}><p class={css.dimt} role="status">読み込み中…</p></div>}>
      <Switch>
        <Match when={dots.tab() === 'desk'}><DeskTab screen={props} dots={dots} /></Match>
        <Match when={dots.tab() === 'confirm'}><ConfirmTab screen={props} dots={dots} /></Match>
        <Match when={dots.tab() === 'work'}><WorkTab screen={props} dots={dots} /></Match>
        <Match when={dots.tab() === 'sns'}><SnsTab screen={props} dots={dots} /></Match>
      </Switch>
    </Loading>
  </Frame>;
}

export default function Screen(props: ScreenProps) {
  const manual = createMemo(() => props.capabilities?.profile === 'personal' && props.capabilities.features.autonomous_agent_runtime === false);
  return <Show when={autonomous(props.capabilities) || manual()} fallback={<p role="alert" class={css.none}>この環境ではAoiDotsの画面を利用できません。</p>}>
    <Work {...props} />
  </Show>;
}
