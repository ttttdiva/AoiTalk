import { createEffect, onSettled, Show } from 'solid-js';
import { Icon } from '../../Icon';
import type { ScreenProps } from '../../platform';
import { followCentre } from './centre';
import { Composer, NewChat } from './Composer';
import { Failed } from './Failed';
import { Members, Waiting } from './Members';
import { Messages } from './Messages';
import { Skeleton } from './Skeleton';
import { Resume } from './Status';
import { Entrance } from './overview/Beside';
import type { View } from './overview/view';
import css from './Messages.module.css';

export default function ChatScreen(props: ScreenProps & { openList?: (() => void) | undefined; view: View }) {
  const fresh = () => !props.route.id || props.route.id === 'new';
  return <Show when={props.work?.chat(props.route.id || 'new')} keyed>{chat => {
    let pane!: HTMLElement;
    onSettled(() => followCentre(pane));
    createEffect(() => chat.detail()?.project_id, id => { if (id) props.followProject?.(id); });
    return <section ref={pane} class={css.screen} aria-label="仕事のチャット">
      <Show when={!chat.detail()}><div class={css.lead}>
        <Show when={props.openList}>
          <button class="icon" aria-label="一覧を開く" title="一覧を開く" onClick={() => props.openList?.()}><Icon name="back"/></button>
        </Show>
        <Entrance view={props.view}/>
      </div></Show>
      <Show when={chat.error()}><Failed reason={chat.error()} retry={chat.reload}/></Show>
      <Show when={!fresh() && !chat.detail() && chat.loading()}><Skeleton/></Show>
      <Show when={chat.detail()}>
        <Members screen={props} chat={chat} openList={props.openList} view={props.view}/>
        <Messages screen={props} chat={chat}><Waiting screen={props} chat={chat}/></Messages>
      </Show>
      <Show when={fresh()}><div class={css.start}><NewChat {...props}/></div></Show>
      <Show when={chat.detail()}><div class={css.bottom}>
        <Show when={chat.detail()?.status==='queued' && (props.work?.paused() ?? chat.detail()?.paused)}>
          <Resume screen={props}/>
        </Show>
        <Composer {...props} chat={chat}/>
      </div></Show>
    </section>;
  }}</Show>;
}
