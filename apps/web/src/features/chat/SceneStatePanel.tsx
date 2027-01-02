import { createEffect, createSignal, For, Show } from 'solid-js';
import { api, json, message } from '../../platform';
import { path } from './conversation';
import style from './chat.module.css';

export type OutfitStage =
  | 'clothed'
  | 'disheveled'
  | 'partially_undressed'
  | 'underwear'
  | 'undressed';

export interface SceneState {
  outfit_stage: OutfitStage;
  outfit_description: string;
  condition_tags: string[];
  location: string;
  pose: string;
  expression: string;
  updated_at?: string | null;
  turn_count?: number;
}

type SceneStatePayload = Pick<
  SceneState,
  'outfit_stage' | 'outfit_description' | 'condition_tags' | 'location' | 'pose' | 'expression'
>;

interface SceneStateResponse {
  success?: boolean;
  scene_state?: Partial<SceneState> | null;
  is_default?: boolean;
}

type SaveStatus = 'idle' | 'saving' | 'saved' | 'error';

export const OUTFIT_STAGES: readonly { value: OutfitStage; label: string }[] = [
  { value: 'clothed', label: '着衣' },
  { value: 'disheveled', label: 'はだけ' },
  { value: 'partially_undressed', label: '半脱ぎ' },
  { value: 'underwear', label: '下着' },
  { value: 'undressed', label: '脱衣' },
];

export const QUICK_CONDITION_TAGS: readonly { tag: string; label: string }[] = [
  { tag: 'torn clothes', label: '破れ' },
  { tag: 'wet', label: '濡れ' },
  { tag: 'wet clothes', label: '着衣濡れ' },
  { tag: 'dirty clothes', label: '汚れ' },
  { tag: 'sweat', label: '汗' },
  { tag: 'blush', label: '赤面' },
];

const DEFAULT_SCENE_STATE: SceneState = {
  outfit_stage: 'clothed',
  outfit_description: '',
  condition_tags: [],
  location: '',
  pose: '',
  expression: '',
  updated_at: null,
  turn_count: 0,
};

const TEXT_DEBOUNCE_MS = 450;

function normalizeTags(tags: readonly string[]): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const raw of tags) {
    const trimmed = raw.trim();
    if (!trimmed) continue;
    const key = trimmed.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(trimmed);
  }
  return result;
}

function parseTagInput(text: string): string[] {
  return normalizeTags(text.split(/[,、]/u));
}

function hasConditionTag(tags: readonly string[], target: string): boolean {
  const needle = target.toLowerCase();
  return tags.some(tag => tag.trim().toLowerCase() === needle);
}

function normalizeSceneState(raw?: Partial<SceneState> | null): SceneState {
  const stage = raw?.outfit_stage;
  const outfit_stage: OutfitStage = OUTFIT_STAGES.some(item => item.value === stage)
    ? (stage as OutfitStage)
    : 'clothed';
  return {
    outfit_stage,
    outfit_description: typeof raw?.outfit_description === 'string' ? raw.outfit_description : '',
    condition_tags: Array.isArray(raw?.condition_tags)
      ? normalizeTags(raw.condition_tags.map(tag => String(tag)))
      : [],
    location: typeof raw?.location === 'string' ? raw.location : '',
    pose: typeof raw?.pose === 'string' ? raw.pose : '',
    expression: typeof raw?.expression === 'string' ? raw.expression : '',
    updated_at: raw?.updated_at ?? null,
    turn_count: typeof raw?.turn_count === 'number' ? raw.turn_count : 0,
  };
}

function toPayload(state: SceneState): SceneStatePayload {
  return {
    outfit_stage: state.outfit_stage,
    outfit_description: state.outfit_description,
    condition_tags: state.condition_tags,
    location: state.location,
    pose: state.pose,
    expression: state.expression,
  };
}

export function SceneStatePanel(props: {
  id: string;
  online: boolean;
  revision?: number;
  messageId?: string;
}) {
  const [state, setState] = createSignal<SceneState>(DEFAULT_SCENE_STATE);
  const [tagsText, setTagsText] = createSignal('');
  const [isDefault, setIsDefault] = createSignal(true);
  const [loading, setLoading] = createSignal(false);
  const [resetting, setResetting] = createSignal(false);
  const [saveStatus, setSaveStatus] = createSignal<SaveStatus>('idle');
  const [error, setError] = createSignal('');

  let debounceTimer: number | undefined;
  let saveSeq = 0;
  let lastSessionId = '';
  let lastRevision = -1;

  function clearPendingSave() {
    if (debounceTimer !== undefined) {
      window.clearTimeout(debounceTimer);
      debounceTimer = undefined;
    }
  }

  async function persistState(sessionId: string, payload: SceneStatePayload) {
    if (!sessionId || !props.online) return;
    const seq = ++saveSeq;
    setSaveStatus('saving');
    setError('');
    try {
      const data = await api<SceneStateResponse>(
        `${path(sessionId)}/outfit-state`,
        { ...json('PUT', payload), cache: 'no-store' },
      );
      if (seq !== saveSeq || props.id !== sessionId) return;
      if (data.scene_state) {
        const synced = normalizeSceneState(data.scene_state);
        setState(synced);
        setTagsText(synced.condition_tags.join(', '));
      }
      if (typeof data.is_default === 'boolean') setIsDefault(data.is_default);
      setSaveStatus('saved');
    } catch (reason) {
      if (seq !== saveSeq || props.id !== sessionId) return;
      setSaveStatus('error');
      setError(message(reason));
    }
  }

  function scheduleTextSave(next: SceneState) {
    const sessionId = props.id;
    clearPendingSave();
    if (!sessionId || !props.online) return;
    setSaveStatus('saving');
    setError('');
    const payload = toPayload(next);
    debounceTimer = window.setTimeout(() => {
      debounceTimer = undefined;
      void persistState(sessionId, payload);
    }, TEXT_DEBOUNCE_MS);
  }

  function saveImmediate(next: SceneState) {
    const sessionId = props.id;
    clearPendingSave();
    if (!sessionId || !props.online) return;
    void persistState(sessionId, toPayload(next));
  }

  createEffect(
    () => ({
      id: props.id,
      online: props.online,
      revision: props.revision ?? 0,
      messageId: props.messageId ?? '',
    }),
    key => {
      const sessionChanged = key.id !== lastSessionId;
      const revisionChanged = key.revision !== lastRevision;
      lastSessionId = key.id;
      lastRevision = key.revision;

      // 同一セッションで新メッセージ到着時、編集中デバウンス入力があれば破棄せず維持する
      if (!sessionChanged && !revisionChanged && debounceTimer !== undefined) {
        return;
      }

      clearPendingSave();
      saveSeq += 1;
      setResetting(false);
      setError('');
      setSaveStatus('idle');
      if (!key.id) {
        setState(DEFAULT_SCENE_STATE);
        setTagsText('');
        setIsDefault(true);
        setLoading(false);
        return;
      }
      if (!key.online) {
        setLoading(false);
        return;
      }
      const controller = new AbortController();
      setLoading(true);
      void (async () => {
        try {
          const data = await api<SceneStateResponse>(`${path(key.id)}/outfit-state`, {
            signal: controller.signal,
            cache: 'no-store',
          });
          if (controller.signal.aborted) return;
          const next = normalizeSceneState(data.scene_state);
          setState(next);
          setTagsText(next.condition_tags.join(', '));
          setIsDefault(data.is_default ?? true);
        } catch (reason) {
          if (!controller.signal.aborted) setError(message(reason));
        } finally {
          if (!controller.signal.aborted) setLoading(false);
        }
      })();
      return () => {
        controller.abort();
      };
    },
  );

  function selectStage(stage: OutfitStage) {
    if (state().outfit_stage === stage) return;
    const next: SceneState = { ...state(), outfit_stage: stage };
    setState(next);
    setIsDefault(false);
    saveImmediate(next);
  }

  function toggleQuickTag(tag: string) {
    const current = state().condition_tags;
    const needle = tag.toLowerCase();
    const nextTags = hasConditionTag(current, tag)
      ? current.filter(item => item.trim().toLowerCase() !== needle)
      : normalizeTags([...current, tag]);
    const next: SceneState = { ...state(), condition_tags: nextTags };
    setState(next);
    setTagsText(nextTags.join(', '));
    setIsDefault(false);
    saveImmediate(next);
  }

  function updateTagsText(value: string) {
    setTagsText(value);
    const nextTags = parseTagInput(value);
    const next: SceneState = { ...state(), condition_tags: nextTags };
    setState(next);
    setIsDefault(false);
    scheduleTextSave(next);
  }

  function updateTextField(
    field: 'location' | 'pose' | 'expression' | 'outfit_description',
    value: string,
  ) {
    const next: SceneState = { ...state(), [field]: value };
    setState(next);
    setIsDefault(false);
    scheduleTextSave(next);
  }

  async function resetState() {
    const sessionId = props.id;
    if (!sessionId || !props.online || resetting()) return;
    clearPendingSave();
    const seq = ++saveSeq;
    setResetting(true);
    setSaveStatus('saving');
    setError('');
    try {
      const data = await api<SceneStateResponse>(`${path(sessionId)}/outfit-state`, {
        method: 'DELETE',
        cache: 'no-store',
      });
      if (seq !== saveSeq || props.id !== sessionId) return;
      const next = normalizeSceneState(data.scene_state);
      setState(next);
      setTagsText(next.condition_tags.join(', '));
      setIsDefault(true);
      setSaveStatus('saved');
    } catch (reason) {
      if (seq !== saveSeq || props.id !== sessionId) return;
      setSaveStatus('error');
      setError(message(reason));
    } finally {
      if (seq === saveSeq) setResetting(false);
    }
  }

  function statusLabel(): string {
    switch (saveStatus()) {
      case 'saving':
        return '保存中…';
      case 'saved':
        return '保存済み';
      case 'error':
        return '保存失敗';
      default:
        return isDefault() ? '初期状態' : '';
    }
  }

  const disabled = () => !props.online || resetting();

  return (
    <Show
      when={props.id}
      fallback={<p>会話未開始</p>}
    >
      <div class={style.sceneState}>
        <div class={style.sceneHeader}>
          <span class={style.sceneTitle}>衣装・場所・姿勢</span>
          <span role="status" class={style.sceneStatus} data-status={saveStatus()}>
            {loading() ? '読み込み中…' : statusLabel()}
          </span>
        </div>

        <Show when={!props.online}>
          <p class={style.statusText}>オフライン</p>
        </Show>

        <Show when={error()}>
          <p role="alert" class={style.sceneError}>{error()}</p>
        </Show>

        <section class={style.sceneSection} aria-label="衣装段階">
          <span class={style.sceneSectionLabel}>衣装段階</span>
          <div class={style.sceneChipGroup} role="group" aria-label="衣装段階の選択">
            <For each={OUTFIT_STAGES}>{item =>
              <button
                type="button"
                class={style.sceneChip}
                aria-pressed={state().outfit_stage === item.value ? 'true' : 'false'}
                disabled={disabled()}
                onClick={() => selectStage(item.value)}
              >
                {item.label}
              </button>
            }</For>
          </div>
        </section>

        <section class={style.sceneSection} aria-label="状態タグ">
          <span class={style.sceneSectionLabel}>状態タグ</span>
          <div class={style.sceneChipGroup} role="group" aria-label="状態タグのクイック切替">
            <For each={QUICK_CONDITION_TAGS}>{item =>
              <button
                type="button"
                class={style.sceneChip}
                aria-pressed={hasConditionTag(state().condition_tags, item.tag) ? 'true' : 'false'}
                disabled={disabled()}
                title={item.tag}
                onClick={() => toggleQuickTag(item.tag)}
              >
                {item.label}
              </button>
            }</For>
          </div>
          <label class={style.sceneField}>
            <span>タグ一覧（カンマ区切り）</span>
            <input
              type="text"
              value={tagsText()}
              disabled={disabled()}
              onInput={event => updateTagsText(event.currentTarget.value)}
            />
          </label>
        </section>

        <label class={style.sceneField}>
          <span>場所</span>
          <input
            type="text"
            value={state().location}
            disabled={disabled()}
            onInput={event => updateTextField('location', event.currentTarget.value)}
          />
        </label>

        <label class={style.sceneField}>
          <span>姿勢</span>
          <input
            type="text"
            value={state().pose}
            disabled={disabled()}
            onInput={event => updateTextField('pose', event.currentTarget.value)}
          />
        </label>

        <label class={style.sceneField}>
          <span>表情</span>
          <input
            type="text"
            value={state().expression}
            disabled={disabled()}
            onInput={event => updateTextField('expression', event.currentTarget.value)}
          />
        </label>

        <label class={style.sceneField}>
          <span>着替え・衣装指定</span>
          <textarea
            rows={2}
            value={state().outfit_description}
            disabled={disabled()}
            onInput={event => updateTextField('outfit_description', event.currentTarget.value)}
          />
        </label>

        <div class={style.sceneFooter}>
          <button
            type="button"
            class={style.sceneReset}
            disabled={disabled()}
            onClick={() => void resetState()}
          >
            {resetting() ? 'リセット中…' : '状態をリセット'}
          </button>
        </div>
      </div>
    </Show>
  );
}
