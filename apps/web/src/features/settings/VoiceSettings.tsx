import { createEffect, createMemo, createSignal, For, lazy, onCleanup, onSettled, Show } from 'solid-js';
import { api, json, message, type ScreenProps } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { persona } from '../../shell/persona';
import { manage } from '../characters/api';
import { localTtsStore } from '../local-tts/store';
import {
  currentModelForCharacter,
  engineSwitchBody,
  isAbortError,
  isServerUnreachable,
  modelLabelForEngine,
  modelOptionsForEngine,
  models as dramaModels,
  modelUpdateBody,
  normalizeVoiceEngine,
  readDraft,
  readVoice,
  readVoiceView,
  unavailable,
  verifyCharacter,
  voiceEngineLabel,
  voiceEngines,
  voicePath,
  type VoiceCharacter,
  type VoiceView,
} from '../personal-integrations/DramaVoice';
import { createAutosave, readBeforeWrite } from './autosave';
import { LOCAL_TTS_VOICE_LABELS, useLocalTtsChange } from './LocalTts';
import { Disclosure, Row, ServiceState, Switch } from './Section';
import { useSources } from './source';
import css from './page.module.css';

// edition:personal begin voice
const VoiceInput = lazy(() => import('./VoiceInput'));
const LocalTts = lazy(() => import('./LocalTts'));
const Drama = lazy(() => import('../personal-integrations/Drama'));
const VoiceDesign = lazy(() => import('../personal-integrations/VoiceDesign'));
// edition:personal end voice

type CharacterOption = { id: string; name: string; slug: string };
type DramaHealth = {
  state: 'checking' | 'ok' | 'down' | 'server_down';
  error?: string;
  models?: string[];
};
type GeminiHealth = {
  state: 'idle' | 'checking' | 'ok' | 'unconfigured' | 'down' | 'server_down';
  error?: string;
};
type PanelKey = 'drama' | 'voicedesign' | 'local-tts';
type ReachState = 'unknown' | 'ok' | 'unreachable';

const READONLY_REASON_ID = 'voice-readonly-reason';

export default function VoiceSettings(props: { screen: ScreenProps }) {
  const update = useLocalTtsChange();
  const ttsEnabled = () =>
    import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' &&
    props.screen.capabilities?.profile === 'personal' &&
    props.screen.capabilities?.features.tts_output === true;

  const sources = useSources();
  const [characters, setCharacters] = createSignal<CharacterOption[]>([]);
  const [charError, setCharError] = createSignal('');
  const [charLoading, setCharLoading] = createSignal(true);
  const [selectedId, setSelectedId] = createSignal('');
  const [voiceView, setVoiceView] = createSignal<VoiceView>();
  const [voiceError, setVoiceError] = createSignal('');
  const [voiceRevision, setVoiceRevision] = createSignal(0);
  const [charReach, setCharReach] = createSignal<ReachState>('unknown');
  const [voiceReach, setVoiceReach] = createSignal<ReachState>('unknown');
  const [auxReach, setAuxReach] = createSignal<ReachState>('unknown');
  const serverUnreachable = createMemo(() => {
    if (!props.screen.online) return true;
    if (charReach() === 'ok' || voiceReach() === 'ok' || auxReach() === 'ok') return false;
    return charReach() === 'unreachable' || voiceReach() === 'unreachable';
  });
  let dramaHealthCtrl: AbortController | undefined;
  let geminiHealthCtrl: AbortController | undefined;
  onCleanup(() => {
    dramaHealthCtrl?.abort();
    geminiHealthCtrl?.abort();
  });
  const [selectedEngine, setSelectedEngine] = createSignal('');
  const [selectedModel, setSelectedModel] = createSignal('');
  const [health, setHealth] = createSignal<DramaHealth>({ state: 'checking' });
  const [geminiHealth, setGeminiHealth] = createSignal<GeminiHealth>({ state: 'idle' });

  const initialSub = createMemo(() => {
    const raw = props.screen.route.sub ?? '';
    const [section = '', target = ''] = raw.split(':');
    return { section, target };
  });

  const [openPanel, setOpenPanel] = createSignal<string>(() => {
    const sec = initialSub().section;
    return ['local-tts', 'drama', 'voicedesign'].includes(sec) ? sec : '';
  });

  createEffect(() => props.screen.route.sub, sub => {
    if (!sub) return;
    const [sec = '', target = ''] = sub.split(':');
    if (['local-tts', 'drama', 'voicedesign'].includes(sec)) {
      setOpenPanel(sec);
      if (target) setSelectedId(target);
    } else if (characters().some(c => c.id === sub)) {
      setSelectedId(sub);
    }
  });

  async function loadCharacters() {
    setCharLoading(true);
    setCharError('');
    try {
      const cat = sources.get<{ success: boolean; characters: CharacterOption[] }>(manage);
      if (cat.error()) cat.refresh();
      const data = await cat.read();
      const rows = Array.isArray(data?.characters) ? data.characters : [];
      setCharacters(rows);
      setCharReach('ok');
      const wanted = initialSub().target || (
        !['local-tts', 'drama', 'voicedesign'].includes(initialSub().section) ? initialSub().section : ''
      );
      if (wanted && rows.some(r => r.id === wanted)) {
        setSelectedId(wanted);
      } else if (!selectedId() && rows[0]) {
        setSelectedId(rows[0].id);
      }
    } catch (reason) {
      if (isAbortError(reason)) return;
      if (isServerUnreachable(reason)) {
        setCharReach('unreachable');
        setCharError('AoiTalk サーバーに接続できません。');
      } else {
        setCharReach('ok');
        setCharError('AoiTalk サーバーからキャラクター一覧を取得できませんでした。' + message(reason));
      }
    } finally {
      setCharLoading(false);
    }
  }

  async function checkDramaHealth() {
    if (!ttsEnabled()) return;
    if (!props.screen.online) {
      setHealth({ state: 'server_down', error: 'AoiTalk サーバーに接続できません。' });
      return;
    }
    dramaHealthCtrl?.abort();
    const ctrl = new AbortController();
    dramaHealthCtrl = ctrl;
    setHealth({ state: 'checking' });
    try {
      const status = await api<{ status?: string; healthy?: boolean }>('/api/tts/drama3/health', { timeoutMs: 15_000, signal: ctrl.signal });
      if (ctrl.signal.aborted) return;
      setAuxReach('ok');
      if (status && status.healthy !== false && !['failed', 'error', 'unavailable'].includes(status.status ?? '')) {
        let modelNames: string[] = [];
        try {
          const list = await api<{ data?: { id: string }[] }>('/api/tts/drama3/models', { timeoutMs: 6000, signal: ctrl.signal });
          if (ctrl.signal.aborted) return;
          if (Array.isArray(list?.data)) {
            modelNames = dramaModels
              .filter(([id]) => list.data!.some(item => item.id === id))
              .map(([, label]) => label);
          }
        } catch {
          // Health is already confirmed; model listing is optional context.
        }
        setHealth({
          state: 'ok',
          models: modelNames,
        });
      } else {
        setHealth({
          state: 'down',
          error: 'Drama3 の音声サービスが停止しているため試聴・合成は使えません。',
        });
      }
    } catch (reason) {
      if (ctrl.signal.aborted || isAbortError(reason)) return;
      if (isServerUnreachable(reason)) {
        setAuxReach('unreachable');
        setHealth({
          state: 'down',
          error: 'Drama3 の音声サービスの状態を取得できませんでした。',
        });
      } else {
        setAuxReach('ok');
        setHealth({
          state: 'down',
          error: 'Drama3 の音声サービスが停止しているため試聴・合成は使えません。',
        });
      }
    }
  }

  async function checkGeminiHealth() {
    if (!ttsEnabled()) return;
    if (!props.screen.online) {
      setGeminiHealth({ state: 'server_down', error: 'AoiTalk サーバーに接続できません。' });
      return;
    }
    geminiHealthCtrl?.abort();
    const ctrl = new AbortController();
    geminiHealthCtrl = ctrl;
    setGeminiHealth({ state: 'checking' });
    try {
      const catalog = await api<{ available?: boolean; api_key_configured?: boolean }>('/api/tts/gemini/catalog', { timeoutMs: 6000, signal: ctrl.signal });
      if (ctrl.signal.aborted) return;
      setAuxReach('ok');
      if (catalog?.available) {
        setGeminiHealth({ state: 'ok' });
      } else if (catalog && !catalog.api_key_configured) {
        setGeminiHealth({ state: 'unconfigured', error: 'Gemini の API キーが未設定のため利用できません。' });
      } else {
        setGeminiHealth({ state: 'down', error: 'Gemini TTS を利用できません。' });
      }
    } catch (reason) {
      if (ctrl.signal.aborted || isAbortError(reason)) return;
      if (isServerUnreachable(reason)) {
        setAuxReach('unreachable');
        setGeminiHealth({ state: 'down', error: 'Gemini TTS の状態を取得できませんでした。' });
      } else {
        setAuxReach('ok');
        setGeminiHealth({ state: 'down', error: message(reason) });
      }
    }
  }

  onSettled(() => {
    void loadCharacters();
    void localTtsStore.refreshStatus();
    if (ttsEnabled()) void checkDramaHealth();
  });

  function syncFromView(view: VoiceView) {
    setVoiceView(view);
    const engineId = normalizeVoiceEngine(view.character.voice_engine);
    setSelectedEngine(engineId);
    setSelectedModel(currentModelForCharacter(view.character, engineId));
  }

  createEffect(() => [selectedId(), voiceRevision(), props.screen.user?.id] as const, ([id, _rev, userId]) => {
    if (!id || !userId || !ttsEnabled()) return;
    const controller = new AbortController();
    setVoiceError('');
    void readVoiceView(id, userId, controller.signal)
      .then(view => {
        if (!controller.signal.aborted) {
          setVoiceReach('ok');
          syncFromView(view);
        }
      })
      .catch(reason => {
        if (controller.signal.aborted || isAbortError(reason)) return;
        if (isServerUnreachable(reason)) {
          setVoiceReach('unreachable');
          setVoiceError('AoiTalk サーバーに接続できません。');
        } else {
          setVoiceReach('ok');
          setVoiceError('AoiTalk サーバーから音声設定を取得できませんでした（' + message(reason) + '）');
        }
      });
    return () => controller.abort();
  });

  const selectedCharacter = createMemo(() => characters().find(c => c.id === selectedId()) ?? characters()[0]);
  const voiceRow = createMemo(() => {
    const view = voiceView();
    if (!view) return undefined;
    return !selectedId() || view.character.id === selectedId() ? view.character : undefined;
  });
  const canEditVoice = createMemo(() => {
    const view = voiceView();
    return Boolean(view && view.character.id === selectedCharacter()?.id && view.editable && props.screen.online);
  });
  const readonlyReason = createMemo(() => {
    const view = voiceView();
    if (!view || view.character.id !== selectedCharacter()?.id) return '';
    return view.readonlyReason;
  });

  const engineOptions = createMemo(() => {
    const current = selectedEngine();
    // 選択肢を作り直すとブラウザが先頭を選び直すので、元の組をそのまま使う。
    const list: (readonly [string, string])[] = [...voiceEngines];
    if (current && !list.some(([id]) => id === current)) {
      list.splice(list.length - 1, 0, [current, voiceEngineLabel(current)]);
    }
    return list;
  });

  const modelOptions = createMemo(() => {
    const base = modelOptionsForEngine(selectedEngine());
    if (!base.length) return [];
    const current = selectedModel();
    const list = [...base];
    if (current && !list.some(([id]) => id === current)) {
      list.push([current, current]);
    }
    return list;
  });

  createEffect(() => selectedEngine(), eng => {
    if (eng === 'gemini_tts' && geminiHealth().state === 'idle' && ttsEnabled()) {
      void checkGeminiHealth();
    }
  });

  // 方式とモデルは同じキャラクターの行へ書くので、1つの保存にまとめて順番と最後の値を保つ。
  type VoiceEdit = { character: VoiceCharacter; user: string; engine: string; models: Record<string, string> };
  let edit: VoiceEdit | undefined;
  const [editedField, setEditedField] = createSignal<'engine' | 'model'>('engine');

  const voiceSave = createAutosave(async () => {
    const started = edit;
    if (!started) return;
    const { user } = started;
    const id = started.character.id;
    // 方式だけの変更はほかの値に触れないので、読み直さずに送る。
    const latest = Object.keys(started.models).length
      ? await readBeforeWrite(signal => readVoice(id, user, signal), started.character)
      : started.character;
    // 読み直しの間に同じキャラクターをもう一度変えていれば、その最後の値を送る。
    const sent = edit?.character.id === id ? edit : started;
    let body: { voice_engine: string; voice_parameters?: Record<string, unknown> } = engineSwitchBody(sent.engine);
    for (const [target, model] of Object.entries(sent.models)) {
      const parameters = modelUpdateBody(
        { ...latest, voice_parameters: body.voice_parameters ?? latest.voice_parameters ?? {} }, target, model,
      ).voice_parameters;
      body = { voice_engine: body.voice_engine, voice_parameters: parameters };
    }
    const reply = await api<{ success: boolean; character: VoiceCharacter }>(voicePath(id), {
      ...json('PUT', body),
      keepalive: true,
    });
    const persisted = verifyCharacter(reply, id, user);
    if (normalizeVoiceEngine(persisted.voice_engine) !== body.voice_engine) throw unavailable();
    setVoiceReach('ok');
    if (edit === sent) edit = undefined;
    if (voiceView()?.character.id !== id) return;
    const view = { character: persisted, editable: true, readonlyReason: '' };
    if (edit) setVoiceView(view);
    else syncFromView(view);
  }, 'voice-engine', () => {
    const staticRow = voiceRow();
    const scope = staticRow?.id ?? '';
    const staticField = editedField();
    function state(engine: string, model: string) {
      return {
        scope, value: { engine, model },
        label: staticField === 'model' ? '読み上げモデル' : '読み上げ方式',
        display: staticField === 'model' ? modelLabelForEngine(engine, model) : voiceEngineLabel(engine),
        restore(): void | false {
          const character = voiceRow();
          const user = props.screen.user?.id;
          if (!user || !character || character.id !== scope || !canEditVoice()) return false;
          setSelectedEngine(engine);
          setSelectedModel(model);
          setEditedField(staticField);
          edit = { character, user, engine, models: staticField === 'model' ? { [engine]: model } : {} };
        },
      };
    }
    return {
      ...state(selectedEngine(), selectedModel()),
      before: () => staticRow ? state(normalizeVoiceEngine(staticRow.voice_engine), currentModelForCharacter(staticRow)) : undefined,
    };
  });

  function changeVoice(row: VoiceCharacter, engine: string, model?: string) {
    const user = props.screen.user?.id;
    if (!user) return;
    const models = edit?.character.id === row.id ? edit.models : {};
    edit = { character: row, user, engine, models: model === undefined ? models : { ...models, [engine]: model } };
    voiceSave.change(true);
  }

  function handleCharacterSelect(next: string) {
    if (next === selectedId()) return;
    void voiceSave.flush();
    voiceSave.reset();
    setSelectedId(next);
  }

  function handleEngineChange(next: string) {
    const row = voiceRow();
    if (!row || !canEditVoice()) return;
    const normalized = normalizeVoiceEngine(next);
    setSelectedEngine(normalized);
    setSelectedModel(edit?.models[normalized] ?? currentModelForCharacter(row, normalized));
    setEditedField('engine');
    changeVoice(row, normalized);
  }

  function handleModelChange(next: string) {
    const row = voiceRow();
    if (!row || !canEditVoice()) return;
    setSelectedModel(next);
    setEditedField('model');
    changeVoice(row, normalizeVoiceEngine(selectedEngine()), next);
  }

  function handleEmbeddedUpdated(persisted: VoiceCharacter) {
    if (persisted.id !== selectedCharacter()?.id) return;
    syncFromView({ character: persisted, editable: true, readonlyReason: '' });
  }

  const localSummary = () => {
    const s = localTtsStore.settings();
    const state = localTtsStore.installed() ? '導入済み' : '未導入';
    const voiceLabel = LOCAL_TTS_VOICE_LABELS[s.voice] ?? s.voice;
    return `${state} ・ ${voiceLabel} ・ ${s.speed.toFixed(2)}x`;
  };

  const dramaSummary = () => {
    const h = health();
    const stateText = h.state === 'ok' ? '稼働中' : h.state === 'checking' ? '確認中' : '停止中';
    const row = voiceRow();
    if (!row) return stateText;
    const draft = readDraft(row);
    const modelText = modelLabelForEngine('drama3_tts', draft.model);
    const voiceMode = draft.fixed ? '固定音声' : '参照音声';
    return `モデル ${modelText} ・ ${voiceMode} ・ ${stateText}`;
  };

  const voiceDesignSummary = () => {
    const row = voiceRow();
    if (!row) return '声質と演技から声を作成';
    const params = row.voice_parameters ?? {};
    const modelText = modelLabelForEngine('irodori_tts', typeof params.irodori_model === 'string' ? params.irodori_model : undefined);
    const hasDesign = typeof params.voice_caption === 'string' && params.voice_caption.trim().length > 0;
    const seedText = typeof params.seed === 'number' ? ` ・ Seed ${params.seed}` : '';
    return hasDesign ? `モデル ${modelText}${seedText}` : `モデル ${modelText} ・ 声質と演技から声を作成`;
  };

  const orderedPanels = createMemo<readonly PanelKey[]>(() => {
    const eng = selectedEngine();
    if (eng === 'irodori_tts') return ['voicedesign', 'drama', 'local-tts'];
    if (eng === 'local_tts') return ['local-tts', 'drama', 'voicedesign'];
    return ['drama', 'voicedesign', 'local-tts'];
  });

  const childScreen = (section: string): ScreenProps => ({
    ...props.screen,
    route: { section: 'settings', id: section, ...(selectedId() ? { sub: selectedId() } : {}) },
  });

  function retryAll() {
    void loadCharacters();
    setVoiceRevision(n => n + 1);
    if (selectedEngine() === 'gemini_tts') void checkGeminiHealth();
    else void checkDramaHealth();
  }

  function renderServiceState() {
    const eng = selectedEngine();
    if (eng === 'drama3_tts') {
      const h = health();
      const statusText = h.state === 'ok' ? ['稼働中', ...(h.models ?? [])].join(' ・ ') : h.state === 'checking' ? '確認中…' : '停止中';
      const tone = h.state === 'ok' ? 'ok' : h.state === 'checking' ? 'neutral' : 'warn';
      return (
        <ServiceState
          name="Drama3 の音声サービス"
          status={statusText}
          tone={tone}
          error={h.state === 'server_down' ? undefined : h.error}
          actionLabel={h.state === 'down' ? 'Drama3 の音声サービスの起動を試す' : 'Drama3 の音声サービスの状態を確認'}
          onAction={() => void checkDramaHealth()}
          actionDisabled={h.state === 'checking' || !props.screen.online}
          setting="Drama3 の音声サービス"
        />
      );
    }
    if (eng === 'irodori_tts') {
      const params = voiceRow()?.voice_parameters ?? {};
      const configured = typeof params.voice_caption === 'string' && params.voice_caption.trim().length > 0;
      return (
        <ServiceState
          name="声デザイン（Irodori）の状態"
          status={configured ? '設定済み' : '選択中'}
          tone={configured ? 'ok' : 'neutral'}
          setting="声デザイン（Irodori）の状態"
        />
      );
    }
    if (eng === 'gemini_tts') {
      const g = geminiHealth();
      const statusText = g.state === 'ok'
        ? '利用可能'
        : g.state === 'checking'
          ? '確認中…'
          : g.state === 'unconfigured'
            ? 'APIキー未設定'
            : g.state === 'down'
              ? '利用不可'
              : '未確認';
      const tone = g.state === 'ok' ? 'ok' : g.state === 'checking' || g.state === 'idle' ? 'neutral' : 'warn';
      return (
        <ServiceState
          name="Gemini TTS の状態"
          status={statusText}
          tone={tone}
          error={g.state === 'server_down' ? undefined : g.error}
          actionLabel="Gemini TTS の状態を確認"
          onAction={() => void checkGeminiHealth()}
          actionDisabled={g.state === 'checking' || !props.screen.online}
          setting="Gemini TTS の状態"
        />
      );
    }
    if (eng) {
      const label = voiceEngineLabel(eng);
      return (
        <ServiceState
          name={`${label} の音声サービス`}
          status="選択中"
          tone="neutral"
          setting="読み上げ方式の状態"
        />
      );
    }
    return (
      <ServiceState
        name="読み上げ方式の状態"
        status="未設定"
        tone="neutral"
        setting="読み上げ方式の状態"
      />
    );
  }

  function renderPanel(panel: PanelKey) {
    if (panel === 'drama') {
      return (
        <Disclosure
          title="Drama3 の詳細"
          summary={dramaSummary()}
          sub="drama"
          setting="Drama3 の詳細"
          open={openPanel() === 'drama'}
          onToggle={open => { if (open) setOpenPanel('drama'); else if (openPanel() === 'drama') setOpenPanel(''); }}
        >
          <Show
            when={voiceRow()}
            fallback={
              <p class="muted">
                {voiceError() ? 'AoiTalk サーバーから音声設定を取得できていません。' : 'キャラクターの音声設定を読み込み中…'}
              </p>
            }
          >
            {row => (
              <Drama
                screen={childScreen('drama')}
                embedded={{
                  get character() { return row(); },
                  get editable() { return canEditVoice(); },
                  get readonlyReason() { return readonlyReason(); },
                  get readonlyReasonId() { return readonlyReason() ? READONLY_REASON_ID : undefined; },
                  onUpdated: handleEmbeddedUpdated,
                  onReload: () => setVoiceRevision(n => n + 1),
                }}
              />
            )}
          </Show>
        </Disclosure>
      );
    }
    if (panel === 'voicedesign') {
      return (
        <Disclosure
          title="声デザイン"
          summary={voiceDesignSummary()}
          sub="voicedesign"
          setting="声デザイン"
          open={openPanel() === 'voicedesign'}
          onToggle={open => { if (open) setOpenPanel('voicedesign'); else if (openPanel() === 'voicedesign') setOpenPanel(''); }}
        >
          <Show
            when={voiceRow()}
            fallback={
              <p class="muted">
                {voiceError() ? 'AoiTalk サーバーから音声設定を取得できていません。' : 'キャラクターの音声設定を読み込み中…'}
              </p>
            }
          >
            {row => (
              <VoiceDesign
                screen={childScreen('voicedesign')}
                embedded={{
                  get character() { return row(); },
                  get editable() { return canEditVoice(); },
                  get readonlyReason() { return readonlyReason(); },
                  get readonlyReasonId() { return readonlyReason() ? READONLY_REASON_ID : undefined; },
                  onUpdated: handleEmbeddedUpdated,
                }}
              />
            )}
          </Show>
        </Disclosure>
      );
    }
    return (
      <Disclosure
        title="この端末での読み上げ"
        summary={localSummary()}
        sub="local-tts"
        setting="この端末での読み上げ"
        open={openPanel() === 'local-tts'}
        onToggle={open => { if (open) setOpenPanel('local-tts'); else if (openPanel() === 'local-tts') setOpenPanel(''); }}
      >
        <LocalTts screen={props.screen} />
      </Disclosure>
    );
  }

  return (
    <div>
      <Show when={!props.screen.online || serverUnreachable()}>
        <p role="alert" class={css.sourceError}>
          <span>AoiTalk サーバーに接続できません。</span>
          <button type="button" class="outline" onClick={retryAll}>AoiTalk サーバーへ再接続</button>
        </p>
      </Show>

      <Show when={charError() && !serverUnreachable()}>
        <p role="alert" class={css.sourceError}>
          <span>{charError()}</span>
          <button type="button" class="outline" onClick={() => void loadCharacters()}>一覧を再取得</button>
        </p>
      </Show>

      <Show when={voiceError() && !serverUnreachable()}>
        <p role="alert" class={css.sourceError}>
          <span>{voiceError()}</span>
          <button type="button" class="outline" onClick={() => setVoiceRevision(n => n + 1)}>音声設定を再取得</button>
        </p>
      </Show>

      <div class={css.rows}>
        {/* 1. 対象キャラクター */}
        <Row
          label={`対象${persona.noun}`}
          setting="対象キャラクター"
        >
          <Show when={readonlyReason()}><span id={READONLY_REASON_ID}>{readonlyReason()}</span></Show>
          <Show
            when={characters().length > 0}
            fallback={<span class="muted">{charLoading() ? '読み込み中…' : '未登録'}</span>}
          >
            <ComboBox
              label={`対象${persona.noun}`}
              value={selectedCharacter()?.id ?? ''}
              options={characters().map(item => ({ value: item.id, label: item.name }))}
              change={handleCharacterSelect}
            />
          </Show>
          <button type="button" class="outline" onClick={() => props.screen.navigate('characters', selectedCharacter()?.id)}>
            {persona.noun}管理を開く
          </button>
        </Row>

        <Show when={ttsEnabled()}>
          {/* 2. 読み上げ方式 */}
          <Row
            label="読み上げ方式"
            save={editedField() === 'engine' ? voiceSave : undefined}
            onReload={() => setVoiceRevision(n => n + 1)}
            setting="読み上げ方式"
          >
            <Show
              when={voiceRow()}
              fallback={<span class="muted">{voiceError() ? '取得できていません' : '読み込み中…'}</span>}
            >
              <select
                aria-label="読み上げ方式"
                aria-describedby={readonlyReason() ? READONLY_REASON_ID : undefined}
                disabled={!canEditVoice()}
                value={selectedEngine()}
                onChange={e => handleEngineChange(e.currentTarget.value)}
              >
                <For each={engineOptions()}>{([value, label]) => (
                  <option value={value} selected={value === selectedEngine()}>{label}</option>
                )}</For>
              </select>
            </Show>
          </Row>

          {/* 3. 使用モデル（選んだ方式にモデルがある時のみ） */}
          <Show when={voiceRow() && modelOptions().length > 0}>
            <Row
              label="使用モデル"
              save={editedField() === 'model' ? voiceSave : undefined}
              onReload={() => setVoiceRevision(n => n + 1)}
              setting="使用モデル"
            >
              <select
                aria-label="使用モデル"
                aria-describedby={readonlyReason() ? READONLY_REASON_ID : undefined}
                disabled={!canEditVoice()}
                value={selectedModel()}
                onChange={e => handleModelChange(e.currentTarget.value)}
              >
                <For each={modelOptions()}>{([value, label]) => (
                  <option value={value} selected={value === selectedModel()}>{label}</option>
                )}</For>
              </select>
            </Row>
          </Show>

          {/* 4. 選んだ方式の状態 */}
          <Show when={voiceRow() || health().state !== 'checking'}>
            {renderServiceState()}
          </Show>

          {/* 5. チャットの返事を自動で読む */}
          <Row
            label="チャットの返事を自動で読む"
            setting="チャットの返事を自動で読む"
          >
            <Switch
              label="チャットの返事を自動で読む"
              checked={localTtsStore.settings().autoRead}
              onChange={checked => update('autoRead', checked, 'チャットの自動読み上げ', checked ? 'オン' : 'オフ')}
            />
          </Row>
        </Show>

        {/* 6. 音声入力の選択 */}
        {/* edition:personal begin voice */}
        <Show when={import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' &&
          props.screen.capabilities?.profile === 'personal' && props.screen.capabilities.features.voice_input === true}>
          <VoiceInput />
        </Show>
        {/* edition:personal end voice */}
      </div>

      {/* edition:personal begin voice */}
      <Show when={ttsEnabled()}>
        <For each={orderedPanels()}>{panel => renderPanel(panel)}</For>
      </Show>
      {/* edition:personal end voice */}
    </div>
  );
}
