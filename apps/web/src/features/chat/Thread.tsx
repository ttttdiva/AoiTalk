import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createLocalStartup } from '../localModels';
import { RailHandle } from './RailHandle';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack, useContext } from 'solid-js';

import { ContextRail } from './ContextRail';
import { ConversationSearch } from './ConversationSearch';
import { chatSuggestions, createMentions, retainedMentions, type Mention } from './Mentions';
import { PeopleMembers } from './People';
import { readPeople, type Person } from './person';
import { actions, AppPicker, createCommandList, resolveCommand, type AppChoice, type Action } from './Commands';
import { Research, startResearch, type Ticket } from './Research';
import { takeTaskDraft } from './handoff';
import { MemoryView } from './MemoryView';
import { askPushOnce } from '../notifications/push';
import { Icon } from '../../Icon';
import { api, ApiError, json, message, type Capabilities, type ScreenProps } from '../../platform';
import { createSessionRequests, SessionRequests } from '../operations/SessionRequests';
import { isPeopleChat,
  draftFilesError, path, segment, stableId, submit, title, profiles, type Profile,
  type Attachment, type ChatMessage, type ChatPreferences, type Conversation, type RouteChoice, type Submission,
} from './conversation';
import { createFeed, emptySceneImageNotices, idle, type Link, type SceneImageNotices } from './live';
import { Glyph } from './MessageBody';
import { Preferences, routeLabel, sessionRoute, type Panel } from './Preferences';
import { CharacterFace, ProviderLogo } from './RouteIdentity';
import ui from './route.module.css';
import { Timeline, type Sent } from './Timeline';
import { dispatchRegeneration, planRegeneration } from './regeneration';
import { withReactions } from './reactionUpdates';
import { createTools } from './tools';
import { createBackground } from './Wave';
import shortcutStyle from '../../shell/snippets.module.css';
import { Snippets, createCompletion } from '../../shell/Snippets';
import { changeHeading } from '../../shell/heading';
import { ComposerDialog, IntentDialog, ProfileMenu, storedProfile } from './ComposerActions';
import { DraftFiles, SentFiles } from './Files';
// edition:personal begin voice
import { LocalTtsHeaderControls, LocalTtsMessageButton } from './LocalTtsControls';
import { localTtsStore } from '../local-tts/store';
// edition:personal end voice
import type { components } from '../../openapi';
import { type ChatMode, modeLabels } from './mode';
import { persona, type RoomTurn } from '../../shell/persona';
import style from './chat.module.css';

interface QueuedTurn { attempt: Submission; waitingFor: string; failed?: boolean; held?: boolean; reason?: string }
export interface Draft {
  mentions?:Mention[];
  queue?: QueuedTurn[];
  command?:Action | undefined;
  app?:AppChoice|null|undefined;
  projectChosen?: boolean;
  projectName?:string | undefined;
  research?: boolean;
  text: string;
  files: File[];
  webSearch?: boolean;
  edit?: ChatMessage | undefined;
  failed?: Submission | undefined;
  settings: ChatPreferences;
  projectContext: boolean;
  previous?: Draft | undefined;
  /** 断られた最初の送信が作った会話。次の送信はそこへ入れ、空の会話を増やさない。 */
  createId?: string | undefined;
}

/** サーバーが断った送信。届いていないので、原稿のまま直して送れる。 */
const refused = (reason: unknown) => reason instanceof ApiError && reason.status >= 400 && reason.status < 500 && reason.status !== 408;

/** 新規・未設定状態のプロジェクト文脈はオフ。明示的なON/OFFは会話ごとに保存する。 */
const emptyDraft = (): Draft => ({ text: '', files: [], settings: {}, projectContext: false });

/** 入力欄のプロジェクト文脈の選択は、このブラウザーで会話と利用者ごとに保持する。
 * 未保存（未設定）はオフとして扱い、明示OFFが再読込や再表示でONへ戻らないようにする。 */
const projectContextKey = (actor: string, id: string) => `aoitalk.chat.project-context.${actor}.${id}`;
function storedProjectContext(actor: string, id: string): boolean {
  try { return !!id && localStorage.getItem(projectContextKey(actor, id)) === 'on'; }
  catch { return false; }
}
function storeProjectContext(actor: string, id: string, include: boolean) {
  try { if (id) localStorage.setItem(projectContextKey(actor, id), include ? 'on' : 'off'); } catch { /* Private mode. */ }
}

/** Share the last model across chat modes, but keep the character in character mode only. */
type NewChatPick = Pick<ChatPreferences, 'main_route' | 'character_name'>;
const pickKey = (actor: string, mode: ChatMode) => 'aoitalk.chat.new-chat.' + actor + '.' + mode;
function storedPick(actor: string, mode: ChatMode): NewChatPick | undefined {
  try {
    const raw = actor ? localStorage.getItem(pickKey(actor, mode)) : null;
    const value = raw ? JSON.parse(raw) : null;
    const shared = mode === 'character' && actor ? localStorage.getItem(pickKey(actor, 'agent')) : null;
    const route = (shared ? JSON.parse(shared)?.main_route : null) ?? value?.main_route;
    if (!value && !route) return undefined;
    return {
      ...(route && typeof route.provider === 'string' && route.provider && route.provider !== 'routing-profile' && typeof route.model === 'string' && route.model && { main_route: route }),
      ...(typeof value?.character_name === 'string' && value.character_name && { character_name: value.character_name }),
    };
  } catch { return undefined; }
}
function storePick(actor: string, mode: ChatMode, { main_route, character_name }:
  { main_route?: ChatPreferences['main_route'] | undefined; character_name?: string | undefined }) {
  try {
    if (!actor) return;
    if (main_route?.model) localStorage.setItem(pickKey(actor, 'agent'), JSON.stringify({ main_route }));
    if (mode === 'character') localStorage.setItem(pickKey(actor, mode), JSON.stringify({ character_name }));
  } catch { /* Private mode. */ }
}
function withPick(settings: ChatPreferences, actor: string, mode: ChatMode): ChatPreferences {
  const pick = storedPick(actor, mode);
  if (!pick) {
    if (mode === 'agent' && settings.character_name) {
      const { character_name: _drop, ...rest } = settings;
      return rest;
    }
    return settings;
  }
  const { main_route: _route, character_name: _character, ...rest } = settings;
  const keptCharacter = mode === 'agent' ? undefined : pick.character_name;
  return { ...rest, ...(pick.main_route && { main_route: pick.main_route }),
    ...(keptCharacter && { character_name: keptCharacter }) };
}

interface ThreadProps {
  id: string;
  actor: string;
  target: string | undefined;
  online: boolean;
  capabilities: Capabilities | undefined;
  open: (id?: string,target?: string) => void;
  navigate: ScreenProps['navigate'];
  initial: () => Draft | undefined;
  cache: (draft: Draft) => void;
  refreshList: () => void;
  showRail: () => void;
  railOpen:boolean;
  projectId: string | undefined;
  projectName:string | undefined;
  followProject:ScreenProps['followProject'];
  research:Ticket | undefined;
  remember:(ticket:Ticket)=>void;
  finish:(id:string)=>void;
  openDots: (() => void) | undefined;
  actions: (fn:(action:'pin'|'rename'|'delete')=>void)=>void;
  lock: (locked: boolean) => void;
  /** エージェント／担当のモード。切替の無い環境では undefined（従来の画面）。 */
  mode?: ChatMode | undefined;
  setMode?: ((mode: ChatMode) => void) | undefined;
  /** 開いた会話が属するモードを知らせる。 */
  followMode?: ((mode: ChatMode) => void) | undefined;
  /** 会話の横に担当の部屋を開いている。 */
  room?: boolean | undefined;
  /** 部屋の横の会話欄を収納する。 */
  hideRoomChat?: (() => void) | undefined;
  roomTurn?: ((turn: RoomTurn) => void) | undefined;
  /** 新しい会話を送って作ったとき。部屋がその最初の返事を聞けるようにする。 */
  sent?: ((session: string) => void) | undefined;
  awaitReply?: (() => boolean) | undefined;
}

type Roles = components['schemas']['ModelRolesViewSchema'];
type RoleRoute = NonNullable<Roles['roles']['summarize']>['routes'][number];
const roleRouteName = (route: RoleRoute | undefined) =>
  !route ? '' : route.kind === 'pool' ? route.pool_id : route.model;

const linkLabels: Record<Link, string> = {
  offline: 'オフライン', connecting: '接続中…', recovering: '再接続中…', open: '', closed: '接続を終了しました',
};

function inherited(row: ChatMessage | undefined): Attachment[] {
  const files = row?.metadata?.attachments;
  if (!Array.isArray(files)) return [];
  return files.filter(file => file.path && file.name).map(({ name, path: saved, size, kind, mime_type }) => ({
    name, ...(saved ? { path: saved } : {}), ...(size ? { size } : {}),
    ...(kind ? { kind } : {}), ...(mime_type ? { mime_type } : {}),
  }));
}

export function Thread(props: ThreadProps) {
  const background = createBackground();
  const controller = new AbortController();
  const signal = controller.signal;
  const [session, setSession] = createSignal<Conversation>();
  const [people, setPeople] = createSignal<Person[]>([]);
  const livePeople = new Map<string, Person>();
  let peopleVersion = 0;
  const refreshPeople = async () => {
    if (!props.id || !session()?.is_group_chat) return;
    const v = ++peopleVersion;
    try {
      const result = await readPeople(props.id);
      if (v !== peopleVersion) return;
      setPeople(result.map(p => livePeople.get(p.id) ?? p));
    } catch { /* Individual message fallbacks remain visible. */ }
  };
  createEffect(() => props.id, () => { peopleVersion++; livePeople.clear(); setPeople([]); });
  const [profile,setProfile] = createSignal<Profile>(() => storedProfile(props.actor));
  const [popup,setPopup] = createSignal<'tools'|'profile'|'app'|'search'>();
  const [memory,setMemory] = createSignal(() => {
    try { return !!props.actor && localStorage.getItem('aoitalk.chat.display.' + props.actor) === 'memory'; }
    catch { return false; }
  });
  function showMemory(value:boolean) {
    setMemory(value);
    try { if (props.actor) localStorage.setItem('aoitalk.chat.display.'+props.actor,value?'memory':'normal'); }
    catch { /* Private mode. */ }
  }
  const [memoryRevision,refreshMemory] = createSignal(0);
  // 担当モードは会話の生成だけを扱い、作業用の機能（ツール・コマンド・Project・担当エージェント）を出さない。
  const characterMode = () => props.mode === 'character';
  // 状態分析に使う要約モデル（設定の model_roles）。ここでは表示だけを行い、変更は設定画面で行う。
  const [analysis,setAnalysis] = createSignal<string>();
  const [confirmIntent,setConfirmIntent] = createSignal(false);
  const [members,setMembers] = createSignal(false);
  createEffect(() => props.id, () => { setMembers(false); });
  const [checking,setChecking] = createSignal<Draft>();
  const [panel, setPanel] = createSignal<Panel>();
  const [name, setName] = createSignal<string>();
  // ユーザー単位のカスタムプロンプト（エージェントモード共通・Enterprise 版でも利用可能）。
  const [customPrompt, setCustomPrompt] = createSignal('');
  const [customPromptDraft, setCustomPromptDraft] = createSignal('');
  const hasCustomPrompt = () => customPrompt().trim().length > 0;
  createEffect(() => props.online && !characterMode(), active => {
    if (!active) return;
    const req = new AbortController();
    void api<{ settings?: { custom_instructions?: string } }>('/api/users/me/settings', { signal: req.signal })
      .then(data => {
        if (!req.signal.aborted) setCustomPrompt(String(data.settings?.custom_instructions ?? ''));
      })
      .catch(() => { /* Settings fetch failure keeps indicator hidden until dialog opens. */ });
    return () => req.abort();
  });
  const customPromptDialog: import('./tools').ToolDialog = {
    title: 'カスタムプロンプト',
    submitLabel: '保存',
    submitIcon: 'settings',
    async load(reqSignal) {
      const data = await api<{ settings?: { custom_instructions?: string } }>('/api/users/me/settings', { signal: reqSignal });
      const current = String(data.settings?.custom_instructions ?? '');
      setCustomPrompt(current);
      setCustomPromptDraft(current);
    },
    body: () => <div class={style.customPromptField}>
      <label for="agent-custom-prompt">エージェントの全会話に共通の指示</label>
      <textarea id="agent-custom-prompt" rows={7} maxlength={8000}
        value={customPromptDraft()}
        onInput={e => setCustomPromptDraft(e.currentTarget.value)} />
    </div>,
    async save(reqSignal) {
      const nextValue = customPromptDraft().trim();
      const saved = await api<{ settings?: { custom_instructions?: string } }>('/api/users/me/settings', {
        ...json('PATCH', { custom_instructions: nextValue }),
        signal: reqSignal,
      });
      const persisted = String(saved.settings?.custom_instructions ?? nextValue);
      setCustomPrompt(persisted);
      setCustomPromptDraft(persisted);
      setNotice(persisted ? 'カスタムプロンプトを保存しました。' : 'カスタムプロンプトを解除しました。');
    },
  };
  const startup = createLocalStartup();
  const [notice, setNotice] = createSignal('');
  const [error, setError] = createSignal('');
  const [syncError, setSyncError] = createSignal('');
  const [pending, setPending] = createSignal('');
  const [generation, setGeneration] = createSignal(idle());
  const [sceneImages, setSceneImages] = createSignal<SceneImageNotices>(emptySceneImageNotices());
  const pet = persona.usePet();
  const petPhase = createMemo(() => {
    if (!props.id || session()?.id !== props.id) return 'idle';
    const run = generation();
    return run.running && run.status !== 'queued' ? 'streaming' : run.status;
  });
  createEffect(() => [pet(),petPhase()] as const, ([state,phase]) => {
    state?.setPhase(phase);
    return () => { state?.setPhase('idle'); };
  });
  const [link, setLink] = createSignal<Link>('connecting');
  const [rows, setRows] = createSignal<ChatMessage[]>([]);
  const [loaded, setLoaded] = createSignal(false);
  const [accepted, setAccepted] = createSignal<Sent>();
  const [editing, setEditing] = createSignal<{ row: ChatMessage; text: string } | undefined>();
  // An existing conversation keeps its own model, read from the server. The screen is rebuilt per conversation and mode.
  const chatMode = (): ChatMode => props.mode ?? 'agent';
  // 既存会話は保存された選択（未保存ならオフ）で入力欄を初期化する。
  const first = untrack(() => props.id
    ? { ...emptyDraft(), projectContext: storedProjectContext(props.actor, props.id) }
    : { ...emptyDraft(), settings: withPick({}, props.actor, chatMode()) });
  const [draft, setDraft] = createSignal<Draft>(first);
  const [settingsError, setSettingsError] = createSignal('');
  const [readingRoute, setReadingRoute] = createSignal(false);
  const [drag, setDrag] = createSignal(false);
  const library = useContext(Snippets);
  const quick = createMemo(()=>library?.read()?.filter(s=>s.quickAccess===true && s.body.trim()) ?? []);
  const completion = createCompletion(true);
  let composer!: HTMLTextAreaElement;
  let modeAnchor!:HTMLButtonElement;
  let toolsAnchor!:HTMLButtonElement;
  let modelAnchor!:HTMLButtonElement;
  let fileInput!: HTMLInputElement;
  let menu!: HTMLDetailsElement;
  let titleButton: HTMLButtonElement | undefined;
  let titleField: HTMLInputElement | undefined;
  let composing = false;
  let feed: ReturnType<typeof createFeed> | undefined;
  let writing = false;
  let initialized = false;
  let fetching = false;
  let version = 0;
  let activeDraft: Draft = first;

  const requests = createSessionRequests(() => props.id, event => feed?.send(event) ?? false);
  const update = (next: Draft) => {
    // 会話が確定しているなら、明示的な切り替えをその会話の選択として保存する。
    if (props.id && next.projectContext !== activeDraft.projectContext)
      storeProjectContext(props.actor, props.id, next.projectContext);
    activeDraft = next;
    setDraft(next);
    props.cache(next);
  };
  const patch = (change: Partial<Draft>) => update({ ...activeDraft, ...change });
  /** A new conversation belongs to the project in the header, also after its text was begun. */
  function useProject(id:string|undefined, picked=false) {
    if (characterMode() || props.id || !picked && activeDraft.projectChosen || activeDraft.app ||
      activeDraft.failed || activeDraft.edit || writing) return;
    const settings = {...activeDraft.settings};
    if (id) settings.project_id = id;
    else delete settings.project_id;
    update({...activeDraft,settings,projectChosen:false,projectName:props.projectName});
  }
  const project = createMemo(() => session()?.project_id ?? draft().settings.project_id);
  const commands = createCommandList(() => draft().text,project,name => {
    if (blocked()) return;
    if (name === 'project' || name === 'research') {
      patch({text:''});
      tool(name === 'research' ? 'D' : 'P');
      return;
    }
    if (Object.hasOwn(actions,name)) {
      patch({text:'',webSearch:name === 'search',command:name === 'search' ? undefined : name as Action,research:false});
    } else patch({text:'/'+name+' ',command:undefined,webSearch:false,research:false});
    focus();
  },{field:()=>composer});
  const mentions = createMentions({
    project,session:() => props.id,actor:() => props.actor,field:() => composer,
    assistant:() => isPeopleChat(session()),closeCompletion:completion.close,
    select:(text,item) => {
      const items = retainedMentions(text,activeDraft.mentions);
      if (item && item.type !== 'docs' && item.type !== 'assistant' &&
          !items.some(row => row.type === item.type && row.id === item.id)) items.push(item);
      patch({text,mentions:items});
    },
  });
  const candidates = chatSuggestions(completion,mentions);
  const [resolved,setResolved] = createSignal<{id:string;name:string}>();
  const projectLabel = createMemo(() => {
    const id = project();
    if (!id) return '';
    if (props.projectId === id && props.projectName) return props.projectName;
    if (draft().settings.project_id === id && draft().projectName) return draft().projectName;
    return resolved()?.id === id ? resolved()?.name : '';
  });
  createEffect(() => props.online && project() && !projectLabel() ? project() : undefined,id => {
    if (!id) return;
    const request = new AbortController();
    void api<{id:string;name:string}>('/api/projects/'+segment(id),{signal:request.signal}).then(row => {
      if (!request.signal.aborted && row.id === id && row.name) setResolved({id,name:row.name});
    }).catch(() => { /* The server may withhold the project name. */ });
    return () => request.abort();
  });
  const latest = (role?: string) => {
    const current = props.id;
    return rows().findLast(item =>
      item.session_id === current && !item.deleted_at && item.is_active_branch !== false && (!role || item.role === role));
  };
  const contextTurn = createMemo(() => {
    const sent = accepted();
    const fresh = !sent || rows().some(row => row.id === sent.id || row.client_message_id === sent.clientId ||
      row.metadata?.client_message_id === sent.clientId);
    const last = latest();
    const run = generation().running ? generation().run : '';
    if (!fresh || last?.role !== 'assistant' || last.metadata?.fork_source_message_id ||
        (generation().running && (!run || last.metadata?.agent_run_id !== run))) return {run,messageId:''};
    return {run:run || last.metadata?.agent_run_id || '',messageId:last.id};
  });
  const tools = createTools?.({
    id: () => props.id, session, settings: () => draft().settings,
    actor: () => props.actor, lock: value => props.lock(value),
    assistant: () => latest('assistant'), last: () => latest(),
    projectContext: () => draft().projectContext,
    restoreProjectContext: include => patch({ projectContext: include }),
    refreshHistory: () => { void feed?.refresh(); props.refreshList(); },
    live: () => generation().running, available: () => !unavailable() && (!props.id || link() === 'open'),
    online: () => props.online, capabilities: () => props.capabilities,
    room: () => !!props.room,
    working: () => !!pending() || !!draft().failed,
    disabled: (): boolean => busy() || unavailable(),
    setSession: setCurrent,
    setSettings: settings => patch({ settings }),
    draft: () => activeDraft.text,
    append: text => {
      patch({ text: activeDraft.text + (activeDraft.text ? '\n' : '') + text });
      focus();
    },
    open: options,
    navigate: (section, id, sub) => props.navigate(section, id, sub),
    openSession: id => { setPanel(undefined); props.refreshList(); props.open(id); },
    manage: (status, command) => {
      menu.open = false;
      return manage(status, id => command(id, signal));
    },
    reloadMessages: async () => {
      setAccepted(undefined);
      await feed?.refresh(true);
    },
    accepted: receipt => {
      feed?.accepted(receipt);
      if (!receipt.queued && receipt.ai?.reason) setNotice(receipt.ai.reason);
      props.refreshList();
    },
    mode: () => props.mode,
  });
  // A conversation opened directly belongs to the mode of its character.
  createEffect(() => {
    const current = session();
    if (!props.mode || !current || current.id !== props.id) return undefined;
    const name = (current.character_name ?? '').trim();
    if (!name) return 'agent';
    return tools?.modeOf(name);
  }, wanted => { if (wanted && wanted !== props.mode) props.followMode?.(wanted); });
  createEffect(() => characterMode() && props.online, active => {
    if (!active) return;
    const request = new AbortController();
    void api<Roles>('/api/model-roles', { signal: request.signal }).then(data => {
      if (!request.signal.aborted) setAnalysis(roleRouteName(data.roles?.summarize?.routes?.[0]) || '未設定');
    }).catch(() => { if (!request.signal.aborted) setAnalysis('確認できません'); });
    return () => request.abort();
  });
  /** Commands, Web search and research are agent tools; a character turn sends its text as written. */
  function turnCommand(d: Draft): ReturnType<typeof resolveCommand> {
    return resolveCommand(d.text, d.webSearch ? 'search' : d.command);
  }
  const researching = (d: Draft) => !!d.research;
  const blocked = createMemo(() => !!pending() || !!draft().failed || !!tools?.busy());
  const busy = createMemo(() => blocked() || generation().running);
  const unavailable = createMemo(() => !props.online || (props.id !== '' && (!session() || !loaded() || link() === 'closed')));
  const canSend = createMemo(() => !unavailable() && !blocked() && !settingsError() && !readingRoute() &&
    (draft().command === 'help' || draft().text.trim() || draft().files.length || inherited(draft().edit).length) &&
    (!generation().running || !draft().edit));
  const personalBusy = () => generation().running && !session()?.is_group_chat;
  // A single stable button; attachment/command/research submissions still
  // use the ordinary send path because they cannot steer an active run.
  function queueReason(d: Draft): string | undefined {
    if (d.files.length || inherited(d.edit).length) return '添付ファイル';
    if (d.edit) return '編集';
    if (d.mentions?.length) return '参照指定';
    if (d.research) return 'Deep Research';
    if (d.webSearch) return 'Web検索';
    if (d.app) return 'アプリ指定';
    if (turnCommand(d).action) return 'コマンド';
    return undefined;
  }
  const actionForDraft = (d: Draft) => {
    if (!generation().running) return 'send';
    // A selected tool alone is not a new message. Keep the stop control
    // available without clearing the user's selected tool or draft flags.
    if (!d.text.trim() && !d.files.length && !inherited(d.edit).length) return 'stop';
    return queueReason(d) ? 'send' : 'steer';
  };
  const composerAction = createMemo(() => actionForDraft(draft()));
  const composerActionLabel = () => composerAction() === 'stop' ? '停止' :
    composerAction() === 'steer' ? '追加指示を送信' : personalBusy() ? '次に送信' : '送信';
  const composerActionTitle = () => composerAction() === 'stop' ? '応答を停止' :
    composerAction() === 'steer' ? '追加指示を送信（Enter / Ctrl＋Enter）' :
      personalBusy() ? '次の応答を待って送信（' + (queueReason(draft()) ?? '個別指定') + '）' : '送信（Enter）';
  const currentTitle = createMemo(() => session() ? session()!.title?.trim() || tools?.identity()?.name || title(session()!)
    : props.id ? '会話' : '新しい会話');
  // One button carries the character (personal profile only) and the response model.
  const routeName = createMemo(() => tools?.identity() ? `${persona.noun}と応答モデル` : '応答モデル');
  const routeText = createMemo(() => routeLabel(draft().settings.main_route));
  const routeProvider = createMemo(() => draft().settings.main_route?.provider);

  // Outside the chat the room has one resident, so another character's words are never theirs.
  const speaker = () => session()?.character_name || draft().settings.character_name || '';
  const resident = createMemo(() => !session()?.is_group_chat &&
    (!speaker() && !tools?.identity()?.name || persona.isResident(speaker(), tools?.identity()?.name)));
  /** Narrow screens show the state and context only when asked: the room needs the space. */
  const [detail,setDetail] = createSignal(false);
  // A new conversation started in the room is with its resident unless someone else is picked.
  let residentOffered = false;
  createEffect(() => props.room && !props.id && props.online ? tools?.characters() : undefined, picker => {
    if (!picker || residentOffered) return;
    const request = new AbortController();
    void picker.load(request.signal).then(catalog => {
      if (request.signal.aborted || residentOffered) return;
      residentOffered = true;
      const slug = persona.residentSlug(catalog.options);
      if (slug) patch({settings:{...activeDraft.settings,character_name:slug}});
    }).catch(() => { /* The picker reports the list when it is opened. */ });
    return () => request.abort();
  });
  /** The answer that finished while this screen was open, for the room to act out. */
  const [heard,setHeard] = createSignal<RoomTurn['reply']>();
  let answering = !!untrack(() => props.awaitReply?.()), before: string | undefined;
  createEffect(() => ({running:generation().running,status:generation().status,rows:rows(),loaded:loaded()}), now => {
    if (now.running) { answering = true; return; }
    if (!now.loaded) return;
    const branch = now.rows.filter(row => row.session_id === props.id && !row.deleted_at && row.is_active_branch !== false);
    const at = branch.findLastIndex(row => row.role === 'assistant' && !!row.content);
    const answer = branch[at];
    const asked = branch.findLastIndex(row => row.role === 'user');
    // A greeting stands before the first question; only what follows one is an answer.
    if (answering && answer && asked >= 0 && at > asked && answer.id !== before) {
      answering = false;
      before = answer.id;
      setHeard({id:answer.id,text:answer.content,input:branch[asked]!.content,failed:!!answer.metadata?.is_error});
      return;
    }
    if (answering && ['failed','error','cancelled'].includes(now.status)) answering = false;
    if (!answering) before = answer?.id;
  });
  // edition:personal begin voice
  // Stop any queued chat narration when the character takes over the response.
  createEffect(() => !!props.room, inRoom => { if (inRoom) localTtsStore.stop(false); });
  // edition:personal end voice
  createEffect((): RoomTurn | undefined => props.room ? {
    session:props.id, busy:!!pending() || generation().running, composing:!!draft().text,
    resident:resident(), name:tools?.identity()?.name, reply:heard(),
    voiceProject: project() || undefined,
    sendVoice: props.capabilities?.features.voice_input && !busy() && !unavailable() &&
      !tools?.playing?.() && !settingsError() && !readingRoute() && !checking() ? sendQuick : undefined,
    writing:generation().running ? generation().content : '',
  } : undefined, turn => { if (turn) props.roomTurn?.(turn); });

  function closePopup() {
    setPopup(undefined);
    setChecking(undefined);
    focus();
  }
  function chooseProfile(value:Profile) {
    if (busy()) return;
    setProfile(value);
    try { localStorage.setItem('aoitalk-generation-profile:' + props.actor,value); } catch { /* Private mode. */ }
    closePopup();
  }
  function tool(key:string) {
    if (busy() || characterMode() && !['F', 'P', 'D', 'W'].includes(key)) return;
    switch (key) {
      case 'A': setPopup('app'); return;
      case 'D':
        if (props.research) return;
        patch({research:!activeDraft.research,webSearch:false,command:undefined});
        break;
      case 'I': setConfirmIntent(!confirmIntent()); break;
      case 'W': patch({webSearch:!activeDraft.webSearch,research:false,command:undefined}); break;
      case 'P': patch({projectContext:!activeDraft.projectContext}); break;
      case 'F': fileInput.click(); break;
      default: return;
    }
    closePopup();
  }
  function shortcut(e: KeyboardEvent) {
    if (!e.defaultPrevented && !e.isComposing && !composing && e.keyCode!==229 &&
        !e.altKey && !e.shiftKey && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f' &&
        !(e.target instanceof Element && e.target.closest('[data-memo-pad]'))) {
      // 開いている検索バーでは、もう一度Ctrl+Fでも入力欄へ戻す（ブラウザーの検索には渡さない）。
      if (popup() === 'search') {
        e.preventDefault();
        document.querySelector<HTMLInputElement>('dialog[open] [data-chat-search-input]')?.focus();
        return;
      }
      if (!composer?.closest('[inert],[hidden]') && !document.querySelector('dialog[open]')) {
        e.preventDefault();
        if (!e.repeat && !pending()) setPopup('search');
        return;
      }
    }
    if (composer?.closest('[inert],[hidden]') || e.defaultPrevented || e.isComposing || e.keyCode === 229 || composing || !e.ctrlKey || e.metaKey || e.altKey) return;
    const key = e.key.toLowerCase();
    if (panel() === 'model' && key === 'm' && e.shiftKey && !e.repeat) {
      const picker = composer.closest('section')?.querySelector<HTMLDialogElement>('dialog[open]');
      if (picker) {
        e.preventDefault();
        picker.dispatchEvent(new Event('cancel',{cancelable:true}));
      }
      return;
    }
    if (document.querySelector('dialog[open]') || e.target instanceof Element &&
        e.target !== composer && e.target.closest('input,textarea,select,[contenteditable],[data-memo-pad]')) return;
    if (e.shiftKey && key !== 'f' && key !== 'm' && key !== 'p') return;
    if (!e.shiftKey && key !== 'm' && key !== '.') return;
    // Character mode keeps only the response model shortcut (Ctrl+Shift+M).
    if (characterMode() && !(e.shiftKey && key === 'm')) return;
    e.preventDefault();
    if (e.repeat || busy()) return;
    if (key === 'f') tool('W');
    else if (key === 'p') tool('P');
    else if (key === '.') setPopup('tools');
    else if (e.shiftKey) { if (!unavailable()) options('model'); }
    else setPopup('profile');
  }

  function setCurrent(value: Conversation) {
    if (signal.aborted || value.id !== props.id) return;
    setSession(value);
    props.refreshList();
  }

  async function loadSession() {
    if (!props.id || fetching || !props.online || signal.aborted) return;
    fetching = true;
    setError('');
    const atStart = ++version;
    try {
      const result = await api<{ session: Conversation }>(path(props.id), { signal });
      if (signal.aborted || atStart !== version) return;
      if (result.session?.id !== props.id) throw new ApiError(409, '会話の取得結果が一致しません。');
      setSession(result.session);
      void refreshPeople();
      if (!activeDraft.text && !activeDraft.files.length && !activeDraft.edit && !activeDraft.failed) {
        const offered = takeTaskDraft(props.actor, result.session.id);
        if (offered) { patch({text:offered}); focus(); }
      }
      let unread = result.session.is_unread;
      if (!feed) {
        feed = createFeed(props.id, {
          reactions: update => setRows(list => withReactions(list, update)),
          person: person => {
            livePeople.set(person.id, person);
            setPeople(list => list.map(p => p.id === person.id ? person : p));
          },
          history: messages => {
            setRows(messages);
            setLoaded(true);
            if (unread && document.visibilityState !== 'hidden') {
              unread = false;
              void api(`${path(props.id)}/read`, { method: 'POST', signal }).then(() => {
                if (!signal.aborted) props.refreshList();
              }).catch(() => { unread = true; });
            }
          },
          progress: value => {
            setGeneration(value);
            // edition:personal begin voice
            if (!props.room && value.running && value.run && value.content) {
              localTtsStore.feedStream(value.run, value.content);
            } else if (!props.room && !value.running && value.status === 'completed' && value.run && value.content) {
              localTtsStore.finishStream(value.run, value.content);
            } else if (!value.running && ['cancelled', 'failed', 'error'].includes(value.status)) {
              localTtsStore.stop(false);
            }
            // edition:personal end voice
            if (!value.running && value.status === 'completed' && value.run) {
              const next = nextQueued(activeDraft);
              if (next && !next.failed && next.waitingFor === value.run)
                queueMicrotask(() => { if (!signal.aborted && nextQueued(activeDraft) === next) void dispatchQueued(next); });
            }
          },
          sceneImages: setSceneImages,
          error: setSyncError,
          link: state => {
            setLink(state);
            if (state === 'closed') {
              setSession(undefined);
              setAccepted(undefined);
              setPanel(undefined);
              setName(undefined);
              if (activeDraft.edit) update({ ...emptyDraft(), projectContext: storedProjectContext(props.actor, props.id) });
              setEditing(undefined);
              tools?.cancel();
              // edition:personal begin voice
              localTtsStore.stop(false);
              // edition:personal end voice
            }
          },
          onTitle: value => {
            setSession(prev => prev && { ...prev, title: value });
            props.refreshList();
          },
          onRequest: requests.receive, clearRequests: requests.reset,
          updatesHistory: event => {
            if (event === 'memory_selection_progress' || event === 'tool_result') refreshMemory(v => v + 1);
            return !!tools?.updatesHistory(event);
          },
        });
      }
      feed.setOnline(props.online);
    } catch (reason) {
      if (!signal.aborted) setError(message(reason));
    } finally {
      fetching = false;
    }
  }

  async function loadRoute() {
    if (!props.id || !props.online || readingRoute()) return;
    setReadingRoute(true);
    const before = activeDraft.settings;
    try {
      const data = await api<{ settings: ChatPreferences; effective_main?: RouteChoice | null }>(`/api/llm/session-settings?session_id=${segment(props.id)}`, { signal });
      if (signal.aborted || activeDraft.settings !== before) return;
      if (!data.settings) throw new ApiError(502, 'モデル設定を取得できませんでした。');
      setSettingsError('');
      const main_route = sessionRoute(data);
      patch({ settings: main_route ? { main_route } : {} });
    } catch (reason) {
      if (!signal.aborted && activeDraft.settings === before) setSettingsError(message(reason));
    } finally {
      if (!signal.aborted) setReadingRoute(false);
    }
  }

  function refresh() {
    if (feed && link() !== 'closed') void feed.refresh(true);
    else void loadSession();
    void loadRoute();
  }

  function initialize() {
    if (!props.online) {
      setLink('offline');
      feed?.setOnline(false);
      return;
    }
    if (!props.id) return;
    if (feed) feed.setOnline(true);
    else void loadSession();
    void loadRoute();
  }

  function historyAction(action:'pin'|'rename'|'delete') {
      if(busy() || unavailable() || !session() || signal.aborted) return;
      if(action==='pin') void updateSession({is_pinned:!session()?.is_pinned});
      else if(action==='delete') void remove();
      else {
        menu.open=false;
        if (name()===undefined) setName(currentTitle());
        onSettled(()=>{ titleField?.focus(); titleField?.select(); });
      }
  }
  onSettled(() => {
    initialized = true;
    props.actions(historyAction);
    const cached = props.initial();
    if (cached) update(cached);
    // A cached draft may predate the last choice in another conversation.
    if (!props.id) patch({ settings: withPick(activeDraft.settings, props.actor, chatMode()) });
    useProject(props.projectId);
    initialize();
    const close = (event: Event) => {
      if (menu && !menu.contains(event.target as Node)) menu.open = false;
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing || composing || event.keyCode === 229 ||
          event.repeat || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
          composer?.closest('[inert],[hidden]') || document.querySelector('dialog[open]') ||
          event.target instanceof Element && event.target.closest('[data-memo-pad]')) return;
      if (menu?.open) {
        event.preventDefault();
        menu.open = false;
        menu.querySelector('summary')?.focus();
      }
    };
    document.addEventListener('pointerdown', close);
    window.addEventListener('keydown', escape);
    window.addEventListener('keydown', shortcut);
    return () => {
      initialized = false;
      version += 1;
      document.removeEventListener('pointerdown', close);
      window.removeEventListener('keydown', escape);
      window.removeEventListener('keydown', shortcut);
      controller.abort();
      feed?.dispose();
      void tools?.flush();
      tools?.cancel();
      props.lock(false);
    };
  });
  createEffect(() => props.projectId, (id,previous) => useProject(id,previous!==undefined), {defer:true});
  createEffect(() => props.id ? session()?.project_id : undefined, id => { if (id) props.followProject?.(id); });
  createEffect(() => props.online, () => { if (initialized) initialize(); }, { defer: true });

  function begin(status: string) {
    if (writing || tools?.busy() || !props.online || signal.aborted) return false;
    writing = true;
    props.lock(true);
    setPending(status);
    setNotice('');
    setError('');
    return true;
  }
  function done() {
    writing = false;
    if (!signal.aborted) {
      setPending('');
      props.lock(false);
    }
  }

  async function manage<T>(status: string, command: (id: string) => Promise<T>) {
    if (!begin(status)) return;
    try { return await command(props.id); }
    catch (reason) { if (!signal.aborted) setError(message(reason)); }
    finally { done(); }
  }

  function options(choice: Panel) {
    menu.open = false;
    setPanel(choice);
  }

  function files(list: File[]) {
    if (!list.length || busy()) return;
    const all = [...activeDraft.files, ...list];
    const validation = draftFilesError(all);
    if (validation || all.length + inherited(activeDraft.edit).length > 12) {
      setError(validation || '一度に添付できるファイルは12件までです。');
      return;
    }
    setError('');
    patch({ files: all });
  }

  function edit(row: ChatMessage) {
    if (busy() || unavailable()) return;
    setError('');
    setEditing({ row, text: row.content });
  }

  function cancelEdit() {
    if (pending()) return;
    setEditing(undefined);
    setError('');
  }

  async function submitEdit(row: ChatMessage) {
    const current = editing();
    if (!current || current.row.id !== row.id || busy() || unavailable() || generation().running || settingsError() || readingRoute() || writing) return;
    const files = inherited(row);
    if (!current.text.trim() && !files.length) return;
    if (!activeDraft.settings.main_route?.model && !isPeopleChat(session())) {
      options('model');
      return;
    }
    const attempt: Submission = {
      clientId: stableId(),
      createId: stableId(),
      text: current.text,
      files: [],
      settings: activeDraft.settings,
      projectContext: activeDraft.projectContext,
      saved: [],
      companion: !!props.room && resident(),
      profile: characterMode() ? 'chat' : profile(),
      research: false,
      edit: row.id,
      inherited: files,
      ...(session() ? { session: session()! } : {}),
    };
    if (!begin('送信中…')) return;
    try {
      const saving = tools?.flush();
      if (saving) await saving;
      const result = await submit(attempt, signal, uploadProgress);
      if (signal.aborted) return;
      rememberSent(attempt, result.session);
      setAccepted({
        message: attempt.text,
        clientId: attempt.clientId,
        id: result.receipt.user_message_id,
        attachments: attempt.body?.attachments,
        at: new Date().toISOString(),
      });
      setEditing(undefined);
      if (props.id) {
        feed?.accepted(result.receipt);
        if (!result.receipt.queued && result.receipt.ai?.reason) setNotice(result.receipt.ai.reason);
      }
      props.refreshList();
    } catch (reason) {
      if (!signal.aborted) {
        setError(message(reason));
      }
    } finally {
      done();
    }
  }

  /** Sending in an older chat must not overwrite a more recent explicit model selection. */
  function rememberSent(attempt: Submission, conversation: Conversation | undefined) {
    // Undefined for group chats and without the personal profile: the character stays as it was.
    const picker = tools?.characters();
    const name = picker ? conversation?.character_name || attempt.settings.character_name : undefined;
    const mode = (name ? tools?.modeOf(name) : undefined) ?? chatMode();
    const pick = storedPick(props.actor, mode);
    storePick(props.actor, mode, { main_route: pick?.main_route ?? attempt.settings.main_route,
      character_name: picker ? name : pick?.character_name });
  }

  function restore() {
    mentions.close();
    const previous = activeDraft.previous;
    update(previous ?? { ...emptyDraft(), settings: activeDraft.settings, projectContext: activeDraft.projectContext,
      projectName:activeDraft.projectName,app:activeDraft.app,
      queue:activeDraft.queue ?? [] });
    focus();
  }

  function uploadProgress(percent: number) {
    setPending('添付とメッセージを送信中… ' + percent + '%');
  }

  function nextQueued(d: Draft) { return d.queue?.find(row => !row.held); }
  const occupiedDraft = (d: Draft) => !!(d.text || d.files.length || d.edit || d.failed ||
    d.mentions?.length || d.command || d.webSearch || d.research || d.app);
  async function dispatchQueued(item: QueuedTurn) {
    if (item.held || nextQueued(activeDraft) !== item || generation().running || blocked() || unavailable() ||
      checking() || activeDraft.edit || item.attempt.session?.id !== props.id ||
      signal.aborted || !begin('待機中のメッセージを送信中…')) return;
    const attempt = item.attempt;
    try {
      const saving = tools?.flush();
      if (saving) await saving;
      const result = await submit(attempt, signal, uploadProgress);
      if (signal.aborted) return;
      rememberSent(attempt, result.session);
      const next = (activeDraft.queue ?? []).filter(row => row !== item);
      const following = next.findIndex(row => !row.held);
      if (following >= 0) next[following] = {...next[following]!, waitingFor: result.receipt.queued ? result.receipt.agent_run_id ?? '' : ''};
      patch({queue:next});
      setAccepted({message:attempt.text,clientId:attempt.clientId,id:result.receipt.user_message_id,
        attachments:attempt.body?.attachments,at:new Date().toISOString()});
      feed?.accepted(result.receipt);
      props.refreshList();
    } catch (reason) {
      if (!signal.aborted) {
        setError(message(reason));
        patch({queue:(activeDraft.queue ?? []).map(row => row === item ? {...item,waitingFor:'',failed:!refused(reason)} : row)});
      }
    } finally { done(); }
  }

  function removeQueued(item:QueuedTurn,edit:boolean) {
    if (blocked() || (edit && occupiedDraft(activeDraft))) return;
    if (item.failed && !item.held && !window.confirm('送信済みの可能性があります。履歴を確認してから待機を解除しますか？')) return;
    if (occupiedDraft(activeDraft)) {
      // An existing draft must never be overwritten. Keep the released turn
      // and its File references in this chat, but stop automatic dispatch.
      patch({queue:(activeDraft.queue ?? []).map(row => row === item ? {...item,held:true} : row)});
      return;
    }
    const queue = (activeDraft.queue ?? []).filter(row => row !== item);
    const value = item.attempt;
    if (value.profile) chooseProfile(value.profile);
    patch({queue,mentions:value.mentions ?? [],text:value.text,files:value.files,settings:value.settings,
      projectContext:value.projectContext,webSearch:!!value.webSearch,research:!!value.research,
      command:value.command,app:value.app});
    focus();
  }

  function attemptFor(d: Draft, steer=false): Submission {
    const resolved = turnCommand(d);
    const unnamed = !session() && !d.settings.character_name && !d.settings.agent_id;
    const shown = unnamed ? tools?.defaultCharacter() : undefined;
    return {
      mentions:retainedMentions(resolved.text,d.mentions),
      ...(resolved.action && {command:resolved.action,capability:actions[resolved.action]}),
      ...(d.app !== undefined && !characterMode() && {app:d.app}),
      clientId: stableId(), createId: d.createId ?? stableId(), text: resolved.text, files: d.files,
      settings: shown ? { ...d.settings, character_name: shown } : d.settings, projectContext: d.projectContext, saved: [],
      companion: !!props.room && resident(),
      profile: characterMode() ? 'chat' : profile(), research:researching(d), ...(resolved.action === 'search' && {webSearch:true}),
      ...(generation().running && steer ? { steerRun: generation().run } : {}),
      ...(d.edit ? { edit: d.edit.id, inherited: inherited(d.edit) } : {}),
      ...(session() ? { session: session()! } : {}),
    };
  }

  const quickBlocked = () => busy() || unavailable() || !!settingsError() || readingRoute() || writing;
  function sendQuick(body:string) {
    if (signal.aborted || quickBlocked() || checking()) return;
    const next = {...emptyDraft(), text:body.trim(), settings:activeDraft.settings,
      projectContext:activeDraft.projectContext, app:activeDraft.app, previous:activeDraft};
    void send(false,undefined,false,next);
  }
  async function send(retry = false, intent?: string, steer=false, prompt?:Draft) {
    if (prompt ? quickBlocked() || prompt.previous !== activeDraft :
        !retry && !canSend() || retry && (!activeDraft.failed || unavailable())) return;
    if (isPeopleChat(session())) askPushOnce(props.actor, props.capabilities);
    const draftAtSend = prompt ?? activeDraft;
    // The normal composer (Enter, click or form submit) uses the same
    // current turn decision. Explicit retries/quick/confirmed-intent sends
    // retain their own path. Special submissions cannot become plain steer.
    if (!retry && !prompt && !intent && actionForDraft(draftAtSend) === 'steer') steer = true;
    const selectedCommand = turnCommand(draftAtSend);
    if (!retry && researching(draftAtSend) && /^\/(?:masking|cloud|help|inbox)(?:\s|$)/i.test(draftAtSend.text.trim())) {
      setError('組み込みコマンドを使うにはDeep Researchを解除してください。');
      return;
    }
    if (!retry && selectedCommand.error) { setError(selectedCommand.error); return; }
    if (!retry && selectedCommand.action === 'inbox' && !selectedCommand.text && !draftAtSend.files.length) {
      setError('処理するテキストまたは添付ファイルを入力してください。'); return;
    }
    if (!retry && selectedCommand.action === 'inbox' && draftAtSend.files.length && !project()) {
      setError('添付の保存先プロジェクトを選んでください。'); return;
    }
    if (!retry && !draftAtSend.settings.main_route?.model && !isPeopleChat(session()) &&
        !researching(draftAtSend) && selectedCommand.action !== 'help' && !(steer && generation().running)) {
      options('model');
      return;
    }
    if (selectedCommand.action === 'help') steer=false;
    if (steer && generation().running && queueReason(draftAtSend)) {
      setError('添付や個別指定のある原稿は、Enterで次のメッセージとして送信してください。');
      return;
    }
    if (!retry && !intent && !(steer && generation().running) && confirmIntent() && draftAtSend.text.trim()
        && !/^\/(?:masking|cloud)(?:\s|$)/i.test(draftAtSend.text.trim())) {
      if (draftAtSend.text.trim().length > 4000) {
        setError('意図確認は4000文字以内の本文に対応しています。');
        return;
      }
      setChecking(draftAtSend);
      return;
    }
    const attempt = draftAtSend.failed ?? attemptFor(draftAtSend,steer);
    if (intent && !retry) attempt.text += '\n\n[意図: ' + intent + ']';
    if (attempt.research && (props.research || generation().running || attempt.files.length ||
        attempt.edit || attempt.mentions?.length || attempt.command || attempt.app || attempt.text.length > 4000 || attempt.text.trim().length < 2)) {
      setError('調査は応答が完了してから、添付や編集のない2～4000文字の本文で開始してください。');
      return;
    }
    if (!retry && personalBusy() && !steer) {
      const queue = [...(draftAtSend.queue ?? []), {attempt,waitingFor:generation().run,reason:queueReason(draftAtSend)}];
      update({...emptyDraft(),queue,settings:draftAtSend.settings,projectContext:draftAtSend.projectContext});
      focus();
      return;
    }
    if (!begin(draftAtSend.files.length ? '添付とメッセージを送信中…' : '送信中…')) return;
    let destination: string | undefined;
    try {
      // 原版と同じく、遅延保存中の場面状態と作者ノートを送信の前に書き込む。
      const saving = tools?.flush();
      if (saving) await saving;
      if (attempt.research) {
        const ticket = await startResearch(props.actor,attempt,signal);
        if (signal.aborted) return;
        rememberSent(attempt, session());
        props.remember(ticket);
        restore();
        props.refreshList();
        if (props.id) void feed?.refresh();
        else {
          done();
          props.open(ticket.session);
        }
        return;
      }
      if (attempt.steerRun !== undefined) {
        const result = await api<{ interrupted: boolean; message?: string }>(`${path(props.id)}/generation/steer`, {
          ...json('POST', { message: attempt.text, client_message_id: attempt.clientId, agent_run_id: attempt.steerRun || undefined }), signal,
        });
        if (!result.interrupted) throw new ApiError(409, result.message || '追加指示を反映できませんでした。');
        rememberSent(attempt, session());
        restore();
        void feed?.refresh();
        return;
      }
      const result = await submit(attempt, signal, uploadProgress);
      if (signal.aborted) return;
      // 最初の送信で作った会話にも、この送信での明示選択を引き継ぐ。
      if (!props.id && result.session?.id) {
        storeProjectContext(props.actor, result.session.id, attempt.projectContext);
        // 使い終わった新規チャットの下書きは既定（オフ）へ戻し、次の新規チャットに引き継がない。
        patch({ projectContext: false });
      }
      rememberSent(attempt, result.session);
      setAccepted({ message: attempt.text, clientId: attempt.clientId, id: result.receipt.user_message_id,
        attachments: attempt.body?.attachments, at: new Date().toISOString() });
      if (prompt) focus(); else restore();
      if (props.id) {
        feed?.accepted(result.receipt);
        if (!result.receipt.queued && result.receipt.ai?.reason) setNotice(result.receipt.ai.reason);
      } else destination = result.session.id;
      props.refreshList();
    } catch (reason) {
      if (!signal.aborted) {
        setError(message(reason));
        if (!attempt.research && refused(reason)) {
          if (!prompt) patch({ createId: attempt.session && !props.id ? attempt.createId : undefined });
        } else if (prompt) update({...prompt,failed:attempt});
        else patch({ failed: attempt });
      }
    } finally { done(); }
    if (destination && !signal.aborted) { props.sent?.(destination); props.open(destination); }
  }

  function finishRename() {
    setName(undefined);
    onSettled(()=>titleButton?.focus({preventScroll:true}));
  }

  async function updateSession(data: { title?: string; is_pinned?: boolean }) {
    menu.open = false;
    const saved = await manage('保存中…', async id => {
      const result = await api<{ session: Conversation }>(path(id), { ...json('PUT', data), signal });
      if (result.session?.id !== id) throw new ApiError(409, '会話の更新を確認できませんでした。');
      return result.session;
    });
    if (saved && !signal.aborted) {
      setCurrent(saved);
      if (data.title !== undefined) finishRename();
    }
  }

  async function remove() {
    menu.open = false;
    if (!window.confirm(`「${currentTitle()}」を削除しますか？ 会話履歴も削除されます。`)) return;
    const removed = await manage('削除中…', async id => {
      await api(path(id), { method: 'DELETE', signal });
      return true;
    });
    if (removed && !signal.aborted) {
      update(emptyDraft());
      props.refreshList();
      props.open();
    }
  }

  function regenerationReason(row: ChatMessage) {
    const plan=planRegeneration(session(),rows(),row,props.actor,'',characterMode());
    return 'reason' in plan ? plan.reason : undefined;
  }

  async function regenerate(row: ChatMessage) {
    if (busy() || unavailable() || checking() || readingRoute() || settingsError() || writing) return;
    const current=session();
    const plan=planRegeneration(current,rows(),row,props.actor,stableId(),characterMode());
    if ('reason' in plan || !current) { setError('reason' in plan ? plan.reason : '会話を確認できません。'); return; }
    const model=draft().settings.main_route;
    if (!model?.model) { options('model'); return; }
    await manage('再実行中…',async id=>{
      if (id!==current.id) throw new ApiError(409,'会話が変わりました。');
      const receipt=await dispatchRegeneration(current,plan.body,signal);
      if (signal.aborted) return;
      setAccepted(undefined);
      feed?.accepted(receipt);
      await feed?.refresh(true);
      props.refreshList();
      if (!receipt.queued && receipt.ai?.reason) setNotice(receipt.ai.reason);
    });
  }

  async function fork(row: ChatMessage) {
    const destination = await manage('会話を分岐中…', async id => {
      const result = await api<{ session: Conversation }>(`${path(id)}/fork`, {
        ...json('POST', { from_message_id: row.id }), signal,
      });
      if (!result.session?.id) throw new ApiError(502, '分岐先を確認できませんでした。');
      return result.session.id;
    });
    if (destination && !signal.aborted) {
      props.refreshList();
      props.open(destination);
    }
  }

  function branch(row: ChatMessage, delta: number) {
    void manage('分岐を切り替え中…', async id => {
      const url = `${path(id)}/messages/${segment(row.id)}/switch-branch`;
      await api(url, { ...json('POST', { branch_index: (row.branch_index ?? 0) + delta }), signal });
      if (signal.aborted) return;
      setAccepted(undefined);
      await feed?.refresh(true);
    });
  }

  function stop() {
    void manage('停止を要求中…', async id => {
      const result = await api<{ success: boolean; message?: string }>(`${path(id)}/generation/stop`, { method: 'POST', signal });
      if (!result.success) throw new ApiError(409, result.message || '応答の停止を確認できませんでした。');
      void feed?.refresh();
    });
  }

  let section!: HTMLElement;
  let stage!: HTMLDivElement;
  let dock!: HTMLDivElement;
  // The composer floats over the timeline and keeps room under the last message.
  // Messages and composer share one centre, the centre of the window. The character model
  // stands at the top of the detail rail, so opening it never moves them.
  onSettled(() => {
    if (typeof ResizeObserver === 'undefined') return;
    const lane = stage.querySelector<HTMLElement>('.' + style.timeline) ?? stage;
    const viewport = lane.querySelector<HTMLElement>('.' + style.viewport);
    const measure = () => {
      const box = section.getBoundingClientRect();
      const area = lane.getBoundingClientRect();
      section.style.setProperty('--lane-left', Math.round(area.left - box.left) + 'px');
      section.style.setProperty('--lane-width', Math.round(area.width) + 'px');
      section.style.setProperty('--lane-bottom', Math.max(0, Math.round(box.bottom - area.bottom)) + 'px');
      section.style.setProperty('--dock-height', Math.ceil(dock.getBoundingClientRect().height) + 'px');
      const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
      const limit = (parseFloat(getComputedStyle(section).getPropertyValue('--thread-width')) || 64) * rem;
      const gutter = area.width < 768 ? 12 : 18;
      const half = Math.floor(Math.max(0, Math.min(limit / 2, area.width / 2 - gutter)));
      // The middle of the window, or as near to it as the list beside the timeline leaves room for.
      const center = props.room ? (area.left + area.right) / 2 :
        Math.min(Math.max(window.innerWidth / 2, area.left + gutter + half), area.right - gutter - half);
      if (!viewport || half < 120) { delete section.dataset.lane; return; }
      const content = viewport.getBoundingClientRect().left + viewport.clientLeft + (viewport.offsetWidth - viewport.clientWidth - viewport.clientLeft * 2) / 2;
      section.style.setProperty('--column-left', Math.round(center - half - content) + 'px');
      section.style.setProperty('--dock-left', Math.round(center - half - box.left) + 'px');
      section.style.setProperty('--lane-half', half + 'px');
      section.dataset.lane = '';
    };
    measure();
    const observer = new ResizeObserver(measure);
    for (const element of [section, stage, lane, dock, viewport]) if (element) observer.observe(element);
    // The character panel mounts and unmounts inside the stage; its size moves the timeline.
    const children = new MutationObserver(measure);
    children.observe(stage, { childList: true });
    return () => { observer.disconnect(); children.disconnect(); };
  });
  return <section class={style.thread} aria-label="チャット" data-detail={detail() ? 'true' : undefined} ref={el => { section = el; }}>
    <div class={style.header}>
      <button class={['icon', style.openRail]} onClick={() => props.showRail()} aria-controls="chat-history" aria-expanded={props.railOpen ? 'true':'false'}
        aria-label={props.railOpen ? '会話履歴を折りたたむ' : '会話履歴を表示'}
        title={props.railOpen ? '会話履歴を折りたたむ' : '会話履歴を表示'}>
        <Icon name="panel" />
      </button>
      <Show when={props.mode && props.setMode}>
        <div class={style.modeSwitch} role="group" aria-label="チャットのモード">
          <For each={['agent', 'character'] as const}>{item =>
            <button type="button" aria-pressed={props.mode === item ? 'true' : 'false'} disabled={!!pending()}
              onClick={() => props.setMode?.(item)}>{modeLabels[item]}</button>
          }</For>
        </div>
      </Show>
      <Show when={props.openDots && !characterMode()}>
        <button type="button" class={style.dotsSwitch} aria-keyshortcuts="Alt+Shift+D" title="AoiDots（Alt＋Shift＋D）"
          onClick={() => props.openDots?.()}>AoiDots</button>
      </Show>
      <Show when={name() !== undefined} fallback={<h2 title={currentTitle()} aria-label={currentTitle()}>
        <Show when={session()} fallback={currentTitle()}>
          <button ref={titleButton} type="button" class={style.threadTitle} aria-label="会話のタイトルを変更"
            title={currentTitle()} disabled={busy() || unavailable()} onClick={()=>historyAction('rename')}>
            <span>{currentTitle()}</span><Icon name="edit"/>
          </button>
        </Show>
      </h2>}>
        <form class={style.rename} onSubmit={event => {
          event.preventDefault();
          if (name()?.trim()) updateSession({ title: name()!.trim() });
        }}>
          <input ref={titleField} aria-label="会話のタイトル" maxlength="255" value={name() ?? ''} onInput={e => setName(e.currentTarget.value)}
            onKeyDown={e => { if (!e.isComposing && e.keyCode!==229 && e.key === 'Escape') {e.preventDefault();finishRename();} }} />
          <button class="icon" type="submit" aria-label="タイトルを保存" title="タイトルを保存" disabled={!name()?.trim() || !!pending()}><Glyph icon="check" /></button>
          <button class="icon" type="button" aria-label="名前の変更をやめる" title="名前の変更をやめる" onClick={finishRename}><Icon name="close" /></button>
        </form>
      </Show>
      <Show when={props.id && linkLabels[link()]}><span class={style.connection} role="status">{linkLabels[link()]}</span></Show>
      <Show when={isPeopleChat(session())}>
        <button type="button" class="icon" title="参加者" aria-label="参加者" aria-haspopup="dialog"
          onClick={() => setMembers(true)}><Icon name="people" /></button>
      </Show>
      <Show when={session()}>
        <RefreshOnReturn blocked={!props.online || !!pending()} run={refresh}/>
      </Show>
      {/* edition:personal begin voice */}
      <Show when={!props.room}><LocalTtsHeaderControls /></Show>
      {/* edition:personal end voice */}
      <Show when={props.room}>
        <button type="button" class={style.detailSwitch} aria-pressed={detail() ? 'true':'false'}
          title="状態・コンテキストを表示" onClick={() => setDetail(value => !value)}>状態</button>
        <Show when={props.hideRoomChat}>
          <button type="button" class="icon" aria-label="会話欄を収納" title="会話欄を収納"
            onClick={() => props.hideRoomChat?.()}><Icon name="panel" /></button>
        </Show>
      </Show>
      <button type="button" class={style.memorySwitch} aria-pressed={memory() ? 'true':'false'}
        title="記憶の参照・関係図を表示"
        onClick={() => { const show = !memory(); showMemory(show); setDetail(show); }}>記憶<span>可視化</span></button>
      <details class={style.menu} ref={el => { menu = el; }}>
        <summary aria-label={!characterMode() && hasCustomPrompt() ? '会話の操作（カスタムプロンプト設定中）' : '会話の操作'}
          title={!characterMode() && hasCustomPrompt() ? '会話の操作（カスタムプロンプト設定中）' : '会話の操作'}>
          <Glyph icon="more" />
          <Show when={!characterMode() && hasCustomPrompt()}>
            <span class={style.menuDot} aria-hidden="true" />
          </Show>
        </summary>
        <div>
          <Show when={session()} fallback={
            <Show when={!props.id && !characterMode()}>
              <button disabled={busy() || !props.online} onClick={() => options('project')}>プロジェクトを選択</button>

            </Show>
          }>
            <button disabled={busy() || unavailable()} onClick={() => historyAction('rename')}>名前を変更</button>
            <button disabled={busy() || unavailable()} onClick={() => updateSession({ is_pinned: !session()?.is_pinned })}>
              {session()?.is_pinned ? 'ピン留めを解除' : 'ピン留め'}
            </button>


          </Show>
          <button aria-keyshortcuts="Control+f Meta+f" onClick={() => {menu.open=false;setPopup('search');}}>会話・資料検索</button>
          {tools?.menu()}
          {background.menu()}
          <Show when={!characterMode()}>
            <button class={style.menuItemRow} disabled={busy() || !props.online} onClick={() => options(customPromptDialog)}>
              <span>カスタムプロンプト</span>
              <Show when={hasCustomPrompt()}><span class={style.menuBadge}>設定済み</span></Show>
            </button>
            <button disabled={busy() || unavailable()} onClick={() => options('agent')}>担当エージェント</button>
          </Show>
          {/* 招待された人は削除できないので、参加者の画面から退席する。 */}
          <Show when={session() && (!isPeopleChat(session()) || session()?.user_id === props.actor)}>
            <button disabled={busy() || unavailable()} onClick={remove} class={style.danger}><Icon name="remove" />会話を削除</button>
          </Show>
        </div>
      </details>
    </div>
    <div class={style.stage} ref={el => { stage = el; }}>
      {background.layer()}
      {/* In the room she already stands beside the chat; another character keeps their avatar. */}
      <Show when={!props.room || !resident()}>{tools?.scene()}</Show>
      <Show when={members() && props.id}>
        <PeopleMembers id={props.id} actor={props.actor} online={props.online} close={() => setMembers(false)}
          people={people()} changed={() => { void refreshPeople(); void feed?.refresh(); props.refreshList(); }}
          left={() => { setMembers(false); props.refreshList(); props.open(); }} />
      </Show>
      <Timeline people={people()} rows={rows()} session={session()} actor={props.actor} target={props.target} characterName={tools?.identity()?.name}
        changeModel={() => options('model')}
        reactions={update => feed?.reactions(update)} reactionError={setError}
        remove={row => { void feed?.remove(row); }}
        characterMode={characterMode()}
        onWorkRuleUpdated={(messageId, updated) => {
          setRows(list => list.map(item => item.id !== messageId ? item : {
            ...item,
            metadata: {
              ...item.metadata,
              work_rule_proposals: (item.metadata?.work_rule_proposals ?? []).map(p =>
                p.proposal_id === updated.proposal_id ? updated : p),
            },
          }));
        }}
        initial={!!props.id && !loaded() && !error() && !syncError() && props.online}
        generation={generation()} sceneImages={sceneImages()} accepted={accepted()} disabled={busy() || unavailable() || !!draft().edit}
        extraAction={row => <>
          {tools?.message(row)}
          {/* edition:personal begin voice */}
          <Show when={row.role === 'assistant'}>
            <LocalTtsMessageButton messageId={row.id} text={row.content} />
          </Show>
          {/* edition:personal end voice */}
        </>} edit={edit}
        editing={editing() ? { id: editing()!.row.id, text: editing()!.text } : undefined}
        editingBusy={!!pending()}
        editInput={text => setEditing(prev => prev ? { ...prev, text } : prev)}
        editSubmit={row => { void submitEdit(row); }}
        editCancel={cancelEdit}
        regenerate={regenerate} regenerationReason={regenerationReason} fork={fork} branch={branch} />
      <RailHandle/>
      <Show when={!memory()}>
        <ContextRail character={characterMode()} inspect={characterMode() && session() ? tools?.inspect : undefined} openTask={(id,project) => props.navigate('tasks',id,project)} id={props.id} run={contextTurn().run} messageId={contextTurn().messageId}
          live={generation().running} online={props.online && !!session() && link() !== 'closed'}/>
      </Show>
      <Show when={memory()}>
        <MemoryView id={props.id} rows={rows()} generation={generation()} sent={accepted()} revision={memoryRevision()}
          online={props.online && !!session() && link() !== 'closed'} open={id => props.open(id)}/>
      </Show>
    </div>
    <div class={style.dock} ref={el => { dock = el; }}>
      <Show when={props.online && !!session() && props.research} keyed>{ticket =>
        <Research ticket={ticket} done={id => {
          props.finish(id);
          props.refreshList();
          void feed?.refresh();
        }}/>}
      </Show>
      {tools?.panel()}
      <SessionRequests state={requests} />
      <Show when={settingsError() || syncError() || error() || tools?.error()}>
        <div role="alert" class={style.alert}>
          <span>{[error(), settingsError(), syncError(), tools?.error()].filter(Boolean).join(' ')}</span>
          <Show when={props.id && (settingsError() || syncError() || !session())}>
            <button class="outline" disabled={!props.online} onClick={refresh}>再取得</button>
          </Show>
        </div>
      </Show>
      <Show when={!props.online}><p class={style.statusText}>オフラインです。</p></Show>
      <Show when={draft().failed}>
        <div class={style.alert}>
          <span>未確認の送信があります。</span>
          <button class="outline" disabled={!!pending() || unavailable()} onClick={() => void send(true)}>同じ内容で再試行</button>
          <button disabled={!!pending()} onClick={() => {
            if ((draft().failed?.body || draft().failed?.research || draft().failed?.steerRun !== undefined) && !window.confirm('すでに送信された可能性があります。履歴を確認してから新しい送信として編集しますか？')) return;
            if (activeDraft.previous && !activeDraft.edit) restore();
            else patch({ failed: undefined });
            setError('');
            focus();
          }}>下書きに戻す</button>
        </div>
      </Show>
      <div role="status" class={style.status}>
        <Show when={startup.status()}><span>{startup.status()}</span></Show>
        {/* A failed reply is kept in the conversation; do not repeat the same sentence below it. */}
        {/* What a running answer does is shown where the answer comes. */}
        <Show when={pending() || !generation().running && (notice() || ['failed', 'error', 'cancelled'].includes(generation().status)
          && !(generation().detail && rows().at(-1)?.content === generation().detail))}>
          <span>{pending() || generation().status !== 'completed' && generation().detail ||
            (generation().status === 'cancelled' ? '応答を停止しました' : notice() || '応答の生成に失敗しました。')}</span>
        </Show>

      </div>
      <For each={draft().queue}>{item =>
        <div class={style.queueRow}>
          <span title={item.attempt.text}>{item.held ? '復元待ち' : item.failed ? '送信結果未確認' :
            '送信待ち' + (item.reason ? '（' + item.reason + '）' : '')}　{item.attempt.text}</span>
          <Show when={!item.held && !generation().running && nextQueued(draft()) === item}>
            <button disabled={blocked() || unavailable()} onClick={() => void dispatchQueued(item)}>
              {item.failed ? '同じ内容で再試行' : '今送る'}</button>
          </Show>
          <button disabled={blocked() || occupiedDraft(draft())} onClick={() => removeQueued(item,true)}>{item.held ? '入力欄に戻す' : '編集'}</button>
          <Show when={!item.held}>
            <button disabled={blocked()} onClick={() => removeQueued(item,false)}>待機を解除</button>
          </Show>
        </div>}
      </For>
      <form class={[style.composer, drag() && style.drag]} onSubmit={e => { e.preventDefault(); void send(); }}
        onDragOver={e => { if (e.dataTransfer?.types.includes('Files')) { e.preventDefault(); setDrag(true); } }}
        onDragLeave={() => setDrag(false)}
        onDrop={e => { if (e.dataTransfer?.files.length) { e.preventDefault(); setDrag(false); files([...e.dataTransfer.files]); } }}>
        <Show when={draft().edit}>
          <div class={style.edit}>
            <span>編集して分岐　{draft().edit?.content}</span>
            <button class="icon" type="button" disabled={blocked()} title="取り消す" aria-label="取り消す"
              onClick={restore}><Icon name="close" /></button>
          </div>
        </Show>
        <SentFiles items={draft().edit?.metadata?.attachments} session={props.id} message={draft().edit?.id} />
        <DraftFiles files={draft().files} disabled={blocked()} closed={focus}
          remove={file => patch({ files: activeDraft.files.filter(item => item !== file) })} />
        <textarea name="message" rows="1" value={draft().text} aria-label="メッセージ" maxlength="131072" ref={el => { composer = el; }}
          placeholder="メッセージを入力…"
          readonly={!!pending() || !!draft().failed} onInput={e => {
            const text = e.currentTarget.value;
            commands.change();
            if (!composing && !e.isComposing) candidates.refresh(e.currentTarget);
            patch({text,mentions:retainedMentions(text,activeDraft.mentions)});
          }}
          aria-autocomplete="list" aria-controls={candidates.menu()} aria-activedescendant={candidates.active()}
          onBlur={candidates.close} onFocus={e=>{if (!composing) candidates.refresh(e.currentTarget);}}
          onClick={e=>{if (!composing) candidates.refresh(e.currentTarget);}}
          onCompositionStart={() => { composing = true; candidates.close(); }} onCompositionEnd={event => {
            composing = false;
            candidates.refresh(event.currentTarget);
          }}
          onPaste={e => { if (e.clipboardData?.files.length) files([...e.clipboardData.files]); }}
          onKeyDown={e => {
            if (!composing) {
              if (candidates.key(e)) return;
              commands.key(e,e.currentTarget);
            }
            if (e.defaultPrevented) return;
            if (!composing && !e.isComposing && e.keyCode!==229 && e.key==='Escape' && draft().edit && !busy()) {
              e.preventDefault();restore();return;
            }
            if (!composing) changeHeading(e.currentTarget,e,value => patch({text:value}));
            if (e.key !== 'Enter' || e.isComposing || composing || e.keyCode === 229 || e.shiftKey || e.altKey) return;
            e.preventDefault();
            if (!e.repeat) void send(false,undefined,(e.ctrlKey || e.metaKey) || composerAction() === 'steer');
          }} />
        {completion.list()}
        {commands.list()}
        {mentions.list()}
        <Show when={draft().command || draft().app || draft().webSearch || confirmIntent() || draft().research}>
          <div class={style.turnFlags}>
            <Show when={draft().command}>{item => <button type="button" title="クリックして解除" disabled={busy()}
              onClick={() => patch({command:undefined})}>/{item()} ×</button>}</Show>
            <Show when={draft().app}>{app => <button type="button" title="クリックしてアプリ文脈を解除" disabled={busy()}
              onClick={() => tool('A')}>{app().name} / {app().key}</button>}</Show>
            <Show when={draft().research}><button type="button" title="クリックして解除" disabled={busy()} onClick={() => tool('D')}>Deep Research ×</button></Show>
            <Show when={draft().webSearch}><button type="button" title="クリックして解除" disabled={busy()} onClick={() => tool('W')}>Web検索 ×</button></Show>
            <Show when={confirmIntent()}><button type="button" title="クリックして解除" disabled={busy()} onClick={() => tool('I')}>意図確認 ×</button></Show>
          </div>
        </Show>
        <Show when={quick().length}>
          <div class={shortcutStyle.quick} role="group" aria-label="クイック送信">
            <For each={quick()}>{item => <button class="outline" type="button" title={item.body}
              disabled={quickBlocked() || !!checking()} onClick={()=>sendQuick(item.body)}>{item.prefix}</button>}</For>
            <button type="button" onClick={()=>props.navigate('settings','snippets')}>編集</button>
          </div>
        </Show>
        <div class={style.toolbar}>
          <Show when={!characterMode()}>
            <button class={style.option} type="button" aria-label="動作モード" ref={modeAnchor} aria-expanded={popup()==='profile'?'true':'false'}
              aria-keyshortcuts="Control+m" title={profiles[profile()][0] + '（Ctrl＋M）'}
              onClick={() => popup()==='profile'?closePopup():setPopup('profile')} disabled={busy()}><span>{profiles[profile()][0]}</span></button>
            <button type="button" aria-label="ツール" ref={toolsAnchor} aria-expanded={popup()==='tools'?'true':'false'} aria-keyshortcuts="Control+."
              title="ツール（Ctrl＋.）" disabled={busy()} onClick={() => popup()==='tools'?closePopup():setPopup('tools')}>ツール</button>
          </Show>
          <input hidden type="file" multiple ref={el => { fileInput = el; }} aria-label="添付ファイル"
            onChange={e => { files([...(e.currentTarget.files ?? [])]); e.currentTarget.value = ''; }} />
          <button type="button" aria-label="ファイルを添付" class="icon" title="ファイルを添付" disabled={busy()}
            onClick={() => fileInput.click()}><Glyph icon="clip" /></button>
          <button class={[style.option, style.routeButton, ui.route]} type="button" aria-label={routeName() + 'を選択'} ref={modelAnchor}
            aria-haspopup="dialog" aria-expanded={panel()==='model'?'true':'false'} aria-keyshortcuts="Control+Shift+m"
            title={`${[tools?.identity()?.name, routeText()].filter(Boolean).join('　')}\n${routeName()}を選択（Ctrl＋Shift＋M）`}
            onClick={() => panel()==='model'?setPanel(undefined):options('model')} disabled={busy() || unavailable()}>
            <Show when={tools?.identity()}>{who => <>
              <CharacterFace name={who().name} src={who().avatar} />
              <span class={ui.name}>{who().name}</span>
              <span class={ui.separator} aria-hidden="true" />
            </>}</Show>
            <Show when={routeProvider()}>{id => <ProviderLogo id={id()} />}</Show>
            <span class={ui.text}>{routeText()}</span>
          </button>
          <Show when={characterMode()}>
            <span class={style.analysis}>
              <span class={style.analysisLabel}>要約</span><span>{analysis() ?? '確認中…'}</span>
            </span>
          </Show>
          <Show when={project()}>
            <label class={style.context} title={(projectLabel() || 'プロジェクト') + 'の文脈（Ctrl＋Shift＋P）'}>
              <input type="checkbox" aria-label="プロジェクト" aria-keyshortcuts="Control+Shift+p" checked={draft().projectContext} disabled={busy()}
                onChange={e => patch({ projectContext: e.currentTarget.checked })} />
              <span>{projectLabel() || 'プロジェクト'}</span>文脈{draft().projectContext ? 'オン' : 'オフ'}
            </label>
          </Show>
          <span class={style.grow} />
          {tools?.action()}
          <button class={['primary', style.send]} type={composerAction() === 'send' ? 'submit' : 'button'}
            disabled={composerAction() === 'stop' ? !!pending() || unavailable() || tools?.busy() : !canSend()}
            aria-label={composerActionLabel()} title={composerActionTitle()}
            aria-keyshortcuts={composerAction() === 'steer' ? 'Enter Control+Enter' : composerAction() === 'send' ? 'Enter' : undefined}
            onClick={e => {
              if (composing) { e.preventDefault(); return; }
              const action = composerAction();
              if (action === 'stop') stop();
              else if (action === 'steer') void send(false,undefined,true);
            }}>
            <Glyph icon={composerAction() === 'stop' ? 'stop' : 'send'} />
          </button>
        </div>
      </form>
      <Show when={tools?.busy() && tools?.status()}>
        <div class={style.toolStatus}>{tools?.status()}</div>
      </Show>
    </div>
    <Show when={popup() === 'profile'}>
      <ProfileMenu anchor={()=>modeAnchor} value={profile()} close={closePopup} choose={chooseProfile}/>
    </Show>
    <Show when={popup() === 'tools'}>
      <ComposerDialog anchor={()=>toolsAnchor} title="ツール" close={closePopup} shortcut={tool}>
        <button type="button" data-choice data-first aria-pressed={confirmIntent() ? 'true':'false'}
          title="送信前に意図候補を確認します"
          onClick={() => tool('I')}><Glyph icon="target" /><span class={style.choiceLabel}>意図確認</span><kbd>I</kbd></button>
        <button type="button" data-choice aria-pressed={draft().projectContext ? 'true':'false'}
          title="選択中プロジェクトの文脈を含めます（Ctrl＋Shift＋P）"
          aria-keyshortcuts="Control+Shift+p" onClick={() => tool('P')}><Glyph icon="folder" /><span class={style.choiceLabel}>Project context</span><kbd>P</kbd></button>
        <button type="button" data-choice aria-pressed={draft().webSearch ? 'true':'false'}
          title="この送信でWeb検索を使います（Ctrl＋Shift＋F）"
          aria-keyshortcuts="Control+Shift+f" onClick={() => tool('W')}><Glyph icon="globe" /><span class={style.choiceLabel}>Web検索</span><kbd>W</kbd></button>
        <button type="button" data-choice disabled={!!props.research}
          title="この送信でDeep Researchを開始します"
          aria-pressed={draft().research ? 'true':'false'} onClick={() => tool('D')}><Glyph icon="research" /><span class={style.choiceLabel}>Deep Research</span><kbd>D</kbd></button>
        <button type="button" data-choice title="対象のアプリを選択します" onClick={() => tool('A')}><Glyph icon="grid" /><span class={style.choiceLabel}>App context</span><kbd>A</kbd></button>
        <button type="button" data-choice title="ファイルを添付して送信します" onClick={() => tool('F')}><Glyph icon="clip" /><span class={style.choiceLabel}>ファイルを添付</span><kbd>F</kbd></button>
      </ComposerDialog>
    </Show>
    <Show when={popup() === 'search'}>
      <ConversationSearch anchor={()=>menu} session={props.id} project={project()} source={rows().findLast(row =>
        row.role === 'user' && row.is_active_branch !== false && !row.deleted_at && row.metadata?.attachments?.length)?.id}
        close={closePopup} open={(id,target) => {setPopup(undefined); props.open(id,target);}}/>
    </Show>
    <Show when={popup() === 'app'}>
      <AppPicker project={project()} initial={draft().app === undefined ? session()?.app_id ?? undefined : draft().app?.id}
        choose={app => {patch({app,research:false});closePopup();}} close={closePopup}/>
    </Show>
    <Show when={checking()} keyed>{snapshot =>
      <IntentDialog text={snapshot.text.trim()} session={props.id} project={project()} close={closePopup}
        choose={candidate => {
          closePopup();
          if (snapshot.previous === activeDraft && !snapshot.edit) {
            void send(false,candidate.label,false,snapshot);
            return;
          }
          if (snapshot !== activeDraft || !canSend()) {
            setError('原稿または会話の状態が変わりました。再度意図を確認してください。');
            return;
          }
          void send(false,candidate.label);
        }}/>}
    </Show>
    <Show when={panel()} keyed>{choice =>
      <Preferences startup={startup} anchor={()=>choice==='model'?modelAnchor:
        choice==='project'||choice==='agent'?menu.querySelector('summary')??undefined:undefined}
        panel={choice} characters={tools?.characters()} session={session()} settings={draft().settings}
        close={applied => {
          const restore = choice==='model' && (applied || document.activeElement?.closest('dialog')?.contains(document.getElementById('chat-options-title')));
          setPanel(undefined);
          if (restore) onSettled(() => {
            if (document.activeElement === document.body) composer.focus({preventScroll:true});
          });
        }}
        onSettings={(settings,projectName) => {
          if (settings.character_name !== activeDraft.settings.character_name) residentOffered = true;
          patch({settings,...(choice === 'project' && {projectChosen:true,projectName,app:undefined})});
          if (choice === 'project' && settings.project_id) props.followProject?.(settings.project_id);
          if (choice !== 'model') return;
          setSettingsError('');
          storePick(props.actor, chatMode(), {
            main_route: settings.main_route,
            character_name: props.id ? storedPick(props.actor, chatMode())?.character_name : settings.character_name,
          });
        }}
        onNotice={setNotice} onSession={setCurrent} />
    }</Show>
  </section>;
}
