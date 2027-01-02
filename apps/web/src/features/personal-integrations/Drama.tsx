import { createDragReorder } from '../operations/DragReorder';
import { useSources } from '../settings/source';
import { createAutosave, readBeforeWrite } from '../settings/autosave';
import { Empty, Row, StatusBadge } from '../settings/Section';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { ComboBox } from '../../shell/ComboBox';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { manage, part } from '../characters/api';
import { stableId } from '../chat/conversation';
import { DramaService } from './DramaService';
import {
  assetPath, engine, errorFor, isServerUnreachable, modelLabelForEngine, models, numeric, previewBody, readDraft,
  readVoice, referenceForm, sample, unavailable, validateList, verifyCharacter, verifyPersonal, voiceBody,
  voiceEngineLabel, voicePath,
  type Draft, type Reference, type References, type VoiceCharacter,
} from './DramaVoice';
import pageCss from '../settings/page.module.css';
import css from './Drama.module.css';

type Option = { id: string; name: string; slug: string };
export type DramaEmbeddedProps = {
  character: VoiceCharacter;
  editable: boolean;
  readonlyReason?: string | undefined;
  readonlyReasonId?: string | undefined;
  onUpdated: (next: VoiceCharacter) => void;
  onReload: () => void;
};
type Props = {
  screen: ScreenProps;
  embedded?: DramaEmbeddedProps | undefined;
};

function fileBasename(path: string): string {
  const trimmed = path.trim();
  if (!trimmed) return '';
  return trimmed.split(/[\\/]/u).at(-1) ?? trimmed;
}

export default function Drama(props: Props) {
  const owner = createMemo(() => import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' &&
    props.screen.capabilities?.profile === 'personal' && props.screen.capabilities.features.tts_output === true &&
    props.screen.user?.id);
  return (
    <Show keyed when={owner()} fallback={<p role="alert">このアカウントでは音声設定を利用できません。</p>}>
      {user => (
        <Show when={props.embedded} fallback={
          <Show when={props.screen.online} fallback={<p role="status">オフラインです。</p>}>
            <Selection screen={props.screen} user={user} />
          </Show>
        }>
          {emb => (
            <Show keyed when={emb().character.id}>
              {id => (
                <Editor
                  screen={props.screen}
                  user={user}
                  id={id}
                  name={emb().character.name}
                  initial={emb().character}
                  reload={emb().onReload}
                  embedded={emb()}
                />
              )}
            </Show>
          )}
        </Show>
      )}
    </Show>
  );
}

function Selection(props: { screen: ScreenProps; user: string }) {
  const [options, setOptions] = createSignal<Option[]>();
  const [error, setError] = createSignal('');
  const [revision, refresh] = createSignal(0);
  const [chosen, setChosen] = createSignal(() => props.screen.route.sub);
  createEffect(() => props.screen.route.sub, id => { if (id) setChosen(id); });
  const selection = createMemo(() => chosen() ? options()?.find(row => row.id === chosen()) : options()?.[0]);
  const queue = useSources();
  createEffect(revision, () => {
    const controller = new AbortController();
    const signal = controller.signal;
    setError('');
    void (async () => {
      const user = props.user;
      await queue.schedule(() => verifyPersonal(user, signal));
      const catalog = queue.get<{ success: boolean; characters: Option[] }>(manage);
      if (catalog.error()) catalog.refresh();
      const data = await catalog.read();
      if (!data?.success || !Array.isArray(data.characters)) throw unavailable();
      const seen = new Set<string>();
      const rows = data.characters.map(item => {
        if (!item?.id || !item.name || !item.slug || seen.has(item.id)) throw unavailable();
        part(item.id);
        seen.add(item.id);
        return { id: item.id, name: item.name, slug: item.slug };
      });
      if (!signal.aborted) setOptions(rows);
    })().catch(reason => {
      if (!signal.aborted) {
        setError(
          isServerUnreachable(reason)
            ? 'AoiTalk サーバーに接続できません。'
            : message(reason),
        );
      }
    });
    return () => controller.abort();
  });

  return (
    <div class={css.layout}>
      <DramaService screen={props.screen} user={props.user} />
      <Show when={error()}>
        <div class={css.actions}>
          <StatusBadge tone="error">AoiTalk サーバー通信エラー</StatusBadge>
          <span role="alert">{error()}</span>
          <button type="button" class="outline" onClick={() => refresh(n => n + 1)}>
            AoiTalk サーバーからキャラクターを再取得
          </button>
        </div>
      </Show>
      <Show when={options()} fallback={<Show when={!error()}><p role="status">キャラクターを確認中…</p></Show>}>
        <div class={pageCss.rows}>
          <Row label="会話キャラクター">
            <ComboBox
              label="会話キャラクター"
              value={selection()?.id ?? ''}
              options={(options() ?? []).map(item => ({ value: item.id, label: item.name }))}
              change={next => {
                setChosen(next);
                if (next !== selection()?.id) props.screen.navigate('settings', 'drama', next);
              }}
            />
            <button type="button" class="outline" onClick={() => props.screen.navigate('characters', selection()?.id)}>
              キャラクター管理
            </button>
          </Row>
        </div>
        <Show
          keyed
          when={selection()}
          fallback={
            <Empty
              title={
                props.screen.route.sub
                  ? '指定されたキャラクターは利用できません。'
                  : options()?.length
                    ? 'キャラクター未選択'
                    : '会話キャラクターなし'
              }
            />
          }
        >
          {item => <VoiceLoader screen={props.screen} user={props.user} id={item.id} name={item.name} />}
        </Show>
      </Show>
    </div>
  );
}

type Target = {
  screen: ScreenProps;
  user: string;
  id: string;
  name?: string;
  embedded?: DramaEmbeddedProps | undefined;
};

function VoiceLoader(props: Target) {
  const [revision, refresh] = createSignal(0);
  const [row, setRow] = createSignal<VoiceCharacter>();
  const [error, setError] = createSignal('');
  const queue = useSources();
  createEffect(revision, () => {
    const request = new AbortController();
    setError('');
    const { id, user } = props;
    void queue.schedule(() => readVoice(id, user, request.signal))
      .then(value => { if (!request.signal.aborted) setRow(value); })
      .catch(reason => {
        if (!request.signal.aborted) {
          setError(
            isServerUnreachable(reason)
              ? 'AoiTalk サーバーに接続できません。'
              : message(reason),
          );
        }
      });
    return () => request.abort();
  });
  return (
    <>
      <Show when={error() && row()}>
        <div class={css.actions}>
          <StatusBadge tone="error">音声設定の再取得失敗</StatusBadge>
          <span role="alert">{error()}</span>
          <button type="button" class="outline" onClick={() => refresh(n => n + 1)}>
            音声設定を再取得
          </button>
        </div>
      </Show>
      <Show
        keyed
        when={row()}
        fallback={
          <Show when={error()} fallback={<p role="status">音声設定を取得中…</p>}>
            <div class={css.actions}>
              <StatusBadge tone="error">音声設定の取得失敗</StatusBadge>
              <span role="alert">
                {props.name ? `「${props.name}」の` : ''}保存済み音声設定を AoiTalk サーバーから取得できませんでした（{error()}）。
              </span>
              <button type="button" class="outline" onClick={() => refresh(n => n + 1)}>
                音声設定を再取得
              </button>
            </div>
          </Show>
        }
      >
        {loaded => <Editor {...props} initial={loaded} reload={() => refresh(n => n + 1)} />}
      </Show>
    </>
  );
}

function Editor(props: Target & { initial: VoiceCharacter; reload: () => void }) {
  const [saved, setSaved] = createSignal(() => props.initial);
  const [entry, setEntry] = createSignal(() => readDraft(props.initial));
  const [list, setList] = createSignal<References>();
  const [listingError, setListingError] = createSignal('');
  const [version, reload] = createSignal(0);
  const initialPrompt = 'こんにちは。今日はどんな一日でしたか？';
  const [prompt, setPrompt] = createSignal(initialPrompt);
  const [consent, setConsent] = createSignal(false);
  const [transcript, setTranscript] = createSignal('');
  const [file, choose] = createSignal<File>();
  const [notice, setNotice] = createSignal('');
  const [error, setError] = createSignal('');
  const [pending, setPending] = createSignal('');
  const [playing, setPlaying] = createSignal('');
  const [url, setUrl] = createSignal('');
  const editable = () => props.embedded ? props.embedded.editable : true;
  const readonlyReason = () => props.embedded?.readonlyReason ?? '';
  const issue = createMemo(() => errorFor(entry()));
  const working = createMemo(() => !!pending() || !!playing());
  const locked = createMemo(() => working() || !editable() || !props.screen.online);
  const dirty = createMemo(() => JSON.stringify(readDraft(saved())) !== JSON.stringify(entry()));
  const canAdd = createMemo(() => {
    const refs = list();
    return !!refs && refs.assets.length < 32 && refs.total_duration_seconds < refs.max_duration_seconds;
  });
  const lifetime = new AbortController();
  const signal = lifetime.signal;
  const base = () => assetPath(props.id);
  let picker: HTMLInputElement | undefined;
  let player: HTMLAudioElement | undefined;
  type Playback = { control: AbortController; cancelPath?: string };
  let inFlight: Playback | undefined;
  let writing = false;
  let audioURL = '';

  // Sync external updates from VoiceSettings (e.g., engine or model change).
  createEffect(() => props.embedded?.character, next => {
    if (!next || next.id !== props.id) return;
    const prevSaved = untrack(saved);
    if (JSON.stringify(next) === JSON.stringify(prevSaved)) return;
    const prevDraft = readDraft(prevSaved);
    const currentDraft = untrack(entry);
    const hadLocalEdit = JSON.stringify(prevDraft) !== JSON.stringify(currentDraft);
    setSaved(next);
    if (!hadLocalEdit) {
      setEntry(readDraft(next));
    } else {
      setEntry(cur => ({ ...cur, model: readDraft(next).model }));
    }
  });

  function stop() {
    const previous = inFlight;
    inFlight = undefined;
    previous?.control.abort();
    if (previous?.cancelPath) {
      void api(previous.cancelPath, { method: 'POST', timeoutMs: 5000 }).catch(() => undefined);
    }
    if (player) {
      player.pause();
      player.removeAttribute('src');
      player = undefined;
    }
    if (audioURL) URL.revokeObjectURL(audioURL);
    audioURL = '';
    setUrl('');
    setPlaying('');
  }
  onSettled(() => {
    const hidden = () => { if (document.hidden) stop(); };
    window.addEventListener('pagehide', stop);
    document.addEventListener('visibilitychange', hidden);
    return () => {
      lifetime.abort();
      stop();
      window.removeEventListener('pagehide', stop);
      document.removeEventListener('visibilitychange', hidden);
    };
  });
  const queue = useSources();
  createEffect(() => [version(), editable(), props.screen.online] as const, ([, canEdit, online]) => {
    if (!canEdit || !online) return;
    const control = new AbortController();
    setListingError('');
    const endpoint = base();
    void queue.schedule(() => api<References & { success: boolean }>(endpoint, { signal: control.signal }))
      .then(data => { if (!control.signal.aborted) setList(validateList(data)); })
      .catch(reason => {
        if (!control.signal.aborted) {
          setListingError(
            isServerUnreachable(reason)
              ? 'AoiTalk サーバーに接続できないため参照音声を取得できませんでした。'
              : message(reason),
          );
        }
      });
    return () => control.abort();
  });

  const auto = createAutosave(async () => {
    if (!editable() || saved().voice_engine !== engine || (!dirty() && !sending)) return;
    if (issue()) throw new ApiError(422, issue()!);
    await save();
  }, undefined, () => {
    const initialDraft = readDraft(saved());
    const value = entry();
    const field = numeric.find(([key]) => initialDraft[key] !== value[key]);
    const [label, display] = field ? [field[1], value[field[0]] || '既定値'] as const
      : initialDraft.model !== value.model ? ['音声モデル', value.model] as const
      : initialDraft.emotion !== value.emotion ? ['感情タグ', value.emotion || 'なし'] as const
      : ['声の指定', value.fixed ? fileBasename(value.file) : '参照音声'] as const;
    const snapshot = (draft: Draft) => ({
      label, display, scope: props.id, value: draft,
      restore(): false | void {
        if (locked() || saved().voice_engine !== engine) return false;
        setEntry(draft);
        setNotice('');
      },
    });
    return { ...snapshot(value), before: () => snapshot(initialDraft) };
  });

  function patch(values: Partial<Draft>, immediate = false) {
    if (!editable()) return;
    setEntry(prev => ({ ...prev, ...values }));
    setNotice('');
    if (saved().voice_engine === engine) auto.change(immediate);
  }
  function clearFile(next?: File) {
    choose(next);
    setConsent(false);
    setTranscript('');
    if (!next && picker) picker.value = '';
  }
  function reset() {
    setEntry(readDraft(saved()));
    setNotice('');
    setError('');
  }
  function changed() {
    return new ApiError(409, 'ほかの画面で音声設定が更新されました。再取得してから変更してください。');
  }
  async function write(label: string, action: (current: VoiceCharacter) => Promise<string>, refreshAssets = false) {
    if (writing || inFlight || signal.aborted || !editable()) return;
    writing = true;
    setPending(label);
    setError('');
    setNotice('');
    try {
      const current = await readVoice(props.id, props.user, signal);
      signal.throwIfAborted();
      const result = await action(current);
      if (!signal.aborted) setNotice(result);
    } catch (reason) {
      if (!signal.aborted) setError(message(reason));
    } finally {
      writing = false;
      if (!signal.aborted) {
        if (refreshAssets) reload(n => n + 1);
        setPending('');
      }
    }
  }
  // 画面を離れても送信を続けるため、この画面の signal には結び付けない。
  let sending = 0;
  async function save() {
    const previous = saved();
    const { id, user } = props;
    const onUpdated = props.embedded?.onUpdated;
    const started = entry();
    setError('');
    sending += 1;
    try {
      const current = await readBeforeWrite(control => readVoice(id, user, control), previous);
      if (current.voice_engine !== previous.voice_engine ||
        JSON.stringify(readDraft(current)) !== JSON.stringify(readDraft(previous))) throw changed();
      // 読み直しの間に入力が続いていれば、最後の値を送る。
      const latest = entry();
      const draft = errorFor(latest) ? started : latest;
      const body = voiceBody(current, draft);
      const reply = await api<{ success: boolean; character: VoiceCharacter }>(voicePath(id),
        { ...json('PUT', body), keepalive: true });
      const persisted = verifyCharacter(reply, id, user);
      const expected = readDraft({ ...current, ...body });
      if (persisted.voice_engine !== engine || JSON.stringify(readDraft(persisted)) !== JSON.stringify(expected)) throw unavailable();
      setSaved(persisted);
      if (entry() === draft) setEntry(readDraft(persisted));
      onUpdated?.(persisted);
      if (!signal.aborted) setNotice('音声設定を保存しました。');
    } catch (reason) {
      if (!signal.aborted) setError(message(reason));
      throw reason;
    } finally {
      sending -= 1;
    }
  }
  function upload() {
    const picked = file();
    const original = transcript();
    const accepted = consent();
    const endpoint = base();
    if (!editable() || !canAdd() || !picked || !accepted || !original.trim()) return;
    void write('参照音声を送信中…', async () => {
      const form = await referenceForm(picked, original, accepted);
      signal.throwIfAborted();
      const reply = await api<{ success: boolean; asset: Reference }>(endpoint,
        { method: 'POST', body: form, signal, timeoutMs: 125000 });
      if (reply?.success !== true || !reply.asset?.id || reply.asset.transcript !== original) throw unavailable();
      clearFile();
      return '参照音声を追加しました。';
    }, true);
  }
  function remove(item: Reference) {
    if (!editable()) return;
    if (!window.confirm('「' + saved().name + '」から「' + item.display_name + '」を削除しますか？')) return;
    const endpoint = base() + '/' + part(item.id);
    void write('削除中…', async () => {
      const reply = await api<{ success: boolean; asset: Reference }>(endpoint, { method: 'DELETE', signal });
      if (reply?.success !== true || reply.asset?.id !== item.id) throw unavailable();
      return '参照音声を削除しました。';
    }, true);
  }
  const reorder = createDragReorder({ count: () => list()?.assets.length ?? 0, disabled: () => !editable() || working(), move: (from,to) => move(from,to-from) });
  function move(index: number, by: number) {
    if (!editable()) return;
    const ids = list()?.assets.map(item => item.id) ?? [];
    if (!ids[index] || !ids[index + by]) return;
    ids.splice(index + by, 0, ...ids.splice(index, 1));
    const endpoint = base() + '/order';
    void write('順序を変更中…', async () => {
      const reply = await api<{ success: boolean; assets: Reference[] }>(endpoint,
        { ...json('PATCH', { asset_ids: ids }), signal });
      if (reply?.success !== true || JSON.stringify(reply.assets?.map(item => item.id)) !== JSON.stringify(ids))
        throw unavailable();
      return '参照音声の順序を変更しました。';
    }, true);
  }
  async function listen(asset?: Reference) {
    const refs = list();
    if (!editable() || !refs || writing || inFlight || (!asset && (issue() || !prompt().trim()))) return;
    const operation: Playback = { control: new AbortController() };
    inFlight = operation;
    setPlaying(asset?.display_name ?? '試聴を生成中…');
    setError('');
    setNotice('');
    try {
      const local = operation.control.signal;
      await readVoice(props.id, props.user, local);
      local.throwIfAborted();
      let audio: Blob;
      if (asset) {
        audio = await sample(base() + '/' + part(asset.id) + '/content', {}, local);
      } else {
        const id = stableId();
        const body = previewBody(entry(), prompt(), id, refs.assets);
        operation.cancelPath = base() + '/cancel/' + part(id);
        audio = await sample(base() + '/preview', json('POST', body), local);
        delete operation.cancelPath;
      }
      local.throwIfAborted();
      if (inFlight !== operation || signal.aborted) return;
      audioURL = URL.createObjectURL(audio);
      setUrl(audioURL);
      setPlaying(asset?.display_name ?? '試聴音声');
    } catch (reason) {
      if (inFlight === operation) {
        stop();
        if (!signal.aborted) setError(message(reason));
      }
    }
  }

  return (
    <div class={css.editor}>
      <Show when={!props.embedded}>
        <div class={css.heading}>
          <div class={css.actions}>
            <strong>{saved().name}</strong>
            <StatusBadge tone={saved().voice_engine === engine ? 'ok' : 'neutral'}>
              {saved().voice_engine === engine ? 'Drama3 使用中' : `現在: ${voiceEngineLabel(saved().voice_engine)}`}
            </StatusBadge>
            <span class={pageCss.tag}>モデル: {modelLabelForEngine(engine, entry().model)}</span>
          </div>
          <RefreshOnReturn blocked={locked() || dirty() || !!file() || !!transcript() || consent() ||
            prompt() !== initialPrompt || !!error()} run={props.reload}/>
        </div>
      </Show>

      <Show when={!editable() && readonlyReason() && !props.embedded?.readonlyReasonId}>
        <p role="status" class="muted">{readonlyReason()}</p>
      </Show>
      <Show when={pending() || notice()}><p role="status">{pending() || notice()}</p></Show>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <Show when={playing()}>
        <div class={css.playback}>
          <span role="status">{playing()}</span>
          <Show keyed when={url()}>{src => (
            <audio
              ref={player}
              src={src}
              controls
              preload="metadata"
              aria-label="試聴プレーヤー"
              onError={() => { stop(); setError('音声を再生できませんでした。'); }}
            />
          )}</Show>
          <button type="button" class="outline" onClick={stop}>{url() ? '停止して閉じる' : '中止'}</button>
        </div>
      </Show>

      <fieldset
        class={css.fields}
        disabled={locked()}
        aria-describedby={!editable() ? props.embedded?.readonlyReasonId : undefined}
        onCompositionStart={auto.onCompositionStart}
        onCompositionEnd={auto.onCompositionEnd}
        onFocusOut={auto.onBlur}
      >
        <h4>声と感情</h4>
        <div class={pageCss.rows}>
          <Show when={!props.embedded}>
            <Row label="使用モデル" save={auto} onReload={props.reload}>
              <select aria-label="モデル" value={entry().model} onChange={e => patch({ model: e.currentTarget.value }, true)}>
                <For each={models}>{([value, label]) => <option value={value}>{label}</option>}</For>
              </select>
            </Row>
          </Show>
          <Row label="声の指定" save={auto} onReload={props.reload} setting="声の指定 固定音声 参照音声">
            <select aria-label="声の指定" value={entry().fixed ? 'fixed' : 'reference'} onChange={e => patch({ fixed: e.currentTarget.value === 'fixed' }, true)}>
              <option value="reference">参照音声を使用</option>
              <option value="fixed">サーバーの固定音声</option>
            </select>
          </Row>
          <Show when={entry().fixed}>
            <Row
              label="固定音声の絶対パス（.voice.gguf）"
              save={auto}
              onReload={props.reload}
              setting="固定音声"
            >
              <input
                aria-label="サーバーの絶対パス（.voice.gguf）"
                autocomplete="off"
                value={entry().file}
                onInput={e => patch({ file: e.currentTarget.value })}
              />
            </Row>
          </Show>
          <Row label="感情タグ（任意）" save={auto} onReload={props.reload} setting="感情タグ">
            <input
              aria-label="感情タグ（任意）"
              maxlength={1000}
              value={entry().emotion}
              onInput={e => patch({ emotion: e.currentTarget.value })}
            />
          </Row>
        </div>

        <h4 data-setting="シード Temperature Top K Top P">生成条件</h4>
        <div class={pageCss.rows}>
          <For each={numeric}>{([key, label]) => (
            <Row label={label} save={auto} onReload={props.reload} setting={label}>
              <input
                aria-label={label}
                class={pageCss.num}
                autocomplete="off"
                inputmode={key === 'seed' || key === 'top_k' ? 'numeric' : 'decimal'}
                placeholder="既定値"
                value={entry()[key]}
                onInput={e => patch({ [key]: e.currentTarget.value })}
              />
            </Row>
          )}</For>
        </div>

        <Show when={issue()}><p role="alert">{issue()}</p></Show>

        <Show when={saved().voice_engine !== engine || (dirty() && (!!issue() || !!error()))}>
          <div class={css.actions}>
            <Show when={saved().voice_engine !== engine && editable()}>
              <button type="button" class="primary" disabled={!!issue()} onClick={() => void save().catch(() => {})}>
                Drama3 に切り替えて保存
              </button>
            </Show>
            <Show when={dirty()}>
              <button type="button" class="outline" onClick={reset}>変更を取り消す</button>
            </Show>
          </div>
        </Show>
      </fieldset>

      <h4 data-setting="試聴 読み上げる文章">試聴</h4>
      <fieldset
        class={css.fields}
        disabled={locked()}
        aria-describedby={!editable() ? props.embedded?.readonlyReasonId : undefined}
      >
        <div class={pageCss.rows}>
          <Row
            label="読み上げる文章"
            top
          >
            <textarea
              aria-label="読み上げる文章"
              rows={3}
              maxlength={20000}
              value={prompt()}
              onInput={e => setPrompt(e.currentTarget.value)}
            />
          </Row>
          <Row label="試聴再生">
            <button
              type="button"
              class="outline"
              disabled={!list() || !!issue() || !prompt().trim() || prompt().length > 20000}
              onClick={() => void listen()}
            >
              {saved().voice_engine === engine ? '今の設定で試聴' : '保存せずに試聴'}
            </button>
          </Row>
        </div>
      </fieldset>

      <h4 data-setting="参照音声 録音 WAV 文字起こし">参照音声の管理</h4>
      <Show when={editable()} fallback={<p class="muted">共有プロフィールのため、参照音声の一覧と登録は利用できません。</p>}>
        <Show when={listingError()}>
          <div class={css.actions}>
            <p role="alert">{listingError()}</p>
            <button type="button" class="outline" onClick={() => reload(n => n + 1)}>参照音声一覧を再取得</button>
          </div>
        </Show>
        <Show keyed when={list()} fallback={<Show when={!listingError()}><p role="status">参照音声を取得中…</p></Show>}>
          {refs => (
            <>
              <div>
                <div class={css.heading}>
                  <span>{refs.assets.length} / 32 件</span>
                  <span>{refs.total_duration_seconds.toFixed(1)} / {refs.max_duration_seconds} 秒</span>
                </div>
                <progress aria-label="参照音声の合計時間" max={refs.max_duration_seconds} value={refs.total_duration_seconds} />
              </div>
              <Show
                when={refs.assets.length > 0}
                fallback={
                  <Empty
                    title="参照音声はまだ登録されていません"
                  />
                }
              >
                <ol class={css.assets}>
                  <For each={refs.assets}>{(item, index) => (
                    <li {...reorder.row(index)}>
                      <strong>{index() + 1}. {item.display_name}</strong>{' '}
                      <span class="muted">{item.duration_seconds.toFixed(1)} 秒</span>
                      <p>{item.transcript}</p>
                      <div class={css.actions}>
                        <button type="button" class="outline" disabled={working()} aria-label={item.display_name + ' を再生'} onClick={() => void listen(item)}>再生</button>
                        <button type="button" disabled={working()} aria-label={item.display_name + ' を削除'} onClick={() => remove(item)}>削除</button>
                      </div>
                    </li>
                  )}</For>
                </ol>
              </Show>
              <Show when={canAdd()} fallback={<p>登録上限に達しました。</p>}>
                <fieldset
                  class={css.fields}
                  disabled={locked()}
                  aria-describedby={!editable() ? props.embedded?.readonlyReasonId : undefined}
                >
                  <legend>録音を追加</legend>
                  <div class={pageCss.rows}>
                    <Row label="WAV ファイル">
                      <input
                        ref={picker}
                        aria-label="WAV ファイル（100 MB 以内）"
                        type="file"
                        accept=".wav,audio/wav,audio/x-wav,audio/wave"
                        onChange={e => clearFile(e.currentTarget.files?.[0])}
                      />
                    </Row>
                    <Show when={file()}>
                      <Row label="正確な文字起こし" top>
                        <textarea
                          aria-label="正確な文字起こし"
                          rows={3}
                          autocomplete="off"
                          value={transcript()}
                          onInput={e => setTranscript(e.currentTarget.value)}
                        />
                      </Row>
                      <Row label="利用同意">
                        <label class={css.consent}>
                          <input type="checkbox" checked={consent()} onChange={e => setConsent(e.currentTarget.checked)} />
                          <span>自分の声、または話者本人の事前同意を得た録音です</span>
                        </label>
                      </Row>
                      <Row label="参照音声を登録">
                        <button type="button" class="primary" disabled={!consent() || !transcript().trim()} onClick={upload}>
                          {saved().name} に登録
                        </button>
                        <button type="button" class="outline" onClick={() => clearFile()}>選択解除</button>
                      </Row>
                    </Show>
                  </div>
                </fieldset>
              </Show>
            </>
          )}
        </Show>
      </Show>

      <small class="muted">
        Built with Fish Audio（内部モデルID: {entry().model}）
      </small>
    </div>
  );
}
