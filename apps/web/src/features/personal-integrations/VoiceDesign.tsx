import { createLeaveNotice, readBeforeWrite } from '../settings/autosave';
import { useSources } from '../settings/source';
import { createEffect, createSignal, For, Show, onCleanup, onSettled, untrack } from 'solid-js';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { manage, part } from '../characters/api';
import { Empty, Row } from '../settings/Section';
import pageCss from '../settings/page.module.css';
import { readVoice, sample, verifyCharacter, verifyPersonal, voicePath, type VoiceCharacter } from './DramaVoice';
import styles from './VoiceDesign.module.css';

const presets = [
  ['明るい少女', '高めで澄んだ、明るく弾むアニメ声。', '軽快に、元気よく話す。'],
  ['小動物風', '高く丸い声。鼻に少し響く、柔らかい声質。', '語尾を柔らかく伸ばす。'],
  ['クール', '低めで透明感のある、落ち着いた声。', '淡々と話す。'],
  ['お姉さん', '温かみのある大人の女性の声。', '穏やかに、優しく話す。'],
  ['少年', '少しハスキーで弾む少年のアニメ声。', 'はきはきと話す。'],
  ['青年', '明瞭で爽やかな青年の声。', '朗らかに、自然なテンポで話す。'],
] as const;
const model = 'v5-small';
const engine = 'irodori_tts';
type Draft = { voice_caption: string; style_caption: string; seed: number };
type Candidate = Draft & { url: string; text: string };
type Option = { id: string; name: string };

export type VoiceDesignEmbeddedProps = {
  character: VoiceCharacter;
  editable: boolean;
  readonlyReason?: string | undefined;
  readonlyReasonId?: string | undefined;
  onUpdated: (next: VoiceCharacter) => void;
};

export function designBody(character: VoiceCharacter, draft: Draft) {
  return {
    voice_engine: engine,
    voice_parameters: {
      ...character.voice_parameters,
      irodori_model: model,
      voice_caption: draft.voice_caption,
      style_caption: draft.style_caption,
      seed: draft.seed,
      no_ref: true,
    },
  };
}

export function validDesign(voice: string, text: string, style: string, seed: number, count: number) {
  return Boolean(
    voice.trim() && text.trim() && voice.length <= 1000 && style.length <= 1000 &&
    text.length <= 1000 && Number.isInteger(seed) && seed >= 0 &&
    Number.isInteger(count) && count >= 1 && count <= 8 && seed + count - 1 <= 2147483647,
  );
}

export default function VoiceDesign(props: { screen: ScreenProps; embedded?: VoiceDesignEmbeddedProps | undefined }) {
  const user = () => props.screen.capabilities?.profile === 'personal' &&
    props.screen.capabilities.features.tts_output === true ? props.screen.user?.id : undefined;
  return (
    <Show keyed when={user()} fallback={<p role="alert">このアカウントでは声デザインを利用できません。</p>}>
      {actor => (
        <Show when={props.screen.online || props.embedded} fallback={<p role="status">サーバー未接続</p>}>
          <Editor screen={props.screen} user={actor} embedded={props.embedded} />
        </Show>
      )}
    </Show>
  );
}

function Editor(props: { user: string; screen: ScreenProps; embedded?: VoiceDesignEmbeddedProps | undefined }) {
  const [options, setOptions] = createSignal<Option[]>([]);
  const [id, setId] = createSignal('');
  const [row, setRow] = createSignal<VoiceCharacter>();
  const [voice, setVoice] = createSignal<string>(presets[0][1]);
  const [style, setStyle] = createSignal<string>(presets[0][2]);
  const [text, setText] = createSignal('こんにちは。今日はどんな一日だった？ また一緒にお話ししようね。');
  const [seed, setSeed] = createSignal(101);
  const [count, setCount] = createSignal(4);
  const [takes, setTakes] = createSignal<Candidate[]>([]);
  const [selected, setSelected] = createSignal<Candidate>();
  const [operation, setOperation] = createSignal<'generate' | 'save'>();
  const busy = () => !!operation();
  const editable = () => props.embedded ? props.embedded.editable : true;
  const locked = () => busy() || !editable() || !props.screen.online;
  const [status, setStatus] = createSignal('');
  const [error, setError] = createSignal('');
  const lifetime = new AbortController();
  let task: AbortController | undefined;
  const leftWith = createLeaveNotice();
  const urls = new Set<string>();
  const clear = () => {
    for (const url of urls) URL.revokeObjectURL(url);
    urls.clear();
    setTakes([]);
    setSelected(undefined);
  };
  onCleanup(() => {
    lifetime.abort();
    task?.abort();
    for (const url of urls) URL.revokeObjectURL(url);
  });
  const queue = useSources();

  function applyCharacter(character: VoiceCharacter) {
    setRow(character);
    const config = character.voice_parameters ?? {};
    setVoice(typeof config.voice_caption === 'string' && config.voice_caption.trim() ? config.voice_caption : presets[0][1]);
    setStyle(typeof config.style_caption === 'string' ? config.style_caption : presets[0][2]);
    setSeed(typeof config.seed === 'number' && Number.isInteger(config.seed) && config.seed >= 0 && config.seed <= 2147483647 ? config.seed : 101);
  }

  async function loadCharacters() {
    const user = props.user;
    await queue.schedule(() => verifyPersonal(user, lifetime.signal));
    const reply = await queue.get<{ success: boolean; characters: Option[] }>(manage).read();
    if (!reply.success || !Array.isArray(reply.characters)) throw new Error('キャラクターを取得できません');
    const seen = new Set<string>();
    for (const item of reply.characters) {
      part(item.id);
      if (!item.name || seen.has(item.id)) throw new Error('キャラクター一覧の応答が不正です');
      seen.add(item.id);
    }
    lifetime.signal.throwIfAborted();
    setOptions(reply.characters);
    const key = props.screen.route.sub;
    setId((key ? reply.characters.find(item => item.id === key) : reply.characters[0])?.id ?? '');
  }

  onSettled(() => {
    if (!props.embedded) {
      void loadCharacters().catch(e => { if (!lifetime.signal.aborted) setError(message(e)); });
    }
  });

  // Embedded mode: follow the character selected in VoiceSettings.
  createEffect(() => props.embedded?.character, next => {
    if (!next) return;
    if (next.id !== untrack(row)?.id) {
      task?.abort();
      clear();
      setStatus('');
      setError('');
      applyCharacter(next);
    } else {
      setRow(next);
    }
  });

  createEffect(() => props.screen.route.sub, next => {
    if (!props.embedded && next && options().some(item => item.id === next)) setId(next);
  });

  createEffect(id, characterId => {
    if (props.embedded) return;
    task?.abort();
    clear();
    setRow(undefined);
    setStatus('');
    if (!characterId) return;
    setError('');
    const controller = new AbortController();
    const user = props.user;
    void queue.schedule(() => readVoice(characterId, user, controller.signal)).then(character => {
      if (controller.signal.aborted) return;
      applyCharacter(character);
    }).catch(e => { if (!controller.signal.aborted) handleFailure(e); });
    return () => controller.abort();
  });

  const valid = () => !!row() && validDesign(voice(), text(), style(), seed(), count());
  const matches = (take: Candidate) => valid() &&
    voice() === take.voice_caption && style() === take.style_caption && text() === take.text &&
    seed() <= take.seed && take.seed < seed() + count();
  const canSave = () => {
    const current = selected();
    return !locked() && !!current && matches(current);
  };

  function handleFailure(reason: unknown) {
    if (!props.embedded && reason instanceof ApiError && [401, 403, 404].includes(reason.status)) {
      clear();
      setRow(undefined);
      setId('');
      setOptions([]);
    }
    setError(message(reason));
  }

  async function generate() {
    if (locked() || !valid()) return;
    const character = row()!;
    const controller = new AbortController();
    task = controller;
    const signal = controller.signal;
    const draft = { voice_caption: voice(), style_caption: style(), seed: seed() };
    const prompt = text();
    const total = count();
    clear();
    setOperation('generate');
    setError('');
    setStatus('');
    try {
      await readVoice(character.id, props.user, signal);
      for (let i = 0; i < total; i++) {
        signal.throwIfAborted();
        const take = { ...draft, seed: draft.seed + i, text: prompt };
        setStatus('生成中 ' + (i + 1) + '/' + total + ' · Seed ' + take.seed);
        const wav = await sample(voicePath(character.id) + '/voice-assets/preview', json('POST', {
          ...take, irodori_model: model, reference_asset_ids: [],
        }), signal);
        // A long preview can finish after a user's permissions have changed.
        await readVoice(character.id, props.user, signal);
        signal.throwIfAborted();
        const url = URL.createObjectURL(wav);
        urls.add(url);
        const result = { ...take, url };
        setTakes(old => [result, ...old]);
        setSelected(result);
      }
      setStatus('生成完了');
    } catch (e) {
      if (!signal.aborted) {
        setStatus('');
        handleFailure(e);
      } else {
        setStatus('試聴の受信を停止しました。');
      }
    } finally {
      if (!lifetime.signal.aborted) setOperation(undefined);
    }
  }

  async function save() {
    const candidate = selected();
    const before = row();
    if (!canSave() || !candidate || !before) return;
    // 保存は画面を離れても続ける。試聴の停止（task）とは結び付けない。
    setOperation('save');
    setError('');
    setStatus('');
    try {
      const user = props.user;
      const onUpdated = props.embedded?.onUpdated;
      const current = await readBeforeWrite(control => readVoice(before.id, user, control), before);
      if (current.voice_engine !== before.voice_engine || JSON.stringify(current.voice_parameters) !== JSON.stringify(before.voice_parameters))
        throw new Error('音声設定が別の画面で変更されました。キャラクターを選び直してください。');
      const body = designBody(current, candidate);
      const saved = verifyCharacter(await api<{ success: boolean; character: VoiceCharacter }>(voicePath(current.id), {
        ...json('PUT', body), keepalive: true,
      }), current.id, user);
      const params = saved.voice_parameters ?? {};
      if (saved.voice_engine !== engine || params.irodori_model !== model || params.no_ref !== true ||
        params.voice_caption !== candidate.voice_caption || params.style_caption !== candidate.style_caption || params.seed !== candidate.seed)
        throw new Error('保存結果を確認できません。設定を再取得してください。');
      onUpdated?.(saved);
      if (untrack(row)?.id !== saved.id) return;
      setRow(saved);
      setStatus('声質、演技、Seedをキャラクターに保存しました。');
    } catch (e) {
      if (!leftWith('声デザインを保存できませんでした。' + message(e))) handleFailure(e);
    } finally {
      if (!lifetime.signal.aborted) setOperation(undefined);
    }
  }

  const append = (value: string, phrase: string) => value.includes(phrase) ? value : (value + phrase).slice(0, 1000);

  return (
    <div class={styles.layout}>
      <Show when={!editable() && props.embedded?.readonlyReason && !props.embedded?.readonlyReasonId}>
        <p role="status" class="muted">{props.embedded!.readonlyReason}</p>
      </Show>
      <Show when={!props.embedded}>
        <div class={pageCss.rows}>
          <Row label="キャラクター">
            <select aria-label="キャラクター" disabled={busy()} value={id()} onChange={e => setId(e.currentTarget.value)}>
              <option value="">選択してください</option>
              <For each={options()}>{item => <option value={item.id}>{item.name}</option>}</For>
            </select>
          </Row>
        </div>
      </Show>
      <Show when={row()}>
        <h4>声質と演技</h4>
        <fieldset
          class={styles.fieldset}
          disabled={locked()}
          aria-describedby={!editable() ? props.embedded?.readonlyReasonId : undefined}
        >
          <div class={pageCss.rows}>
            <Row label="プリセット" top>
              <div class={styles.chips}>
                <For each={presets}>{([name, v, s]) => (
                  <button type="button" class="outline" onClick={() => { setVoice(v); setStyle(s); }}>{name}</button>
                )}</For>
              </div>
            </Row>
            <Row label="声質" top>
              <div class={styles.fieldStack}>
                <textarea aria-label="声質" rows={3} maxlength={1000} value={voice()} onInput={e => setVoice(e.currentTarget.value)} />
                <div class={styles.chips}>
                  <For each={['鼻に少し響く。', '澄んだ声。', '息が混じる。', 'やや低い声。']}>{phrase => (
                    <button type="button" class="outline" onClick={() => setVoice(v => append(v, phrase))}>{phrase}</button>
                  )}</For>
                </div>
              </div>
            </Row>
            <Row label="演技・話し方" top>
              <div class={styles.fieldStack}>
                <textarea aria-label="演技・話し方" rows={3} maxlength={1000} value={style()} onInput={e => setStyle(e.currentTarget.value)} />
                <div class={styles.chips}>
                  <For each={['語尾を伸ばす。', '抑揚を強める。', 'ゆっくり話す。', '小さく笑う。']}>{phrase => (
                    <button type="button" class="outline" onClick={() => setStyle(v => append(v, phrase))}>{phrase}</button>
                  )}</For>
                </div>
              </div>
            </Row>
            <Row label="試聴台詞" top>
              <textarea aria-label="試聴台詞" rows={3} maxlength={1000} value={text()} onInput={e => setText(e.currentTarget.value)} />
            </Row>
            <Row label="開始Seed">
              <input
                aria-label="開始Seed"
                class={pageCss.num}
                type="number"
                min={0}
                max={2147483647}
                value={seed()}
                onInput={e => setSeed(e.currentTarget.valueAsNumber)}
              />
              <button type="button" class="outline" onClick={() => setSeed((crypto.getRandomValues(new Uint32Array(1))[0] ?? 0) % 2147483640)}>
                Seedをランダム化
              </button>
            </Row>
            <Row label="候補数">
              <input
                aria-label="候補数"
                class={pageCss.num}
                type="number"
                min={1}
                max={8}
                value={count()}
                onInput={e => setCount(e.currentTarget.valueAsNumber)}
              />
            </Row>
            <Row label="試聴候補の作成">
              <button type="button" class="primary" disabled={locked() || !valid()} onClick={() => void generate()}>
                候補を生成
              </button>
              <Show when={operation() === 'generate'}>
                <button type="button" class="outline" onClick={() => task?.abort()}>受信を停止</button>
              </Show>
            </Row>
          </div>
        </fieldset>

        <h4>候補の比較</h4>
        <Show
          when={takes().length > 0}
          fallback={
            <Empty
              title="候補はまだありません。"
            />
          }
        >
          <div class={styles.takes}>
            <For each={takes()}>{take => (
              <article class={styles.take} data-selected={selected() === take}>
                <label>
                  <input type="radio" name="voice-design-candidate" disabled={busy()} checked={selected() === take} onChange={() => setSelected(take)} />
                  <span>Seed {take.seed}</span>
                </label>
                <audio controls preload="none" src={take.url} />
                <div>
                  <p>{take.voice_caption}</p>
                  <p>{take.style_caption}</p>
                  <p class="muted">{take.text}</p>
                </div>
                <div class={styles.chips}>
                  <a href={take.url} download={'voice-seed-' + take.seed + '.wav'}>WAV保存</a>
                  <button
                    type="button"
                    class="outline"
                    disabled={busy()}
                    onClick={() => {
                      setVoice(take.voice_caption);
                      setStyle(take.style_caption);
                      setText(take.text);
                      setSeed(take.seed);
                      setCount(1);
                      setSelected(take);
                    }}
                  >
                    条件を再利用
                  </button>
                </div>
              </article>
            )}</For>
          </div>
        </Show>
        <Show when={selected() && !busy() && !canSave()}>
          <p class="muted">生成条件が変わりました。</p>
        </Show>
        <div class={styles.chips}>
          <button
            type="button"
            class="primary"
            disabled={!canSave()}
            aria-describedby={!editable() ? props.embedded?.readonlyReasonId : undefined}
            onClick={() => void save()}
          >
            選択した声デザインを設定
          </button>
          <button type="button" class="outline" disabled={busy() || !takes().length} onClick={clear}>
            候補をクリア
          </button>
        </div>
      </Show>
      <Show when={status()}><p role="status">{status()}</p></Show>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <small class="muted">内部モデルID: {model}</small>
    </div>
  );
}
