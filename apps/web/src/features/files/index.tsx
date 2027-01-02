import { createEffect, createMemo, createSignal, lazy, onSettled, Show } from 'solid-js';
import { message, remoteAllowed, type ScreenProps } from '../../platform';
import { Glyph } from './Controls';
import Explorer, {type SidebarState} from './Explorer';
import { LocationsMenu } from './LocationsMenu';
import Photos from './Photos';
import { address, locationFromRoute, sourceRoot } from './locations';
import css from './files.module.css';

const Made = lazy(() => import('./Made'));

export default function Screen(props: ScreenProps) {
  return <Show when={props.route.section === 'made'} fallback={<Browser {...props}/>}>
    <Show when={props.work} keyed>{work => <Made work={work} navigate={props.navigate} online={props.online}/>}</Show>
  </Show>;
}

function Browser(props: ScreenProps) {
  const [menu, setMenu] = createSignal(false);
  const gallery = createMemo(() => props.route.sub === 'photos' || props.route.sub === 'albums');
  const target = createMemo(() => {
    try {
      if (gallery()) return { error: '', location: undefined };
      if (props.route.sub === 'remote' && !remoteAllowed(props)) {
        return {error: '外部サーバーへの接続が許可されていません。', location: undefined};
      }
      return { error: '', location: locationFromRoute(props.route, props.user) };
    } catch (reason) {
      return { error: message(reason), location: undefined };
    }
  });
  // Only the logical path is retained. Each tab change rechecks the server grant.
  const paths = new Map<string,string>();
  const sidebar:SidebarState={};
  let lastProject = '';
  let ownerTab: 'user'|'workspace'|undefined;
  function returnHome() {
    if (ownerTab === 'workspace' && lastProject) {
      props.navigate('files',sourceRoot({kind:'workspace',id:lastProject}),'workspace');
    } else if (ownerTab === 'user') props.navigate('files');
    else props.navigate('files','__drives__','host');
  }
  createEffect(() => ({location:target().location, id:props.route.id}), ({location,id}) => {
    if (!location || !['workspace','user'].includes(location.source.kind)) return;
    if (id?.startsWith(sourceRoot(location.source)) || location.source.kind === 'user')
      paths.set(sourceRoot(location.source), location.file ? address(location.source,location.path) : id ?? '');
    if (location.source.kind === 'workspace') {
      ownerTab = 'workspace';
      lastProject = location.source.id;
    } else ownerTab = 'user';
  });
  function switchTab(project: boolean) {
    if (project) {
      const current = target().location?.source;
      const id = current?.kind === 'workspace' ? current.id : props.projectId || lastProject;
      if (!id) { setMenu(true); return; }
      const root = sourceRoot({kind:'workspace',id});
      props.navigate('files', paths.get(root) || root,'workspace');
    } else {
      const id = props.user?.id;
      const saved = id && paths.get(sourceRoot({kind:'user',id}));
      if (saved) props.navigate('files',saved,'user');
      else props.navigate('files');
    }
  }
  onSettled(() => {
    function cycle(event:KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || !event.ctrlKey ||
        event.altKey || event.metaKey || event.shiftKey || document.querySelector('dialog[open]') || gallery()) return;
      if (!['ArrowLeft','ArrowRight'].includes(event.key)) return;
      if (event.target instanceof Element && event.target.closest('input,textarea,select,[contenteditable]')) return;
      event.preventDefault();
      if (!event.repeat) switchTab(target().location?.source.kind !== 'workspace');
    }
    window.addEventListener('keydown',cycle);
    return () => window.removeEventListener('keydown',cycle);
  });
  // Remount on authority changes so selection, transfer tokens, drafts and decoded
  // images never survive a switch of account, project, managed root or album.
  const scopeKey = createMemo(() => {
    const current = target().location;
    const scope = current ? sourceRoot(current.source) || current.source.kind : [props.route.sub, props.route.id].join(':');
    return [props.user?.id, scope].join('/');
  });
  return <section class={css.screen} aria-label={gallery() ? '写真' : 'ファイル'}>
    <div class={css.header}>
      <div class={css.tabs}>
        <Show when={gallery()} fallback={<>
          <button aria-current={target().location?.source.kind === 'workspace' ? 'page' : undefined}
            title="プロジェクトのファイル（Ctrl＋← / →）" onClick={() => switchTab(true)}>
            <Glyph name="folder"/>プロジェクトのファイル
          </button>
          <button aria-current={target().location?.source.kind === 'user' ? 'page' : undefined}
            title="自分のファイル（Ctrl＋← / →）" onClick={() => switchTab(false)}>
            <Glyph name="folder"/>自分のファイル
          </button>
        </>}>
          <button aria-current={props.route.sub === 'photos' && !props.route.id ? 'page' : undefined}
            onClick={() => props.navigate('files', undefined, 'photos')}><Glyph name="image"/>すべての写真</button>
          <button aria-current={props.route.sub === 'albums' || (gallery() && props.route.id) ? 'page' : undefined}
            onClick={() => props.navigate('files', undefined, 'albums')}><Glyph name="grid"/>アルバム</button>
        </Show>
      </div>
      <span class={css.spacer}/>
      <Show when={!gallery()}>
        <button aria-expanded={menu()?'true':'false'} class="icon" aria-label="保存先" title="保存先を切り替える" onClick={() => setMenu(!menu())}>
          <Glyph name="storage"/>
        </button>
      </Show>
    </div>
    <Show when={scopeKey()} keyed>{_scope =>
      <Show when={!gallery()} fallback={<Photos {...props}/>}>
        <Show when={target().location} fallback={
          <div class={css.empty}><p role="alert">{target().error}</p>
            <button class="outline" onClick={() => props.navigate('files')}>マイファイルを開く</button>
          </div>
        }>{location => <Explorer sidebar={sidebar} nav={props} location={location()} returnHome={returnHome}/>}</Show>
      </Show>}
    </Show>
    <Show when={menu()}><LocationsMenu nav={props} close={() => setMenu(false)}/></Show>
  </section>;
}
