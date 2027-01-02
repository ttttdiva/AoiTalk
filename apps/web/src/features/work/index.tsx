import { createMemo, lazy, Loading, Match, Switch } from 'solid-js';
import type { ScreenProps } from '../../platform';
import Chat from '../chat';
import Board from './Board';
import ChatScreen from './ChatScreen';
import { Skeleton } from './Skeleton';
import { Beside } from './overview/Beside';
import list from './List.module.css';

const Resident = lazy(async () => ({default:(await import('../operations/DeskTab')).ResidentScreen}));

function Pane(props:ScreenProps & {openList?:(()=>void)|undefined}) {
  return <Beside screen={props}>{view=><Loading fallback={<Skeleton/>}>
    <Switch fallback={<ChatScreen {...props} view={view}/>}>
      <Match when={props.route.section==='desk'}><Resident {...props} view={view}/></Match>
    </Switch>
  </Loading>}</Beside>;
}

export default function WorkScreen(props:ScreenProps) {
  const route=createMemo(()=>props.route.section==='operations'?{section:'desk'}:props.route);
  return <Switch fallback={<Chat {...props} route={route()} pane={Pane}/>}>
    <Match when={!props.work && props.route.section!=='chat'}><Skeleton/></Match>
    <Match when={props.route.section==='board'}>
      <main class={list.board}><Beside screen={props}>{view=><Board {...props} view={view}/>}</Beside></main>
    </Match>
  </Switch>;
}
