import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { ChatRig } from '../../characters/ChatRig';
import { createVoicePlayback } from '../../characters/playback';

import { api, ApiError, json } from '../../../platform';
import { type Conversation, historyPath, path } from '../conversation';
import { Glyph } from '../MessageBody';
import type { CharacterCatalog, CharacterEntry, CharacterIdentity, ToolContext, ToolDialog } from '../tools';
import style from '../chat.module.css';
import { createVoice } from './voice';
import { createCall } from './Call';
import { createLorebookDialog } from './Lorebooks';
import { createPersonaDialog } from './Personas';
import { createSceneState } from './SceneState';
import { createBranchDialog } from './Branches';
import { createAutoTalk } from './AutoTalk';
import { createContextManager } from './ContextManager';
import { createSuggestions } from './Suggestions';
import { exportConversation, regenerateReply } from './chatActions';
import { Icon } from '../../../Icon';
import { findCharacter, forMode, kindOf, modeKind, modeOfKind } from './kind';

const tuning = { creativity: '創造性', detail: '描写の詳しさ', tempo: '展開の速さ', emotion: '感情表現' };

function AudioGlyph(props: { speaker?: boolean }) {
  return <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path d={props.speaker ? 'M3 8h4l5-4v16l-5-4H3zM16 8a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14'
      : 'M9 5a3 3 0 1 1 6 0v7a3 3 0 1 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v4'} />
  </svg>;
}

export function createTools(host: ToolContext) {
  const personal = createMemo(() => host.capabilities()?.profile === 'personal');
  const [characters, setCharacters] = createSignal<CharacterEntry[]>([]);
  const [roster, setRoster] = createSignal<CharacterCatalog>({ options: [] });
  // The catalog lists each character's management name (e.g. 鳴花ヒメ_U1); replies show the profile name.
  const [profileNames, setProfileNames] = createSignal<Record<string, string>>({});
  const [subjects, setSubjects] = createSignal<{ id: string; name: string }[]>([]);
  const [group, setGroup] = createSignal<string[]>([]);
  const [levels, setLevels] = createSignal<Record<string, number>>({});
  const character = createMemo(() => host.session()?.character_name || host.settings().character_name || '既定のキャラクター');
  const project = createMemo(() => host.session()?.project_id ?? host.settings().project_id);
  const [hidden, setHidden] = createSignal(false);
  const playback = createVoicePlayback();
  const voice = createVoice(() => ({
    ...(host.id() ? { conversation_session_id: host.id() } : {}),
    ...(project() ? { project_id: project()! } : {}),
  }), host.append, playback);
  createEffect(() => ({ connected: host.online() && personal(), character: character() }), (current, previous) => {
    if (!current.connected || previous && previous.character !== current.character) voice.cancel();
  });
  const call = createCall({ ...host, disabled: () => host.disabled() || voice.phase() !== 'idle' }, playback);
  const recording = createMemo(() => !['idle', 'playing'].includes(voice.phase()));
  const allowInput = createMemo(() => personal() && host.capabilities()?.features.voice_input === true);
  const allowOutput = createMemo(() => personal() && host.capabilities()?.features.tts_output === true && host.online() && !recording() && !call.busy());

  async function characterOptions(signal: AbortSignal): Promise<CharacterCatalog> {
    const response = await api<{ character_options?: CharacterEntry[]; characters?: string[]; current?: string }>('/api/characters', { signal });
    const options = response.character_options?.length ? response.character_options
      : (response.characters ?? []).map(name => ({ slug: name, name }));
    return { options, current: response.current };
  }
  /** 現在のモードの種別だけに絞った選択肢。既定が別の種別なら、モードに合う先頭を既定にする。 */
  function scoped(list: CharacterCatalog): CharacterCatalog {
    const mode = host.mode?.();
    if (!mode) return list;
    const options = forMode(list.options, mode);
    const fallback = findCharacter(list.options, list.current ?? '');
    // 不明・一覧に無い既定はサーバーの一覧でもロールプレイと判定されないため、エージェント側に属する。
    const fits = fallback ? options.includes(fallback) : mode === 'agent';
    if (fits) return { options, current: list.current };
    return { options, current: options[0]?.slug, noDefault: true };
  }
  async function pickerOptions(signal: AbortSignal): Promise<CharacterCatalog> {
    const list = await characterOptions(signal);
    setRoster(list);
    return scoped(list);
  }
  // The route button shows the chosen character's face before the menu is opened.
  createEffect(() => host.online() && personal(), active => {
    if (!active) return;
    const request = new AbortController();
    void characterOptions(request.signal).then(list => {
      if (!request.signal.aborted) setRoster(list);
    }).catch(() => { /* The button keeps the character name without an image. */ });
    void api<{ characters?: { slug?: string; shared_profile_snapshot?: { profile?: { name?: string } } | null }[] }>(
      '/api/characters/manage', { signal: request.signal }).then(data => {
      if (request.signal.aborted) return;
      const names: Record<string, string> = {};
      for (const row of data.characters ?? []) {
        const name = row.shared_profile_snapshot?.profile?.name?.trim();
        if (row.slug && name) names[row.slug] = name;
      }
      setProfileNames(names);
    }).catch(() => { /* The management name stays. */ });
    return () => request.abort();
  });
  const isAgentMode = () => host.mode?.() === 'agent';
  const identity = createMemo((): CharacterIdentity | undefined => {
    // エージェントモードではキャラクター表示（下部バー・選択 UI）を出さない。
    if (!personal() || isAgentMode() || host.session()?.is_group_chat) return undefined;
    const chosen = host.session()?.character_name || host.settings().character_name || '';
    const shown = chosen || roster().current || '';
    const entry = roster().options.find(row => row.slug === shown || row.name === shown);
    // Before the catalogue arrives only the internal slug is known, which is not a name to show.
    const unnamed = roster().options.length ? shown || '既定のキャラクター' : '…';
    return { name: profileNames()[entry?.slug ?? shown] || entry?.name || unnamed, avatar: entry?.avatar_url };
  });
  function defaultCharacter() {
    const list = roster();
    if (!personal() || isAgentMode() || !list.options.length) return undefined;
    const current = scoped(list).current;
    return current ? findCharacter(list.options, current)?.slug : undefined;
  }
  async function changeCharacter(session:Conversation,slug:string,signal:AbortSignal) {
    const result = await api<{session:Conversation}>(path(session.id),
      {...json('PUT',{character_name:slug}),signal});
    if (result.session?.id !== session.id || result.session.character_name !== slug)
      throw new ApiError(409,'キャラクターの変更を確認できませんでした。');
    return result.session;
  }
  async function loadCharacters(signal:AbortSignal) {
    const list = await pickerOptions(signal);
    setCharacters(list.options);
    setGroup([]);
  }
  function modeOf(name: string) {
    const row = findCharacter(roster().options, name);
    return row ? modeOfKind(kindOf(row)) : undefined;
  }
  // キャラクターモードの新しい会話はロールプレイ用キャラクターを既定にする。エージェントモードでは付与しない。
  createEffect(() => {
    const mode = host.mode?.();
    const list = roster();
    if (!mode || mode === 'agent' || !personal() || host.id() || host.session() || !list.options.length) return undefined;
    const settings = host.settings();
    const chosen = settings.character_name;
    const picked = chosen ? findCharacter(list.options, chosen) : undefined;
    if (picked && kindOf(picked) === modeKind(mode)) return undefined;
    const fitted = scoped(list);
    if (!chosen && !fitted.noDefault) return undefined;
    return fitted.current && fitted.current !== chosen ? { settings, slug: fitted.current } : undefined;
  }, next => {
    if (next) host.setSettings({ ...next.settings, character_name: next.slug });
  });

  const createGroup: ToolDialog = {
    title: 'グループを作成',
    submitLabel: '作成',
    load: loadCharacters,
    body: () => <div class={style.members}>
      <For each={characters()}>{row => <label>
        <input type="checkbox" checked={group().includes(row.slug)}
          onChange={e => setGroup(e.currentTarget.checked ? [...group(), row.slug] : group().filter(v => v !== row.slug))} />
        {row.name}
      </label>}</For>
    </div>,
    async save(signal) {
      if (!group().length) throw new ApiError(400, 'キャラクターを1人以上選んでください。');
      const result = await api<{ session: Conversation }>(historyPath + '/group', {
        ...json('POST', { character_names: group(), project_id: project() }), signal,
      });
      if (!result.session?.id) throw new ApiError(502, '会話の作成結果を確認できませんでした。履歴を確認してください。');
      if (!signal.aborted) host.openSession(result.session.id);
    },
  };
  const inspect: ToolDialog = {
    title: 'キャラクターの記憶と状態',
    async load(signal) {
      const people = await api<{ characters: { id: string; name: string }[] }>(path(host.id()) + '/character-engine', { signal });
      setSubjects(people.characters);
      // With one character there is nothing to choose.
      const [only, ...others] = people.characters;
      if (only && !others.length && !signal.aborted) host.navigate('characters', only.id, host.id());
    },
    body: () => <For each={subjects()} fallback={<p>ロールプレイ用キャラクターなし</p>}>{row =>
      <button type="button" class="outline" onClick={() => host.navigate('characters', row.id, host.id())}>{row.name}の状態を表示</button>
    }</For>,
  };
  const lorebooks = createLorebookDialog(host);
  const personas = createPersonaDialog(host);
  const sceneState = createSceneState(host);
  const branches = createBranchDialog(host);
  /** キャラクターモードで開いている会話。エージェントモードにはロールプレイの操作を出さない。 */
  const characterMode = () => personal() && host.mode?.() === 'character';
  const characterChat = () => characterMode() && !!host.session();
  const talk = createAutoTalk(host, characterChat);
  const context = createContextManager(host, characterChat);
  const suggestions = createSuggestions(host, characterMode, () => scoped(roster()).options);
  // 原版は会話を開いた時点で場面状態を読み、無ければ既定値を保存する。
  // 種別の確認前にエージェントの会話へ書かないよう、ロールプレイ用キャラクターと分かってから行う。
  createEffect(() => {
    const session = host.session();
    if (!characterChat() || !host.online() || !session || session.id !== host.id()) return undefined;
    const names = session.is_group_chat ? session.group_character_names ?? [] : [session.character_name];
    return names.some(name => modeOf(name) === 'character') ? session.id : undefined;
  }, id => {
    if (id) void sceneState.load().catch(() => { /* The dialog reports and retries. */ });
  });
  function regenerate() {
    void host.manage('再生成中…', async (_, signal) => {
      const session = host.session();
      if (!session) return;
      await sceneState.flush();
      host.accepted(await regenerateReply(session, host.projectContext(), host.reloadMessages, signal));
    });
  }
  const roleplay: ToolDialog = {
    title: '会話の表現',
    async load(signal) {
      const response = await api<{ rp_settings: Record<string, number> }>(path(host.id()) + '/rp-settings', { signal });
      setLevels(response.rp_settings);
    },
    body: () => <For each={Object.entries(tuning)}>{([key, name]) =>
      <label>{name}　{Math.round((levels()[key] ?? 0.5) * 100)}%
        <input type="range" min="0" max="1" step="0.05" value={levels()[key] ?? 0.5}
          onInput={e => setLevels({ ...levels(), [key]: Number(e.currentTarget.value) })} />
      </label>
    }</For>,
    async save(signal) {
      const session = host.session();
      if (!session) throw new ApiError(409, '会話が見つかりません。');
      const result = await api<{ rp_settings: Record<string, number> }>(path(session.id) + '/rp-settings',
        { ...json('PUT', levels()), signal });
      host.setSession({ ...session, rp_settings: result.rp_settings });
    },
  };

  return {
    characters: () => personal() && !isAgentMode() && !host.session()?.is_group_chat ? {load:pickerOptions,change:changeCharacter} : undefined,
    identity,
    defaultCharacter,
    modeOf,
    inspect: () => { if (personal() && host.id()) host.open(inspect); },
    updatesHistory: (type: string) => personal() && type === 'live_voice.event',
    playing: () => voice.phase() === 'playing',
    busy: () => recording() || call.busy() || talk.busy(), error: voice.error,
    scene: () => <Show when={personal() && !hidden() && host.actor()}>
      <ChatRig host={host} playback={playback} recording={recording()} hide={() => setHidden(true)}
        name={identity()?.name}/>
    </Show>,
    panel: () => <>{call.panel()}{suggestions.panel()}{talk.panel()}</>,
    cancel: () => { call.cancel(); voice.cancel(); talk.cancel(); playback.clear(); },
    flush: sceneState.flush,
    menu:() => <Show when={personal()}>
      {call.menu()}
      <Show when={hidden()}><button onClick={() => setHidden(false)}>アバターを表示</button></Show>
      <Show when={!host.id()}>
        <button disabled={host.disabled()} onClick={() => host.open(createGroup)}>グループを作成</button>
      </Show>
      {suggestions.menu()}
      <Show when={host.session()}>
        <Show when={host.mode?.() !== 'agent'}>
          <button disabled={host.disabled()} onClick={() => host.open(roleplay)}>会話の表現</button>
          <button disabled={host.disabled()} onClick={() => host.open(inspect)}>キャラクターの記憶と状態</button>
          <button disabled={host.disabled()} onClick={() => host.open(lorebooks)}>LoreBook</button>
          <button disabled={host.disabled()} onClick={() => host.open(personas)}>ペルソナ</button>
        </Show>
        <Show when={characterChat()}>
          <button disabled={host.disabled()} onClick={() => host.open(sceneState.dialog)}>シーン状態</button>
          <button disabled={host.disabled()} onClick={() => host.open(context.dialog)}>文脈の管理</button>
          <button disabled={host.disabled()} onClick={() => host.open(branches)}>分岐の管理</button>
          <button disabled={host.disabled()} title="すべての分岐と発言を JSON ファイルに保存"
            onClick={() => void host.manage('書き出し中…', (id, signal) => exportConversation(id, signal))}>
            チャットを JSON に書き出す</button>
        </Show>
      </Show>
    </Show>,
    action: () => <>{context.meter()}{call.action()}<Show when={allowInput() && !call.busy() && !host.room?.()}>
      <button type="button" class={['icon', recording() && style.danger]} title="音声入力"
        aria-label={voice.phase() === 'recording' ? '録音を終了' : '音声入力'}
        disabled={host.working() || !host.online() || !['idle', 'recording'].includes(voice.phase())}
        onClick={() => void voice.record()}>
        <Show when={voice.phase() === 'recording'} fallback={<AudioGlyph />}><Glyph icon="stop" /></Show>
      </button>
    </Show></>,
    status: () => <Show when={recording()}>
      <span role="status">{voice.phase() === 'recording' ? voice.heard() || '録音中…' : voice.phase() === 'starting' ? 'マイクを準備中…' : '音声を認識中…'}</span>
      <button onClick={voice.cancel}>キャンセル</button>
    </Show>,
    message: (row: import('../conversation').ChatMessage) => <>
      <Show when={allowOutput() && row.role === 'assistant' && !!row.content}>
        <button class="icon" title={voice.playingId() === row.id ? '読み上げを停止' : '読み上げ'}
          aria-label={voice.playingId() === row.id ? '読み上げを停止' : '読み上げ'}
          onClick={() => void voice.speak(row.id, row.content, row.metadata?.character_name || character())}>
          <Show when={voice.playingId() === row.id} fallback={<AudioGlyph speaker />}><Glyph icon="stop" /></Show>
        </button>
      </Show>
      <Show when={characterChat() && row.role === 'assistant' && !row.metadata?.delivery_kind && host.last()?.id === row.id}>
        <button type="button" class="icon" aria-label="再生成" disabled={host.disabled()} onClick={regenerate}
          title="再生成">
          <Icon name="reload" />
        </button>
      </Show>
    </>,
  };
}
