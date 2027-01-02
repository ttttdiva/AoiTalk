import { SubNav, groupFor, hasContext, hasRanges, hasTabs } from './SubNav';
import { taskViewRoute } from '../features/tasks/taskViewRoute';
import { screenRoute } from './routes';
import { createWork, type Work } from '../features/work/store';
import { listen } from '../features/work/live';
import { currentRef } from '../features/work/refs';
import { PointMenu, startPointing, stopPointing } from '../features/work/point';
import { Side, side } from '../features/work/Side';
import { stableId } from '../stableId';
import { UploadProvider } from '../features/files/Uploads';
import { DownloadProvider } from '../features/files/Downloads';
import { persona } from './persona';
import { showFeedback } from './copyFeedback';
import { hasOpenModal, showDropdown, showModal } from './layers';
import { dynamic } from '@solidjs/web';
import {
  createEffect, createMemo, createSignal, untrack, Errored, For, lazy, Loading, onSettled, Show, type Component,
} from 'solid-js';

import { Brand, Icon } from '../Icon';
import { askPushOnce, installNoticeListener, pushAllowed } from '../features/notifications/push';
import { installRooms, lookAt, unreadPosts } from '../features/notifications/rooms';
import { Appearance } from '../Auth';
import { api, apiUrl, json, autonomous, externalFiles, message, type Capabilities, type Route, type ScreenProps, type WorkspaceUser } from '../platform';
import { routeState, currentRoute, routeUrl, railTitle, shortcutFor, featureFor, hashFor, navigation, primaryPages, utilityPages, readRoute, routeTitle, type NavItem } from './routes';
import { HeaderStatus } from './HeaderStatus';
import { NotificationsMenu } from './NotificationsMenu';
import { moveNavigationFocus } from './navigationFocus';
import { PasswordForm } from './Identity';
import { Places, Jump, type Command } from './Tools';
import { updateBrand } from './branding';
import ScopePicker, { choices, type Groups, type Picker } from './ScopePicker';
import type {Project,Space} from '../features/tasks/model';
import { rememberProject, initialChoice, lastProjects, choiceScope, type Choice } from './projectChoice';
import styles from './shell.module.css';

const { PetProvider } = persona;
type Module = {default: Component<ScreenProps>};
const modules = import.meta.glob<Module>(['../features/*/index.tsx', '!../features/personal*/index.tsx',
  '!../features/characters/index.tsx', '!../features/operations/index.tsx', '!../features/work/index.tsx', '!../features/model-lab/index.tsx']);
// edition:personal begin personal
if (import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise') {
  Object.assign(modules, import.meta.glob<Module>(['../features/personal*/index.tsx','../features/characters/index.tsx',
    '../features/operations/index.tsx','../features/work/index.tsx','../features/model-lab/index.tsx']));
}
// edition:personal end personal
const personal = (section:string) => ['personal','personal-agent','characters','model-lab'].includes(section);
const screens = new Map(Object.entries(modules).map(([path, loader]) => [path.split('/')[2], lazy(loader)]));

function missing() {
  return <div class="centered" role="alert">この画面は利用できません。</div>;
}

type ShellProps = {
  user: WorkspaceUser;
  capabilities: Capabilities;
  onLogout: () => void;
  onPasswordChanged: () => void;
};

const Restart = lazy(() => import('./Restart'));
const DailyCapture = lazy(() => import('../features/docs/DailyCapture'));
const PageSwitcher = lazy(() => import('./PageSwitcher'));
const QuickTask = lazy(() => import('./QuickTask'));
const Meeting = lazy(()=>import('../features/docs/MeetingImport').then(module=>({default:module.MeetingImport})));
const Clip = lazy(() => import('../features/docs/ClipPanel').then(module => ({default: module.ClipPanel})));
import { Snippets, parseSnippets, type Snippet, type SnippetStatus } from './Snippets';
const MemoPad = lazy(() => import('./MemoPad'));
const Shortcuts = lazy(() => import('./Shortcuts'));
const LicenseDialog = lazy(() => import('./LicenseDialog').then(module => ({default: module.LicenseDialog})));
type Overlay = 'keys' | 'capture' | 'pages' | 'restart' | 'status' | 'jump' | 'places' | 'task' | 'clip' | 'licenses' | null;

export default function Shell(props: ShellProps) {
  const enabled = untrack(()=>autonomous(props.capabilities));
  const demo = import.meta.env.DEV && new URLSearchParams(location.search).get('fake')==='1';
  const [work,setWork] = createSignal<Work|undefined>(()=>enabled && !demo ? createWork(props.user.id) : undefined);
  const [route, setRoute] = createSignal<Route>(()=>allowedRoute(currentRoute(props.user.id),false));
  const [narrow,setNarrow] = createSignal(false);
  const [compact, setCompact] = createSignal(true);
  const [lastChat,setLastChat]=createSignal<Route>(untrack(()=>
    groupFor(route())==='chat'?route():{section:enabled?'work':'chat'}));
  let dotsOrigin: Route | undefined;
  const inThread=()=>narrow() && (section()==='desk' || !!route().id && ['work','chat'].includes(section()));
  function backToList() {
    if (section()==='desk') go(dotsOrigin??{section:'chat'},true);
    else go({section:enabled?'work':section()},true);
  }
  const [deskRoute, setDeskRoute] = createSignal<Route>();
  const [deskOpen, setDeskOpen] = createSignal(false);
  let previousDeskFocus: HTMLElement | undefined;
  let desk!: HTMLDialogElement;
  const Desk = screens.get('operations') ?? missing;

  function focusWork(explicit = false) {
    if (!content) return;
    if (explicit) {
      content.dataset.skipFocus = 'true';
      content.focus();
    } else {
      delete content.dataset.skipFocus;
      content.focus({ preventScroll: true });
    }
  }

  function restoreDeskFocus() {
    const target = previousDeskFocus?.isConnected ? previousDeskFocus : undefined;
    previousDeskFocus = undefined;
    onSettled(() => {
      if (target) target.focus({ preventScroll: true });
      else focusWork(false);
    });
  }

  function closeDesk(restoreFocus = true) {
    // A synchronous close event must not restore focus a second time.
    setDeskOpen(false);
    if (desk?.open) {
      if (typeof desk.close === 'function') desk.close();
      else desk.removeAttribute('open');
    }
    if (restoreFocus && previousDeskFocus) restoreDeskFocus();
    else previousDeskFocus = undefined;
  }

  function openDesk() {
    if (!desk) return;
    previousDeskFocus = document.activeElement instanceof HTMLElement ? document.activeElement : undefined;
    if (!deskRoute() || deskRoute()?.id) setDeskRoute({ section: 'operations' });
    setDeskOpen(true);
    if (!desk.open) showModal(desk, 'drawer');
  }

  function toggleDots() {
    if (!enabled) return;
    if (section()==='desk') backToList();
    else if (desk?.open || deskOpen()) closeDesk();
    else openDesk();
  }

  // From the Chat tab, Alt+Shift+D (and the chat header's AoiDots button) always
  // opens AoiDots itself full-screen. It must not be affected by whatever the
  // drawer last showed — a selected card/tab in deskRoute — or by whether the
  // drawer happens to be open now, which toggleDots would treat as "close it".
  function openDotsFromChat() {
    if (!enabled) return;
    if (section()==='desk') { backToList(); return; }
    setDeskRoute({ section: 'operations' });
    navigate('desk');
  }

  function deskNavigate(targetSection: string, id?: string, sub?: string) {
    if (targetSection === 'operations' && (!id || ['confirm','sns','settings','opportunities'].includes(id))) {
      setDeskRoute({ section: targetSection, ...(id && { id }), ...(sub && { sub }) });
      return;
    }
    if (navigate(targetSection, id, sub) && (desk?.open || deskOpen())) closeDesk(false);
  }

  function expandDesk() {
    const target = deskRoute() ?? { section: 'operations' };
    closeDesk(false);
    navigate(target.section,target.id,target.sub);
  }

  // 右側サイドバーが開いた時、AoiDotsとの会話の入力欄へ自動でフォーカスを移す。
  createEffect(() => deskOpen() && !deskRoute()?.id, shouldFocus => {
    if (!shouldFocus) return;
    const initial = document.activeElement;
    function focusComposer() {
      if (!desk?.open || (document.activeElement !== initial && document.activeElement !== document.body &&
          !desk.contains(document.activeElement))) return true;
      const field = desk.querySelector<HTMLTextAreaElement>('textarea[name=resident_message]');
      if (!field || field.closest('[hidden]')) return false;
      field.focus({ preventScroll: true });
      // カンバンやカードを出したまま閉じていた時は、会話の欄に戻ってから移す。
      return document.activeElement === field;
    }
    if (focusComposer()) return;
    const observer = new MutationObserver(() => {
      if (focusComposer()) observer.disconnect();
    });
    observer.observe(desk, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-level'] });
    return () => observer.disconnect();
  });
  const [tabsOpen,setTabsOpen]=createSignal(false);
  let threadButton!:HTMLButtonElement;
  const actionAnchor=()=>inThread() && section()!=='work'?threadButton:accountButton;
  let tabButton!:HTMLButtonElement, tabPanel!:HTMLDialogElement;
  createEffect(tabsOpen,open=>{
    if(!open)return;
    const close=showDropdown(tabPanel,tabButton);
    (tabPanel.querySelector<HTMLElement>('[aria-current]')??tabPanel.querySelector('a'))?.focus();
    return close;
  });
  const [notificationsOpen, setNotificationsOpen] = createSignal(false);
  const [network, setNetwork] = createSignal(navigator.onLine !== false);
  const [reachable,setReachable]=createSignal(true);
  const online=()=>network() && reachable();
  const [choice, setChoice] = createSignal<Choice>();
  let chosen = false;
  const [picker,setPicker]=createSignal<Picker>();
  const [scopeData,setScopeData]=createSignal<{spaces:Space[];projects:Project[]}>();
  const [scopeBusy,setScopeBusy]=createSignal(false);
  const [scopeError,setScopeError]=createSignal('');
  const groups=createMemo(()=>{
    const data=scopeData();
    const selected=choice();
    const recent=lastProjects(props.user.id);
    if(selected)recent[selected.space.id]=selected.project.id;
    return choices(data?.spaces??[],data?.projects??[],recent);
  });
  let scopeRequest:Promise<Groups>|undefined;
  let scopeUpdated=0;
  let shortcutIntent=0;
  const scopeController=new AbortController();
  /** An open project or space decides the header, also when it was reached by a link or the back button. */
  function openedChoice(target:Route,data:Groups,base=choice()):Choice|undefined {
    if(!hasRanges(target.section))return;
    const scope=target.section==='projects' ? target.id??target.sub : target.sub;
    if(!scope || scope==='space:none' || scope==='space:shared')
      return base && {space:base.space,project:base.project,whole:true,all:true};
    for(const group of data) {
      const project=group.rows.find(p=>p.id===scope);
      if(project)return {space:group.space,project};
      if(scope==='space:'+group.space.id)
        return {space:group.space,project:group.rows.find(p=>p.id===base?.project.id)??group.selected,whole:true};
    }
  }
  function loadScopes(force=false) {
    if(scopeRequest)return scopeRequest;
    if(!force && scopeData() && Date.now()-scopeUpdated<60000)return Promise.resolve(groups());
    const actor=props.user.id, signal=scopeController.signal;
    setScopeBusy(true);setScopeError('');
    scopeRequest=(async()=>{
      const {projects}=await api<{projects:Project[]}>('/api/projects',{signal});
      const available=projects.filter(p=>p.space_id && p.is_participating!==false);
      const {spaces}=available.length ? await api<{spaces:Space[]}>('/api/spaces',{signal}) : {spaces:[]};
      if(signal.aborted || props.user.id!==actor)return [];
      const data=choices(spaces,projects,lastProjects(actor));
      setScopeData({spaces,projects});scopeUpdated=Date.now();
      const current=choice();
      const fileId=route().section==='files'?/^_projects\/project_([^/]+)/.exec(route().id??'')?.[1]:undefined;
      const desired=fileId ?? current?.project.id;
      const group=desired?data.find(g=>g.rows.some(p=>p.id===desired)):undefined;
      const base=group?{space:group.space,project:group.rows.find(p=>p.id===desired)!,
        ...(current?.whole && current.space.id===group.space.id && {whole:true,...(current.all && {all:true})})}:initialChoice(actor,data);
      if(!chosen || current)setChoice(openedChoice(route(),data,base)??base);
      return data;
    })().catch(reason=>{
      if(!signal.aborted)setScopeError(message(reason));
      return [];
    }).finally(()=>{scopeRequest=undefined;setScopeBusy(false);});
    return scopeRequest;
  }
  async function refreshScopes() {
    // A request started before the color was saved may still contain the old value.
    if(scopeRequest)await scopeRequest;
    if(!scopeController.signal.aborted)await loadScopes(true);
  }
  function showPicker(mode:Picker|undefined) {
    ++shortcutIntent;
    setPicker(mode);
    if(mode) void loadScopes();
  }
  function switchSpace(index:number) {
    const intent=++shortcutIntent;
    setPicker(undefined);
    const select=(items:Groups)=>{
      if(scopeController.signal.aborted || intent!==shortcutIntent)return;
      const item=items[index];
      if(item)choose({space:item.space,project:item.selected,whole:true});
    };
    if(scopeData() && Date.now()-scopeUpdated<60000)select(groups());
    else void loadScopes().then(select);
  }
  function followProject(id:string) {
    void loadScopes().then(data=>untrack(()=>{
      if(choice()?.project.id===id)return;
      const group=data.find(item=>item.rows.some(project=>project.id===id));
      const project=group?.rows.find(row=>row.id===id);
      if(!group || !project)return;
      const next={space:group.space,project};
      chosen=true;setChoice(next);rememberProject(props.user.id,next);
    }));
  }
  /** Choosing moves the open screen too: its list, its folder, its page, or a new conversation there. */
  function choose(value: Choice) {
    const current = route();
    const project = value.project.id;
    if (current.section === 'projects') {
      if (!(value.whole ? navigate('projects', undefined, choiceScope(value)) : navigate('projects', project))) return;
    } else if (hasRanges(current.section)) {
      if (!navigate(current.section, current.section === 'calendar' ? current.id : undefined, choiceScope(value))) return;
    } else if (current.section === 'files' && !['photos','albums'].includes(current.sub ?? '')) {
      if (!navigate('files', '_projects/project_' + project, 'workspace')) return;
    } else if (['work','chat'].includes(current.section) && current.id && current.id !== 'new' && current.sub !== 'companion' &&
        project !== choice()?.project.id) {
      if (!navigate(current.section, current.section === 'work' ? 'new' : undefined)) return;
    } else if (current.section === 'docs' && !['minutes','clips'].includes(current.sub ?? '')) {
      void import('../features/docs/projectPage').then(async docs => {
        const page = await docs.projectPage(project, scopeController.signal);
        if (page && untrack(route) === current) navigate('docs', page);
      }).catch(reason => { if (!scopeController.signal.aborted) fail(message(reason)); });
    }
    setPicker(undefined);
    ++shortcutIntent;
    chosen = true;
    setChoice(value);
    rememberProject(props.user.id,value);
    setOverlay(null);
  }
  const [memoOpen, setMemoOpen] = createSignal(false);
  function togglePad() {
    if (memoOpen()) document.querySelector<HTMLButtonElement>('[data-close-pad]')?.click();
    else setMemoOpen(true);
  }
  const [overlay, setOverlay] = createSignal<Overlay>(null);
  const [memoryQuery, setMemoryQuery] = createSignal('');
  const [avatarSrc,setAvatarSrc] = createSignal<string>();
  const [snippets, setSnippets] = createSignal<Snippet[]>();
  const [snippetsStatus, setSnippetsStatus] = createSignal<SnippetStatus>('loading');
  const [snippetsError, setSnippetsError] = createSignal('');
  let settingsController: AbortController | undefined;
  let snippetsReloading = false;
  function reloadSnippets() {
    if (snippetsReloading || !settingsController || settingsController.signal.aborted) return;
    const actor = props.user.id;
    const signal = settingsController.signal;
    snippetsReloading = true;
    setSnippetsStatus('loading');
    setSnippetsError('');
    void api<{ settings?: Record<string, unknown> }>('/api/users/me/settings', { signal }).then(data => {
      if (signal.aborted || props.user.id !== actor) return;
      const parsed = parseSnippets(data?.settings?.snippets);
      if (!parsed) {
        setSnippetsError('定型文の形式を確認できませんでした。');
        setSnippetsStatus('error');
        return;
      }
      setSnippets(parsed);
      setSnippetsError('');
      setSnippetsStatus('ready');
    }).catch(reason => {
      if (signal.aborted || props.user.id !== actor) return;
      setSnippetsError(message(reason));
      setSnippetsStatus('error');
    }).finally(() => {
      snippetsReloading = false;
    });
  }
  const library = {
    read: snippets,
    replace: (items: Snippet[]) => {
      setSnippets(items);
      setSnippetsError('');
      setSnippetsStatus('ready');
    },
    status: snippetsStatus,
    error: snippetsError,
    reload: reloadSnippets,
  };
  let avatarChanged = false;
  function showAvatar(path:string | null) {
    const prefix = '/api/users/' + encodeURIComponent(props.user.id) + '/avatar?v=';
    setAvatarSrc(path?.startsWith(prefix) ? apiUrl(path) : undefined);
  }
  function updateAvatar(path:string | null) {
    avatarChanged = true;
    showAvatar(path);
  }
  let accountButton!: HTMLButtonElement, accountPanel!: HTMLDialogElement, photo!: HTMLInputElement;
  const [accountOpen,setAccountOpen] = createSignal(false);
  const [uploading,setUploading] = createSignal(false);
  function signOut() {
    if (window.confirm('すべての端末でAoiTalkからログアウトしますか？') && canLeave()) props.onLogout();
  }
  async function uploadPhoto(file:File) {
    if (uploading() || !online()) return;
    if (file.size > 5 * 1024 * 1024) return fail('画像は5MB以下にしてください。');
    const actor=props.user.id;
    setUploading(true);
    try {
      const form=new FormData();
      form.set('file',file);
      const result=await api<{avatar_url:string|null}>('/api/users/me/avatar',{
        method:'POST',headers:{'X-AoiTalk-Avatar-Owner':actor},body:form,
      });
      if (actor===props.user.id) updateAvatar(result.avatar_url);
    } catch (error) { if (actor===props.user.id) fail(message(error)); }
    finally { setUploading(false); }
  }
  createEffect(accountOpen,open=>{
    if (!open) return;
    const close=showDropdown(accountPanel,actionAnchor(),narrow()?'bottom':'right',{maxHeight:'calc(100dvh - 64px)'});
    accountPanel.querySelector<HTMLButtonElement>('button:enabled')?.focus();
    return close;
  });
  function accountKey(event:KeyboardEvent) {
    if (event.defaultPrevented || event.isComposing || event.keyCode===229 ||
        event.ctrlKey || event.metaKey || event.altKey) return;
    if(event.target instanceof HTMLSelectElement && event.key!=='Tab')return;
    if(event.key==='?' && !event.repeat) {
      event.preventDefault();setAccountOpen(false);setOverlay('keys');return;
    }
    const rows=Array.from(accountPanel.querySelectorAll<HTMLElement>('button:enabled,select:enabled'));
    if (event.key==='Tab') {
      if(event.target===(event.shiftKey?rows[0]:rows.at(-1))) {actionAnchor().focus();setAccountOpen(false);}
      return;
    }
    const key=event.key.toLowerCase();
    const hit=rows.find(row=>row.dataset.key===key);
    if (hit) {
      event.preventDefault();event.stopPropagation();
      if (!event.repeat) hit.click();
    } else moveNavigationFocus(event,rows);
  }
  const [remoteEnabled, setRemoteEnabled] = createSignal(false);
  let preferencesChanged = false;
  const remoteOff = 'aoitalk-workspace-disable-remote';

  function changeRemote(enabled:boolean) {
    preferencesChanged = true;
    setRemoteEnabled(enabled);
    if (!enabled) {
      // Other tabs can only disable access. A grant always comes from the server in this tab.
      try { localStorage.setItem(remoteOff,stableId()); } catch { /* private storage */ }
    }
  }
  const fail = (text:string) => { showFeedback(text,{alert:true}); };
  const [captureActivated,setCaptureActivated] = createSignal(false);
  const guards = new Set<(resume?:()=>void, next?:Route) => boolean>();
  let navigationRequest=0;
  let menu!: HTMLElement;
  let content!: HTMLDivElement;
  function manual() {
    return import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' && props.capabilities.profile === 'personal' &&
      props.capabilities.features.autonomous_agent_runtime === false;
  }
  function visible(name:string) {
    if (['work','board','desk','made','work-settings'].includes(name)) return enabled;
    if (name==='automation-settings' || featureFor(name)==='operations') return enabled || manual();
    // edition:personal begin personal
    if (name === 'model-lab') return import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' &&
      props.capabilities.profile === 'personal' && props.user.role === 'admin';
    // edition:personal end personal
    return !personal(name) || (import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' &&
      props.capabilities.profile === 'personal');
  }
  function allowedRoute(target:Route,push:boolean):Route {
    if (visible(target.section)) return target;
    const section=target.section==='desk' && manual()?'sns':'today';
    if(!push)history.replaceState(null,'',routeUrl(section));
    return {section};
  }
  const nav = createMemo(() => navigation.filter(link => visible(link.key)));
  const section = createMemo(() => route().section);
  const railSection = () => groupFor(route());
  createEffect(() => [railSection(),compact()], () => {
    menu.querySelector<HTMLElement>('nav > [aria-current]')?.scrollIntoView?.({block:'nearest'});
  });
  const visiblePages = createMemo(() => new Map(nav().map(link => [link.key,link])));
  const links = (pages:readonly NavItem['key'][]) => (
    <For each={pages.map(page => visiblePages().get(page)).filter(link => link !== undefined)}>{link =>
      <a href={navUrl(link)} data-page={link.key}
        aria-keyshortcuts={link.key==='today' ? 'Control+h Control+Shift+h' : shortcutFor(link) ? 'Alt+' + shortcutFor(link) : undefined}
        title={link.key==='today' ? 'Today (Ctrl+H)' : railTitle(link) + (shortcutFor(link) ? ' (Alt+' + shortcutFor(link) + ')' : '')}
        aria-label={link.key==='today' && work()?.asks().length ? railTitle(link)+'、返事がいる '+work()!.asks().length+'件' :
          link.key==='chat' && unreadPosts() ? railTitle(link)+'、未読 '+unreadPosts()+'件' : railTitle(link)} aria-current={railSection() === link.key ? 'page' : undefined}
        onClick={event => {
          if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          go(navRoute(link), true);
        }}>
        <Icon name={link.icon} /><span>{railTitle(link)}</span>
        <Show when={link.key==='today' && work()?.asks().length}>{count=>
          <b class={styles.badge} title={'返事がいる '+count()+'件'}>{count()}</b>}
        </Show>
        <Show when={link.key==='chat' && unreadPosts()}>{count=>
          <b class={[styles.badge,styles.news]} title={'未読 '+count()+'件'}>{count()>99 ? '99+' : count()}</b>}
        </Show>
      </a>}
    </For>
  );
  const context=()=>hasContext(route());
  const [headerTools,setHeaderTools]=createSignal<HTMLElement>();
  const [conversationTitle,setConversationTitle]=createSignal('');
  createEffect(()=>section()==='chat' ? route().id : undefined, room=>lookAt(room));
  createEffect(()=>inThread() && section()==='chat' && route().id, id=>{
    setConversationTitle('');
    if(!id)return;
    const update=()=>setConversationTitle(content.querySelector('h2[title][aria-label]')?.getAttribute('title')??'');
    const observer=new MutationObserver(update);
    observer.observe(content,{childList:true,subtree:true,attributes:true,attributeFilter:['title']});
    update();
    return ()=>observer.disconnect();
  });
  const mobileTitle=()=>{
    if (section()==='chat' && conversationTitle()) return conversationTitle();
    return railSection()==='chat' && !inThread()?'チャット':routeTitle(section());
  };
  const Current = dynamic(() => {
    if (!visible(section())) return missing;
    if (enabled && (section()==='chat' || section()==='desk')) return screens.get('work') ?? missing;
    return screens.get(featureFor(section())) ?? missing;
  });

  function registerGuard(fn: (resume?:()=>void, next?:Route) => boolean) {
    guards.add(fn);
    return () => { guards.delete(fn); };
  }

  function canLeave(resume?:()=>void, next?:Route) {
    return [...guards].every(guard => guard(resume, next));
  }

  // Direct links have no in-app origin. Escape must never close the browser
  // tab or jump to another site. Retain the route that opened each utility.
  const utility = (r:Route) => r.section==='notifications' || (r.section==='settings' && r.id==='runtime');
  let utilityOrigin: Route | undefined;
  function go(next: Route, push: boolean, query = '') {
    next=allowedRoute(next,push);
    const request=++navigationRequest;
    const previous = route();
    const previousUrl = routeUrl(previous.section, previous.id, previous.sub);
    const url = routeUrl(next.section, next.id, next.sub);
    if (url !== previousUrl || previous.id !== next.id || previous.sub !== next.sub) {
      if (!canLeave(()=>untrack(()=>{
        if (request===navigationRequest && route()===previous && content.isConnected) go(next,true,query);
      }), next)) {
        if (!push) history.pushState(routeState(previous, props.user.id), '', previousUrl);
        return false;
      }
      if (desk?.open || deskOpen()) closeDesk(false);
      if (!utility(next) || !push) utilityOrigin=undefined;
      else if (!utility(previous)) utilityOrigin=previous;
      if (groupFor(next)==='chat') setLastChat(next);
      if (next.section === 'desk' && previous.section !== 'desk') dotsOrigin = previous;
      if (push) history.pushState(routeState(next, props.user.id), '', url);
      setMemoryQuery(query);
      setRoute(next);
      if (push && side.current()) side.restore();
      const opened=openedChoice(next,groups());
      if(opened)setChoice(opened);
      updateBrand(routeTitle(next.section));
      onSettled(() => { focusWork(false); });
    }
    setOverlay(null);
    setNotificationsOpen(false);
    setAccountOpen(false);
    setTabsOpen(false);
    setPicker(undefined);
    return true;
  }

  function navigate(section: string, id?: string, sub?: string) {
    if (section === 'files') return go({section, ...(id && {id}), ...(sub && {sub})}, true);
    return go(readRoute(hashFor(section, id, sub)), true);
  }

  function navRoute(link: NavItem): Route {
    if(link.key==='chat') return lastChat();
    const view = taskViewRoute(route(), link.key, scopeData()?.projects); if (view) return view;
    const project = choice()?.project?.id;
    const scope = choiceScope(choice());
    if (project && link.key !== 'projects' && hasRanges(link.key)) return {section: link.key, ...(scope && {sub:scope})};
    if (project && link.key === 'files') return {section:'files', id:'_projects/project_' + project, sub:'workspace'};
    if (scope && link.key === 'projects') return {section: link.key, sub:'space:' + choice()!.space.id};
    return readRoute(hashFor(link.key, link.id));
  }
  function navUrl(link: NavItem) {
    const next = navRoute(link);
    return routeUrl(next.section,next.id,next.sub);
  }

  let stopping = false;
  async function stopTimer() {
    if (stopping || !online()) return;
    stopping = true;
    try {
      const entry = await api<{id:string; user_id:string; ended_at:string|null} | null>('/api/time-entries/active',{cache:'no-store'});
      if (!entry?.id || entry.user_id !== props.user.id || entry.ended_at || !content.isConnected) return;
      await api('/api/time-entries/stop',json('POST',{time_entry_id:entry.id}));
      window.dispatchEvent(new Event('aoitalk-timer-updated'));
    } catch (error) { fail(message(error)); }
    finally { stopping = false; }
  }

  function openCapture() {
    setCaptureActivated(true);
    setOverlay(overlay() === 'capture' ? null : 'capture');
  }

  function toggleCompact() {
    const value = !compact();
    setCompact(value);
    try { localStorage.setItem('aoitalk-compact-nav', String(value)); } catch { /* private storage */ }
  }

  function openRestart() {
    setAccountOpen(false);
    setOverlay('restart');
  }

  let previousScopeFocus:HTMLElement|undefined;
  // Handle global chords before editors and lists consume their own key events.
  function workspaceShortcut(event: KeyboardEvent) {
    if (event.defaultPrevented) return;
    if (!event.altKey || !event.shiftKey) {
      // Keep text keys and arrow navigation local. Editors often stop bubbling
      // even for global chords they do not implement.
      if ((event.altKey || event.ctrlKey || event.metaKey) && !event.key.startsWith('Arrow')) {
        keydown(event);
        if (event.defaultPrevented) event.stopPropagation();
      }
      return;
    }
    if (event.ctrlKey || event.metaKey) return;
    // The drawer leaves the active screen (including modal forms and drafts) mounted.
    // During IME input only honor an explicit physical D chord, never a bare Process key.
    const composing = event.isComposing || event.keyCode === 229;
    if (composing && event.code !== 'KeyD') return;
    const key = event.code === 'KeyD' ? 'd' : event.code === 'KeyS' ? 's' :
      event.code === 'KeyP' ? 'p' : event.code === 'KeyR' ? 'r' : event.key.toLowerCase();
    if (key === 'd' && enabled) {
      event.preventDefault();
      event.stopPropagation();
      if (event.repeat) return;
      if (picker()) showPicker(undefined);
      if (railSection() === 'chat') openDotsFromChat();
      else toggleDots();
      return;
    }
    // A forced restart fires from anywhere: open dialogs, editors and unsaved input never hold it.
    if (key === 'r' && props.user.role === 'admin') {
      event.preventDefault();
      event.stopPropagation();
      if (!event.repeat) openRestart();
      return;
    }
    const digit = /^Digit[1-9]$/.test(event.code);
    if (!digit && !['s','p'].includes(key)) return;
    if (overlay() || hasOpenModal(desk)) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.repeat) return;
    setAccountOpen(false);
    if (desk?.open || deskOpen()) closeDesk(false);
    if (digit) switchSpace(Number(event.code.slice(-1))-1);
    else {
      const mode = key === 's' ? 'space' : 'project';
      if (picker() === mode) {
        showPicker(undefined);
        const previous=previousScopeFocus;
        previousScopeFocus=undefined;
        if(previous?.isConnected)onSettled(()=>previous.focus({preventScroll:true}));
      } else {
        if (!picker()) previousScopeFocus=document.activeElement instanceof HTMLElement ? document.activeElement : undefined;
        showPicker(mode);
      }
    }
  }

  function keydown(event: KeyboardEvent) {
    if (event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
    if (narrow() && accountOpen() && !event.altKey && !event.shiftKey && (event.ctrlKey || event.metaKey) && event.key.toLowerCase()==='b') {
      event.preventDefault();
      if(!event.repeat){setAccountOpen(false);actionAnchor().focus();}
      return;
    }
    if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === 'p' &&
        section() !== 'files' && (overlay() === 'pages' || !overlay() && !hasOpenModal())) {
      event.preventDefault();
      if (!event.repeat) {
        setOverlay(overlay() === 'pages' ? null : 'pages');
      }
      return;
    }
    if (overlay() || hasOpenModal()) return;
    if (!event.ctrlKey && !event.metaKey && !event.altKey && document.querySelector('dialog[open]')) return;
    if (event.target instanceof Element && event.target.closest('[data-memo-pad]')) return;
    const key = event.key.toLowerCase();
    const editing = event.target instanceof Element && event.target.closest('input,textarea,select,[contenteditable]');
    if (event.ctrlKey && !event.shiftKey && !event.altKey && !event.metaKey &&
        (key==='arrowleft' || key==='arrowright') && (!editing || editing.matches('input:placeholder-shown,textarea:placeholder-shown'))) {
      const pages=['desk','confirm','opportunities','sns','work-settings'].filter(visible);
      const index=pages.indexOf(section());
      if (index>=0) {
        event.preventDefault();
        if (!event.repeat) navigate(pages[(index+(key==='arrowright'?1:-1)+pages.length)%pages.length]!);
        return;
      }
    }
    if (key==='escape' && !editing && utilityOrigin && utility(route()) && !event.shiftKey && !event.altKey &&
        !event.ctrlKey && !event.metaKey && !picker() && !document.querySelector('[aria-expanded="true"][aria-haspopup="menu"]')) {
      event.preventDefault();
      if (!event.repeat) go(utilityOrigin,true);
      return;
    }
    if (!editing && (event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && key==='b') {
      event.preventDefault();
      if (!event.repeat) {
        if (window.matchMedia?.('(max-width: 760px)').matches) setAccountOpen(!accountOpen());
        else toggleCompact();
      }
      return;
    }
    const single = !editing && !event.shiftKey && !event.altKey && !event.ctrlKey && !event.metaKey && section() !== 'files';
    const alt = event.altKey && !event.shiftKey && !event.ctrlKey && !event.metaKey;
    if ((alt || single) && (key === 't' || key === 'p')) {
      event.preventDefault();
      if (event.repeat) return;
      if (key === 'p') togglePad();
      else setOverlay('task');
      return;
    }
    if (single && key === 's') {
      event.preventDefault();
      if (!event.repeat) void stopTimer();
      return;
    }
    if (event.ctrlKey && !event.altKey && !event.metaKey && key === 'h') {
      event.preventDefault();
      if(!event.repeat) navigate('today');
      return;
    }
    if (single && (key === 'l' || key === 'c')) {
      event.preventDefault();
      navigate(key === 'l' ? 'tasks' : 'calendar', undefined, choiceScope(choice()));
      return;
    }
    if (event.ctrlKey && !event.metaKey && !event.shiftKey && event.altKey && key === 'i') {
      event.preventDefault();
      setOverlay('clip');
      return;
    }
    if (event.ctrlKey && !event.metaKey && !event.altKey && event.shiftKey && key === 'o') {
      event.preventDefault();
      if (section() === 'chat') content.querySelector<HTMLButtonElement>('[data-new-chat]')?.click();
      else navigate('chat');
      return;
    }
    if (event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey && key === 'j' &&
        (section() === 'tasks' || section() === 'chat')) {
      event.preventDefault();
      content.querySelector<HTMLElement>(section() === 'tasks' ? '[data-task-row]' : 'textarea[name="message"]')?.focus();
      return;
    }
    if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && key === 'k') {
      event.preventDefault();
      if (!event.repeat) {
        setOverlay('jump');
      }
      return;
    }
    if (event.ctrlKey && event.altKey && !event.metaKey && !event.shiftKey && event.key.toLowerCase() === 'd') {
      event.preventDefault();
      if (!event.repeat) openCapture();
      return;
    }
    if (event.key === '?' && !(event.target as Element | null)?.closest?.('input,textarea,select,[contenteditable]')) {
      event.preventDefault();
      setOverlay('keys');
      return;
    }
    if (event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey && /^[0-9]$/.test(event.key)) {
      const target = nav().find(item => manual() && event.key==='9' ? item.key==='sns' : shortcutFor(item) === event.key);
      if (!target) return;
      event.preventDefault();
      go(navRoute(target), true);
    }
  }

  onSettled(() => {
    updateBrand(routeTitle(section()));
    try { setCompact(localStorage.getItem('aoitalk-compact-nav') !== 'false'); } catch { /* private storage */ }
    const controller = new AbortController();
    settingsController = controller;
    const options = { signal: controller.signal };
    if (enabled) {
      // edition:personal begin personal
      if (import.meta.env.DEV && demo) {
        void import('../features/work/fake').then(({createFake})=>{
          if (controller.signal.aborted) return;
          const fake=createFake();
          const store=createWork('demo',fake.api);
          setWork(store);
          void store.reload();
          fake.play(store.apply,controller.signal);
        });
      }
      // edition:personal end personal
      if (work()) void work()!.reload();
      controller.signal.addEventListener('abort',()=>{stopPointing();work()?.dispose();},{once:true});
    }
    if (!demo) {
      installRooms({
        viewing: () => { const at=untrack(route); return at.section==='chat' ? at.id : undefined; },
        open: (room,post) => { askPushOnce(props.user.id,props.capabilities); navigate('chat',room,post); },
        signal: controller.signal,
      });
      listen(untrack(work),controller.signal);
    }
    if (pushAllowed(props.capabilities)) installNoticeListener(navigate, controller.signal);
    window.addEventListener('storage', event => {
      if (event.key === remoteOff) {
        preferencesChanged = true;
        setRemoteEnabled(false);
        return;
      }
    }, options);
    const wide = window.matchMedia?.('(min-width:761px)');
    setNarrow(window.innerWidth<=760);
    wide?.addEventListener('change', event => {setNarrow(!event.matches);setTabsOpen(false);setPicker(undefined);setAccountOpen(false);}, options);
    const viewport=window.visualViewport;
    if(viewport) {
      const fit=()=>{
        const frame=content.parentElement!;
        if(window.innerWidth<=760 && viewport.scale===1) {
          frame.style.height=viewport.height+'px';
          frame.style.top=viewport.offsetTop+'px';
          const field=document.activeElement;
          if (inThread() && field instanceof HTMLTextAreaElement && content.contains(field)) {
            field.scrollIntoView({block:'nearest'});
          }
        } else {frame.style.height='';frame.style.top='';}
      };
      fit();
      viewport.addEventListener('resize',fit,options);
      viewport.addEventListener('scroll',fit,options);
    }
    window.addEventListener('popstate', () => go(currentRoute(props.user.id), false), options);
    window.addEventListener('hashchange', () => go(currentRoute(props.user.id), false), options);
    window.addEventListener('keydown', workspaceShortcut, {...options,capture:true});
    window.addEventListener('keydown', keydown, options);
    window.addEventListener('online', () => setNetwork(true), options);
    window.addEventListener('offline', () => setNetwork(false), options);
    // Reuse the owner's existing first-run progress. A failure must not interrupt editing.
    const actor = props.user.id;
    // A saved selection is needed immediately. On a clean profile, avoid
    // competing with the first screen and warm the selectors when idle.
    let savedScope=false;
    try {savedScope=!!(localStorage.getItem('selectedSpaceId')||localStorage.getItem('aoitalk-selected-project:'+actor));} catch { /* private storage */ }
    if(savedScope || route().section==='files' && route().sub==='workspace') void loadScopes();
    else if(window.requestIdleCallback) {
      const idle=window.requestIdleCallback(()=>void loadScopes(),{timeout:1500});
      controller.signal.addEventListener('abort',()=>window.cancelIdleCallback(idle),{once:true});
    }
    else {
      const warm=window.setTimeout(()=>void loadScopes(),1500);
      controller.signal.addEventListener('abort',()=>window.clearTimeout(warm),{once:true});
    }
    controller.signal.addEventListener('abort',()=>scopeController.abort(),{once:true});
    api<{avatar_url?:string|null;settings?:Record<string,unknown>}>('/api/users/me/settings', options).then(data => {
      if (!controller.signal.aborted && props.user.id === actor && !snippets()) {
        const parsed = parseSnippets(data?.settings?.snippets);
        if (parsed) {
          setSnippets(parsed);
          setSnippetsError('');
          setSnippetsStatus('ready');
        } else {
          setSnippetsError('定型文の形式を確認できませんでした。');
          setSnippetsStatus('error');
        }
      }
      if (!avatarChanged && !controller.signal.aborted && props.user.id === actor) showAvatar(data.avatar_url ?? null);
      if (!preferencesChanged && !controller.signal.aborted) {
        setRemoteEnabled(externalFiles?.enabled(data.settings) === true);
      }
    }).catch(reason => {
      if (!controller.signal.aborted && props.user.id === actor && !snippets()) {
        setSnippetsError(message(reason));
        setSnippetsStatus('error');
      }
    });
    return () => { controller.abort(); };
  });

  function commands():Command[] {
    const items:Command[]=[
      {title:'すぐ書く',keywords:'今日のメモ',icon:'edit',run:openCapture},
      {title:'スペースを選択',icon:'apps',run:()=>showPicker('space'),searchOnly:true},
      {title:'プロジェクトを選択',icon:'projects',run:()=>showPicker('project'),searchOnly:true},
      {title:'ショートカット一覧',icon:'panel',run:()=>setOverlay('keys')},
      {title:'オープンソースライセンス',icon:'docs',run:()=>setOverlay('licenses')},
      {title:'明暗を切り替える',keywords:'外観 ライト ダーク テーマ',icon:'theme',searchOnly:true,
        run:()=>accountPanel.querySelector<HTMLButtonElement>('.theme-toggle')?.click()},
      {title:'サーバーの状態',icon:'server',management:true,run:()=>setOverlay('status')},
    ];
    if(enabled) items.push({title:'前の場所と今の場所',icon:'help',run:()=>setOverlay('places')});
    if(props.user.role==='admin')items.push({title:'サーバーを再起動',icon:'power',management:true,run:openRestart});
    if(enabled && narrow()) {
      items.unshift({title:'画面を直す',icon:'edit',run:startPointing});
      if(section()!=='desk')items.unshift({title:'AoiDotsを開く',icon:'jobs',run:toggleDots});
    }
    return items;
  }
  const actions=createMemo(commands);
  function accountActions(management:boolean) {
    return <For each={actions().filter(item=>!item.searchOnly && !!item.management===management)}>{item=>
      <button role="menuitem" onClick={()=>{setAccountOpen(false);actionAnchor().focus();item.run();}}>
        <Icon name={item.icon}/>{item.title}</button>}
    </For>;
  }
  function switcher() {
    const item=(key:string)=>nav().find(link=>link.key===key)!;
    return <SubNav route={route()} visible={visible} href={key=>navUrl(item(key))}
      navigate={key=>go(navRoute(item(key)),true)}/>;
  }

  return (
    <UploadProvider>
    <DownloadProvider>
    <PetProvider actor={props.user.id} capabilities={props.capabilities} online={online()}>
    <Snippets value={library}><div class={styles.frame} data-section={section()} data-compact={compact() ? 'yes' : 'no'} data-thread={inThread()?'yes':'no'}>
      <button class={styles.skip} onClick={() => focusWork(true)}>作業画面へ移動</button>
      <Show when={narrow() && !(inThread() && section()==='work')}><header class={styles.mobileBar}>
        <Show when={inThread()} fallback={<>
          <Show when={hasTabs(route())} fallback={<strong>{mobileTitle()}</strong>}>
            <button ref={tabButton} aria-expanded={tabsOpen()?'true':'false'} aria-haspopup="dialog"
              onClick={()=>setTabsOpen(!tabsOpen())}>{mobileTitle()}<Icon name="chevron"/></button>
            <dialog ref={tabPanel} class={styles.tabPanel} aria-label="画面の切り替え"
              onCancel={e=>{e.preventDefault();setTabsOpen(false);}}>{switcher()}</dialog>
          </Show>
          <button class="icon" aria-label="Search" onClick={()=>setOverlay('jump')}><Icon name="search"/></button>
        </>}>
          <button class="icon" aria-label="戻る" onClick={backToList}><Icon name="back"/></button>
          <button ref={threadButton} class={styles.threadTitle} title={mobileTitle()} aria-haspopup="menu"
            aria-expanded={accountOpen()?'true':'false'} onClick={()=>setAccountOpen(!accountOpen())}>
            <strong>{mobileTitle()}</strong><Icon name="chevron"/>
          </button>
        </Show>
      </header></Show>
      <aside class={styles.sidebar} ref={menu}>
        <div class={styles.brandRow}>
          <Brand />
          <button class="icon" title={compact() ? 'メニューを広げる' : 'メニューを折りたたむ'}
            aria-label={compact() ? 'メニューを広げる' : 'メニューを折りたたむ'}
            onClick={() => {
              toggleCompact();
            }}><Icon name="panel" /></button>
        </div>
        <button class={styles.jump} aria-label="Search" aria-keyshortcuts="Control+k Meta+k"
          title="Search (Ctrl+K)" onClick={() => { setOverlay('jump'); }}>
          <Icon name="search" /><span>Search</span><kbd>Ctrl K</kbd>
        </button>
        <nav aria-label="ワークスペース" onKeyDown={event =>
          moveNavigationFocus(event, Array.from(event.currentTarget.querySelectorAll<HTMLElement>('a,button')))}>
          {links(primaryPages)}
          <Show when={enabled}>
            <Show when={section()!=='desk'}><button class={styles.dots} aria-haspopup="dialog" onClick={toggleDots} aria-keyshortcuts="Alt+Shift+D"
              title="AoiDots（Alt＋Shift＋D）" aria-expanded={deskOpen()?'true':'false'}>
              <Icon name="jobs"/><span>AoiDots</span>
            </button></Show>
            <button class={styles.railAction} onClick={startPointing} aria-keyshortcuts="Alt+Shift+F"
              title="画面を直す（Alt＋Shift＋F）">
              <Icon name="edit"/><span>画面を直す</span>
            </button>
          </Show>
          {links(utilityPages)}
        </nav>
        <footer>
          <NotificationsMenu
            work={work()}
            open={notificationsOpen()}
            onOpenChange={setNotificationsOpen}
            user={props.user}
            capabilities={props.capabilities}
            route={route()}
            online={online()}
            navigate={navigate}
            registerGuard={registerGuard}
          />
          <div class={styles.account}>
            <button ref={accountButton} aria-label="アカウント" aria-haspopup="menu"
              aria-expanded={accountOpen()?'true':'false'} class={styles.accountName}
              title={props.user.username} onClick={()=>setAccountOpen(!accountOpen())}>
              <Show when={avatarSrc()} fallback={<b>{Array.from(props.user.display_name || props.user.username || 'A')[0]}</b>}>
                {src => <img width="24" height="24" src={src()} alt="" />}
              </Show>
              <span>{props.user.display_name || props.user.username}</span>
            </button>
            <input ref={photo} type="file" accept="image/png,image/jpeg,image/gif,image/webp" hidden
              aria-label="アイコン画像" onChange={e=>{
                const file=e.currentTarget.files?.[0];e.currentTarget.value='';
                if (file) void uploadPhoto(file);
              }}/>
            <dialog ref={accountPanel} class={styles.accountMenu} role="menu" aria-label="アカウント操作"
              onCancel={e=>{e.preventDefault();setAccountOpen(false);}} onKeyDown={accountKey}>
              {accountActions(false)}
              <div class={styles.appearance}><Appearance shortcut/></div>
              <hr role="separator"/>
              <Show when={narrow()}>
                <button role="menuitem" onClick={()=>navigate('notifications')}><Icon name="notifications"/>通知</button>
              </Show>
              <Show when={visible('personal')}>
                <button role="menuitem" data-key="u" onClick={()=>{setAccountOpen(false);navigate('personal');}}>
                  <Icon name="personal"/>ユーザー情報<kbd aria-hidden="true">U</kbd></button>
              </Show>
              <button role="menuitem" data-key="i" disabled={uploading()||!online()}
                onClick={()=>{setAccountOpen(false);photo.click();}}>
                <Icon name="edit"/>アイコン画像を変更<kbd aria-hidden="true">I</kbd></button>
              <button role="menuitem" data-key="s" onClick={()=>{setAccountOpen(false);navigate('settings');}}>
                <Icon name="settings"/>ユーザー設定<kbd aria-hidden="true">S</kbd></button>
              <Show when={props.capabilities.features.wan_direct_launch && location.origin === 'https://az-vnetspace.com'}>
                <button role="menuitem" data-key="d" disabled={!online()} onClick={()=>{
                  setAccountOpen(false);
                  window.open('/at/api/auth/handoff/direct-launch', '_blank', 'noopener,noreferrer');
                }}>
                  <Icon name="panel"/>直結で開く（新しいタブ）<kbd aria-hidden="true">D</kbd></button>
              </Show>
              <hr role="separator"/>
              {accountActions(true)}
              <button role="menuitem" data-key="l" onClick={()=>{setAccountOpen(false);signOut();}}>
                <Icon name="logout"/>ログアウト<kbd aria-hidden="true">L</kbd></button>
            </dialog>
          </div>
        </footer>
      </aside>
      <Show when={narrow() && !inThread()}><nav class={styles.tabs} aria-label="画面"
        onKeyDown={e=>moveNavigationFocus(e,Array.from(e.currentTarget.querySelectorAll('a')),true)}>{links(primaryPages)}</nav></Show>
      <div class={styles.work} ref={content} tabindex="-1" onBlur={e => {
        if (e.target === content) delete content.dataset.skipFocus;
      }}>
        <HeaderStatus online={network()} connection={setReachable} admin={props.user.role==='admin'} capabilities={props.capabilities}
          anchor={actionAnchor()} open={overlay()==='status'} close={()=>setOverlay(null)} onRestart={openRestart}/>
        <Show when={!online()}>
          <p class={styles.offline} role="status">接続が切れました。自動で再接続しています。</p>
        </Show>
        <div class={context()?styles.contextBar:styles.noContext}>
          <ScopePicker mode={picker()} inline={context()} ranges={!context() || hasRanges(section())} anchor={actionAnchor()} selected={choice()} groups={groups()}
            busy={scopeBusy()} error={scopeError()} choose={choose} show={showPicker} reload={()=>void loadScopes(true)}/>
          <Show when={!narrow() && hasTabs(route())}>{switcher()}</Show>
          <Show when={!narrow() && railSection()==='docs'}><div class={styles.headerTools} ref={setHeaderTools}/></Show>
        </div>
        <div class={styles.workspace}>
        <div class={styles.surface} inert={narrow() && !!side.current()}>
          <Errored fallback={(_err, reset) => (
            <div class="centered">
              <p role="alert">画面を表示できませんでした。</p>
              <button class="outline" onClick={() => reset()}>再試行</button>
            </div>
          )}>
            <Loading on={section()} fallback={<div class="centered" aria-label="読み込み中" role="status" aria-busy="true" />}>
              <Show when={section() === 'settings' && route().id === 'password'} fallback={
                <Current route={screenRoute(route())} work={work()}
                  openDots={enabled && section()==='chat' ? openDotsFromChat : undefined}
                  leaveDots={!narrow() && section()==='desk' && enabled ? toggleDots : undefined}
                  projectId={choice()?.project?.id} projectName={choice()?.project?.name} followProject={followProject} chooseProject={choose}
                  headerTools={!narrow() && railSection()==='docs' ? headerTools() : undefined} navigate={navigate} registerGuard={registerGuard} online={online()}
                  refreshScopes={refreshScopes} memoryQuery={memoryQuery()}
                  avatarSrc={avatarSrc()} avatarChanged={updateAvatar}
                  remoteEnabled={remoteEnabled()}
                  remoteChanged={changeRemote}
                  user={props.user} capabilities={props.capabilities} />
              }>
                <div class="centered">
                  <Show when={props.user.auth_source === 'local'} fallback={<p>パスワード管理　Active Directory</p>}>
                    <PasswordForm mode="change" onSuccess={props.onPasswordChanged} />
                  </Show>
                  <button onClick={() => navigate('settings')}>設定に戻る</button>
                </div>
              </Show>
            </Loading>
          </Errored>
        </div>
        <Show when={work()}>{store=><>
          <Side screen={{user:props.user,capabilities:props.capabilities,route:route(),work:store(),online:online(),navigate,registerGuard}}/>
          <PointMenu work={store()} route={route()} navigate={navigate}/>
        </>}</Show>
        </div>
        <Show when={autonomous(props.capabilities)}>
          <dialog ref={desk} class={styles.desk} aria-label="AoiDots"
            onClose={() => {
              if (!desk.open && deskOpen()) {
                setDeskOpen(false);
                restoreDeskFocus();
              }
            }}>
            <header class={styles.deskHead}>
              <span class={styles.deskTitle}><Icon name="jobs" />AoiDots</span>
              <Show when={currentRef(route())}>{ref=>
                <button disabled={!!deskRoute()?.id} onClick={()=>{
                  const field=desk.querySelector<HTMLTextAreaElement>('textarea[name=resident_message]');
                  if (!field || field.readOnly) {fail('会話を開いてから添えてください。');return;}
                  const text='指した所 '+JSON.stringify(ref());
                  if (!field.value.includes(text)) {
                    field.value+=(field.value?'\n':'')+text+'\n';
                    field.dispatchEvent(new Event('input',{bubbles:true}));
                  }
                  field.focus();
                }}>{ref().label}を添える</button>}
              </Show>
              <button type="button" class={styles.deskAction} aria-label="AoiDotsを全画面で開く" title="全画面で開く"
                onClick={expandDesk}>全画面</button>
              <button type="button" class={styles.dismiss} aria-label="AoiDotsを閉じる" title="閉じる（Esc / Alt＋Shift＋D）"
                onClick={() => closeDesk()}>閉じる</button>
            </header>
            <Show when={deskRoute() && section() !== 'desk' ? deskRoute() : undefined}>{current =>
              <Errored fallback={(_err, reset) => (
                <div class="centered">
                  <p role="alert">AoiDotsの画面を表示できませんでした。</p>
                  <button class="outline" onClick={() => reset()}>再試行</button>
                </div>
              )}>
                <Loading fallback={<div class="centered" aria-label="読み込み中" role="status" aria-busy="true" />}>
                  <Desk work={work()} user={props.user} capabilities={props.capabilities} route={current()} online={online()} dotsDrawer={deskOpen() ? 'open' : 'closed'}
                    projectId={choice()?.project?.id} projectName={choice()?.project?.name}
                    navigate={deskNavigate} registerGuard={() => () => {}} />
                </Loading>
              </Errored>}
            </Show>
          </dialog>
        </Show>
      </div>
      <Errored fallback={(_err, reset) => <button class={styles.pad} onClick={() => {
        setMemoOpen(false); setOverlay(null); reset();
      }}>読み込みに失敗しました。閉じる</button>}>
        <Loading fallback={<div class={styles.pad} role="status">読み込み中…</div>}>
          <Show when={overlay() === 'keys'}>
            <Shortcuts links={nav()} admin={props.user.role === 'admin'} jobs={autonomous(props.capabilities)}
              close={() => setOverlay(null)}/>
          </Show>
          <Show when={overlay() === 'licenses'}>
            <LicenseDialog close={() => setOverlay(null)} />
          </Show>
          <Show when={captureActivated()}>
            <DailyCapture anchor={actionAnchor()} screen={{user:props.user, capabilities:props.capabilities, route:route(), online:online(), navigate, registerGuard}}
              open={overlay() === 'capture'} close={() => setOverlay(null)} show={id => navigate('docs',id)} />
          </Show>
          <Show when={overlay() === 'pages'}>
            <PageSwitcher close={() => setOverlay(null)} open={id => navigate('docs',id)}/>
          </Show>
          <Show when={overlay() === 'restart' && props.user.role === 'admin'}>
            <Restart actor={props.user.id} close={() => setOverlay(null)}/>
          </Show>
          <Show when={memoOpen()}><MemoPad register={registerGuard} close={() => setMemoOpen(false)}/></Show>
          <Show when={overlay() === 'task'}><QuickTask projectId={choice()?.project?.id} close={() => setOverlay(null)}
            screen={{user:props.user, capabilities:props.capabilities, route:route(), online:online(), navigate, registerGuard}}/></Show>
          <Show when={section()==='meeting'}>
            <Meeting screen={{user:props.user,capabilities:props.capabilities,route:route(),online:online(),navigate,registerGuard}}
              initial={null} close={()=>navigate('docs')} done={id=>navigate('docs',id)}/>
          </Show>
          <Show when={overlay() === 'clip' || section()==='clip'}><Clip actor={props.user.id} target={null}
            screen={{user:props.user, capabilities:props.capabilities, route:route(), online:online(), navigate, registerGuard}}
            close={() => section()==='clip'?navigate('docs'):void setOverlay(null)} open={id => navigate('docs',id)}/></Show>
        </Loading>
      </Errored>
      <Show when={overlay() === 'jump'}>
        <Jump commands={actions()} work={work()} navigate={navigate} close={() => setOverlay(null)} links={nav()}
          onMemory={(id, query) => go({section: 'memories', id}, true, query)} />
      </Show>
      <Show when={enabled && overlay() === 'places'}>
        <Places navigate={navigate} close={() => setOverlay(null)} />
      </Show>
    </div></Snippets>
    </PetProvider>
    </DownloadProvider>
    </UploadProvider>
  );
}
