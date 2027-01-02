import { createSignal, For, Show } from 'solid-js';
import { api, ApiError, json, message } from '../../../platform';
import { path, segment } from '../conversation';
import type { ToolContext, ToolDialog } from '../tools';
import style from '../chat.module.css';

export interface Scene {
  mood: string;
  pacing: 'slow' | 'balanced' | 'fast';
  intensity: number;
  variables: Record<string, string>;
}

/** Vellium constants.ts DEFAULT_SCENE_STATE。チャットモードはキャラクター側の設定が持つ。 */
export const DEFAULT_SCENE: Scene = {
  mood: 'teasing',
  pacing: 'slow',
  intensity: 0.7,
  variables: { dialogueStyle: 'teasing', initiative: '65', descriptiveness: '70', unpredictability: '45', emotionalDepth: '75' },
};

/** 原版の遅延保存の間隔。 */
export const SAVE_DELAY = 600;

const paces = { slow: '遅い', balanced: 'バランス', fast: '速い' } as const;
const styles = { teasing: 'からかい', playful: '遊び心', dominant: '主導的', tender: 'やさしい', formal: 'フォーマル', chaotic: 'カオス' } as const;
const axes = {
  intensity: ['強度', '最小', '低い', '中程度', '高い', '極端'],
  initiative: ['主体性', '受け身', '控えめ', 'バランス', '積極的', '主導的'],
  descriptiveness: ['描写量', '最小限', '簡潔', 'バランス', '詳細', '豊かで詳細'],
  unpredictability: ['予測不能性', '予測可能', '安定', '変化あり', '意外', '混沌'],
  emotionalDepth: ['感情の深さ', '抑制的', '繊細', 'バランス', '深い', '強烈'],
} as const;
const percentAxes = ['initiative', 'descriptiveness', 'unpredictability', 'emotionalDepth'] as const;

/** sceneLevels.ts の 5 段階。 */
export function levelName(axis: keyof typeof axes, percent: number) {
  const value = Number.isFinite(percent) ? Math.max(0, Math.min(100, percent)) : 0;
  return axes[axis][value <= 20 ? 1 : value <= 40 ? 2 : value <= 60 ? 3 : value <= 80 ? 4 : 5];
}

/** utils.ts readSceneVarPercent。 */
export function percentOf(variables: Record<string, string>, key: string, fallback = 60) {
  const raw = Number(variables[key]);
  return Number.isFinite(raw) ? Math.max(0, Math.min(100, Math.round(raw))) : fallback;
}

/** hooks.ts の読み込み時の補完（欠けた項目は既定値、location と time は捨てる）。 */
export function normalizeScene(value: Partial<Scene> | null | undefined): Scene {
  const variables: Record<string, string> = { ...value?.variables };
  delete variables.location;
  delete variables.time;
  return {
    mood: value?.mood || DEFAULT_SCENE.mood,
    pacing: value?.pacing || DEFAULT_SCENE.pacing,
    intensity: typeof value?.intensity === 'number' ? value.intensity : DEFAULT_SCENE.intensity,
    variables,
  };
}

interface Person { id: string; name: string }
interface Policy {
  engine?: string;
  enabled?: boolean;
  vellium?: { authorNote?: string; chatMode?: string } & Record<string, unknown>;
}
interface View { generation: number; policy: Policy }
type Saving = '' | 'pending' | 'saving' | 'saved';

/** 最後の入力から SAVE_DELAY 後に 1 回保存し、保存は順に直列化する。 */
function delayed(save: () => Promise<void>) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let chain: Promise<void> | undefined;
  function run() {
    clearTimeout(timer);
    timer = undefined;
    const next: Promise<void> = (chain ?? Promise.resolve()).then(save).finally(() => { if (chain === next) chain = undefined; });
    chain = next;
    return next;
  }
  return {
    schedule() {
      clearTimeout(timer);
      timer = setTimeout(() => void run(), SAVE_DELAY);
    },
    /** 未保存があれば直ちに保存する。何も無ければ undefined。 */
    flush: (): Promise<void> | undefined => timer !== undefined ? run() : chain,
    waiting: () => timer !== undefined,
  };
}

/** 会話の場面状態（Vellium の Scene State）と作者ノート。変更は原版と同じく自動保存する。 */
export function createSceneState(host: ToolContext) {
  const initial: Scene = { ...DEFAULT_SCENE, variables: { ...DEFAULT_SCENE.variables } };
  const [scene, setScene] = createSignal<Scene>(initial);
  const [status, setStatus] = createSignal<Saving>('');
  const [failure, setFailure] = createSignal('');
  const [people, setPeople] = createSignal<Person[]>([]);
  const [person, setPerson] = createSignal('');
  const [view, setView] = createSignal<View>();
  const [note, setNote] = createSignal('');
  const [noteStatus, setNoteStatus] = createSignal<Saving>('');
  const [noteFailure, setNoteFailure] = createSignal('');
  // Signals are batched; saves read these plain values.
  let current = initial;
  let revision = 0;
  let conversation = '';
  let noteTarget = '';
  let noteValue = '';

  const scenes = delayed(async () => {
    const target = conversation;
    const sent = current;
    setStatus('saving');
    try {
      await api(path(target) + '/scene-state', json('PUT', sent));
      setFailure('');
      setStatus(current === sent ? 'saved' : 'pending');
    } catch (reason) {
      setFailure('シーン状態を保存できませんでした。' + message(reason));
      setStatus('');
    }
  });

  function put(next: Scene) {
    current = next;
    revision += 1;
    setScene(next);
    setStatus('pending');
    scenes.schedule();
  }

  /** 保存済みの状態を読む。無ければ原版と同じ既定値を表示して保存する。 */
  async function load(signal: AbortSignal | null = null) {
    const target = host.id();
    conversation = target;
    await scenes.flush();
    const atStart = revision;
    let saved: Scene | undefined;
    try {
      saved = await api<Scene>(path(target) + '/scene-state', { signal });
    } catch (reason) {
      // 404 だけを「未保存」とする。一時的な失敗で保存済みの状態を上書きしない。
      if (!(reason instanceof ApiError) || reason.status !== 404) throw reason;
    }
    if (atStart !== revision) return;
    if (!saved) {
      put(normalizeScene(DEFAULT_SCENE));
      return;
    }
    current = normalizeScene(saved);
    setScene(current);
    setStatus('');
  }

  const personPath = (target: string, id: string) => path(target) + '/character-engine/' + segment(id);

  const notes = delayed(async () => {
    const target = conversation;
    const id = noteTarget;
    const value = noteValue;
    setNoteStatus('saving');
    // Each save reads the newest generation and policy so other settings are kept.
    const write = async () => {
      const latest = await api<View>(personPath(target, id));
      const policy = { ...latest.policy, vellium: { ...latest.policy.vellium, authorNote: value } };
      return api<View>(personPath(target, id), json('PUT', { generation: latest.generation, policy }));
    };
    try {
      // An accepted reply or its analysis may advance the generation between read and write.
      const saved = await write().catch(reason => {
        if (reason instanceof ApiError && reason.status === 409) return write();
        throw reason;
      });
      if (id === noteTarget) setView(saved);
      setNoteFailure('');
      setNoteStatus(value === noteValue ? 'saved' : 'pending');
    } catch (reason) {
      setNoteFailure('作者ノートを保存できませんでした。' + message(reason));
      setNoteStatus('');
    }
  });

  /** 作者ノートの対象を読む。失敗しても場面状態の編集は続けられる。 */
  async function choose(id: string, signal: AbortSignal | null = null) {
    await notes.flush();
    noteTarget = id;
    noteValue = '';
    setNote('');
    setPerson(id);
    setView(undefined);
    setNoteStatus('');
    setNoteFailure('');
    if (!id) return;
    try {
      const next = await api<View>(personPath(conversation, id), { signal });
      if (noteTarget !== id) return;
      noteValue = next.policy?.vellium?.authorNote ?? '';
      setNote(noteValue);
      setView(next);
    } catch (reason) {
      if (noteTarget === id) setNoteFailure('作者ノートを読み込めませんでした。' + message(reason));
    }
  }

  function writeNote(value: string) {
    noteValue = value;
    setNote(value);
    setNoteStatus('pending');
    notes.schedule();
  }

  const statusText = (value: Saving) => value === 'saved' ? '保存しました' : value ? '自動保存中…' : '';
  const vellium = () => view()?.policy.engine === 'vellium' && !!view()?.policy.enabled;
  const pure = () => view()?.policy.vellium?.chatMode === 'pure_chat';
  const variable = (key: string, value: string) => put({ ...current, variables: { ...current.variables, [key]: value } });

  const dialog: ToolDialog = {
    title: 'シーン状態',
    closeLabel: '閉じる',
    async load(signal) {
      setFailure('');
      await load(signal);
      const list = (await api<{ characters?: Person[] }>(path(host.id()) + '/character-engine', { signal })).characters ?? [];
      setPeople(list);
      await choose(list.some(row => row.id === noteTarget) ? noteTarget : list[0]?.id ?? '', signal);
    },
    body: () => <>
      <fieldset class={style.scene} disabled={pure()} aria-label="場面の状態">
        <label>ムード<input name="scene-mood" value={scene().mood} maxlength="500" autocomplete="off"
          onInput={e => put({ ...current, mood: e.currentTarget.value })} /></label>
        <label>ペーシング<select name="scene-pacing" onChange={e => put({ ...current, pacing: e.currentTarget.value as Scene['pacing'] })}>
          <For each={Object.entries(paces)}>{([value, name]) =>
            <option value={value} selected={scene().pacing === value}>{name}</option>}</For>
        </select></label>
        <label><span class={style.sceneValue}>{axes.intensity[0]}
          <small>{Math.round(scene().intensity * 100)}%（{levelName('intensity', scene().intensity * 100)}）</small></span>
          <input type="range" min="0" max="1" step="0.05" aria-label={axes.intensity[0]} value={scene().intensity}
            aria-valuetext={`${Math.round(scene().intensity * 100)}%、${levelName('intensity', scene().intensity * 100)}`}
            onInput={e => put({ ...current, intensity: Number(e.currentTarget.value) })} /></label>
        <label>会話スタイル<select name="scene-dialogue-style" onChange={e => variable('dialogueStyle', e.currentTarget.value)}>
          <Show when={!Object.hasOwn(styles, scene().variables.dialogueStyle || 'teasing')}>
            <option value={scene().variables.dialogueStyle} selected>{scene().variables.dialogueStyle}</option>
          </Show>
          <For each={Object.entries(styles)}>{([value, name]) =>
            <option value={value} selected={(scene().variables.dialogueStyle || 'teasing') === value}>{name}</option>}</For>
        </select></label>
        <For each={percentAxes}>{key => <label>
          <span class={style.sceneValue}>{axes[key][0]}
            <small>{percentOf(scene().variables, key)}%（{levelName(key, percentOf(scene().variables, key))}）</small></span>
          <input type="range" min="0" max="100" step="5" aria-label={axes[key][0]} value={percentOf(scene().variables, key)}
            aria-valuetext={`${percentOf(scene().variables, key)}%、${levelName(key, percentOf(scene().variables, key))}`}
            onInput={e => variable(key, String(Math.max(0, Math.min(100, Math.round(Number(e.currentTarget.value))))))} />
        </label>}</For>
      </fieldset>
      <Show when={pure()}><p class="muted">通常の会話モード</p></Show>
      <Show when={status()}><p class={style.statusText} role="status">{statusText(status())}</p></Show>
      <Show when={failure()}>
        <div role="alert">{failure()} <button type="button" class="outline" onClick={() => put({ ...current })}>保存し直す</button></div>
      </Show>
      <Show when={people().length}>
        <fieldset class={style.scene}>
          <legend>作者ノート</legend>
          <Show when={people().length > 1}>
            <label>作者ノートの対象<select name="scene-note-character"
              onChange={e => void choose(e.currentTarget.value)}>
              <For each={people()}>{row => <option value={row.id} selected={person() === row.id}>{row.name}</option>}</For>
            </select></label>
          </Show>
          <textarea name="scene-author-note" aria-label="作者ノート" rows="4" maxlength="4096" value={note()}
            disabled={!view() || !vellium() || pure()}
            onInput={e => writeNote(e.currentTarget.value)} />
          <Show when={view() && !vellium()}>
            <button type="button" class="outline" onClick={() => host.navigate('characters', person(), host.id())}>記憶と状態を開く</button>
          </Show>
          <Show when={vellium() && noteStatus()}><p class={style.statusText} role="status">{statusText(noteStatus())}</p></Show>
          <Show when={noteFailure()}>
            <div role="alert">{noteFailure()} <Show when={view()} fallback={
              <button type="button" class="outline" onClick={() => void choose(person())}>再試行</button>}>
              <button type="button" class="outline" onClick={() => writeNote(noteValue)}>保存し直す</button>
            </Show></div>
          </Show>
        </fieldset>
      </Show>
    </>,
  };

  return {
    dialog,
    load,
    /** 送信前と画面を離れる前に、未保存の変更を書き込む。 */
    flush(): Promise<unknown> | undefined {
      const pending = [scenes.flush(), notes.flush()].filter(item => !!item);
      return pending.length ? Promise.all(pending) : undefined;
    },
  };
}
