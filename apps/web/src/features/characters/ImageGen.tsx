import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { api, json, message } from '../../platform';
import {
  type Character,
  type ComfyUIConfig,
  type ImageGenTrigger,
  manage,
  part,
} from './api';
import css from './characters.module.css';

export interface ImageGenValues {
  auto_image_gen: boolean;
  image_gen_trigger: ImageGenTrigger;
  image_gen_interval: number;
  appearance_tags: string;
  negative_tags: string;
  comfyui_config: ComfyUIConfig;
}

export const IMAGE_GEN_KEYS: (keyof ImageGenValues)[] = [
  'auto_image_gen',
  'image_gen_trigger',
  'image_gen_interval',
  'appearance_tags',
  'negative_tags',
  'comfyui_config',
];

const TRIGGERS: { value: ImageGenTrigger; label: string }[] = [
  { value: 'scene_change', label: '場面転換' },
  { value: 'emotion_change', label: '感情変化' },
  { value: 'every_n', label: 'N往復ごと' },
];

type ComfyFieldSpec = {
  key: keyof ComfyUIConfig;
  label: string;
  kind: 'text' | 'int' | 'float';
  min?: number;
};

const COMFY_FIELDS: ComfyFieldSpec[] = [
  { key: 'checkpoint', label: 'チェックポイント', kind: 'text' },
  { key: 'workflow_path', label: 'ワークフローパス', kind: 'text' },
  { key: 'lora', label: 'LoRA', kind: 'text' },
  { key: 'lora_strength', label: 'LoRA強度', kind: 'float', min: 0 },
  { key: 'width', label: '幅 (px)', kind: 'int', min: 64 },
  { key: 'height', label: '高さ (px)', kind: 'int', min: 64 },
  { key: 'steps', label: 'ステップ数', kind: 'int', min: 1 },
  { key: 'cfg', label: 'CFG', kind: 'float', min: 0.5 },
  { key: 'sampler', label: 'サンプラー', kind: 'text' },
  { key: 'scheduler', label: 'スケジューラ', kind: 'text' },
  { key: 'seed', label: 'シード', kind: 'int', min: 0 },
];

function coerceTrigger(raw: unknown): ImageGenTrigger {
  if (raw === 'emotion_change' || raw === 'every_n' || raw === 'scene_change') return raw;
  return 'scene_change';
}

function coerceInterval(raw: unknown): number {
  const n = typeof raw === 'number' ? raw : Number.parseInt(String(raw ?? ''), 10);
  return Number.isFinite(n) && n >= 1 ? Math.floor(n) : 5;
}

function cloneConfig(raw: unknown): ComfyUIConfig {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  return { ...(raw as ComfyUIConfig) };
}

export function extractImageGen(char: Partial<Character>): ImageGenValues {
  return {
    auto_image_gen: Boolean(char.auto_image_gen),
    image_gen_trigger: coerceTrigger(char.image_gen_trigger),
    image_gen_interval: coerceInterval(char.image_gen_interval),
    appearance_tags: char.appearance_tags ?? '',
    negative_tags: char.negative_tags ?? '',
    comfyui_config: cloneConfig(char.comfyui_config),
  };
}

function stableJson(value: unknown): string {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b));
    return JSON.stringify(Object.fromEntries(entries));
  }
  return JSON.stringify(value);
}

function formatConfigJson(cfg: ComfyUIConfig): string {
  return Object.keys(cfg).length ? JSON.stringify(cfg, null, 2) : '{}';
}

function diffPayload(current: ImageGenValues, base: ImageGenValues): Partial<ImageGenValues> {
  const out: Partial<ImageGenValues> = {};
  if (current.auto_image_gen !== base.auto_image_gen) out.auto_image_gen = current.auto_image_gen;
  if (current.image_gen_trigger !== base.image_gen_trigger) out.image_gen_trigger = current.image_gen_trigger;
  if (current.image_gen_interval !== base.image_gen_interval) out.image_gen_interval = current.image_gen_interval;
  if (current.appearance_tags !== base.appearance_tags) out.appearance_tags = current.appearance_tags;
  if (current.negative_tags !== base.negative_tags) out.negative_tags = current.negative_tags;
  if (stableJson(current.comfyui_config) !== stableJson(base.comfyui_config)) {
    out.comfyui_config = cloneConfig(current.comfyui_config);
  }
  return out;
}

type SaveState = 'idle' | 'pending' | 'saving' | 'saved' | 'error';

export function ImageGenSection(props: {
  character: Character;
  online: boolean;
  disabled?: boolean;
  onDraftChange?: (patch: Partial<Character>) => void;
  onPersisted?: (updated: Character) => void;
}) {
  const initialChar = untrack(() => props.character);
  const initialValues = extractImageGen(initialChar);

  let currentSaved: ImageGenValues = initialValues;
  let currentValues: ImageGenValues = initialValues;
  let currentIntervalInput = String(initialValues.image_gen_interval);
  let currentJsonError = '';
  let trackedId = initialChar.id;

  const existing = () => Boolean(props.character.id);
  const [values, setValuesSignal] = createSignal<ImageGenValues>(initialValues);
  const [intervalInput, setIntervalInputSignal] = createSignal(currentIntervalInput);
  const [jsonText, setJsonText] = createSignal(formatConfigJson(initialValues.comfyui_config));
  const [jsonError, setJsonErrorSignal] = createSignal('');
  const [saveState, setSaveState] = createSignal<SaveState>('idle');
  const [saveError, setSaveError] = createSignal('');

  function setSaved(next: ImageGenValues) {
    currentSaved = next;
  }

  function setCurrent(next: ImageGenValues) {
    currentValues = next;
    setValuesSignal(next);
  }

  function setIntervalText(next: string) {
    currentIntervalInput = next;
    setIntervalInputSignal(next);
  }

  function setJsonErr(msg: string) {
    currentJsonError = msg;
    setJsonErrorSignal(msg);
  }

  let reqController = new AbortController();
  let generation = 0;
  let disposed = false;
  let debounceTimer: number | undefined;
  let composing = false;
  let inFlight = false;
  let queued = false;

  function clearTimer() {
    if (debounceTimer !== undefined) {
      window.clearTimeout(debounceTimer);
      debounceTimer = undefined;
    }
  }

  onSettled(() => () => {
    disposed = true;
    generation += 1;
    clearTimer();
    reqController.abort();
  });

  // Reset local state and abort in-flight saves when switching to a different character.
  createEffect(
    () => props.character.id,
    nextId => {
      if (nextId !== trackedId) {
        trackedId = nextId;
        generation += 1;
        clearTimer();
        reqController.abort();
        reqController = new AbortController();
        inFlight = false;
        queued = false;
        composing = false;
        const fresh = extractImageGen(untrack(() => props.character));
        setSaved(fresh);
        setCurrent(fresh);
        setIntervalText(String(fresh.image_gen_interval));
        setJsonText(formatConfigJson(fresh.comfyui_config));
        setJsonErr('');
        setSaveState('idle');
        setSaveError('');
      }
    },
  );

  function hasPendingDiff(): boolean {
    return Object.keys(diffPayload(currentValues, currentSaved)).length > 0;
  }

  async function flushSave() {
    if (disposed || !existing()) return;
    clearTimer();
    if (composing || currentJsonError) {
      queued = true;
      return;
    }
    if (!props.online) {
      setSaveState('error');
      setSaveError('オフラインのため自動保存できません。接続回復後に再試行してください。');
      return;
    }
    if (inFlight) {
      queued = true;
      return;
    }
    const payload = diffPayload(currentValues, currentSaved);
    if (Object.keys(payload).length === 0) {
      if (saveState() === 'pending') setSaveState('saved');
      return;
    }
    const myGen = generation;
    const mySignal = reqController.signal;
    const targetId = props.character.id;
    inFlight = true;
    queued = false;
    setSaveState('saving');
    setSaveError('');
    try {
      const result = await api<{ character: Character }>(`${manage}/${part(targetId)}`, {
        ...json('PUT', payload),
        signal: mySignal,
      });
      if (disposed || mySignal.aborted || myGen !== generation) return;
      const persisted = extractImageGen(result.character);
      setSaved(persisted);
      props.onPersisted?.(result.character);
      if (Object.keys(diffPayload(currentValues, persisted)).length === 0) {
        setSaveState('saved');
      } else {
        queued = true;
      }
    } catch (reason) {
      if (!disposed && !mySignal.aborted && myGen === generation) {
        setSaveState('error');
        setSaveError(message(reason));
      }
    } finally {
      if (!disposed && myGen === generation) {
        inFlight = false;
        if (!mySignal.aborted && queued && !composing && !currentJsonError) {
          queued = false;
          void flushSave();
        }
      }
    }
  }

  function scheduleSave(immediate = false) {
    if (disposed || !existing()) return;
    clearTimer();
    if (currentJsonError) return;
    if (immediate) {
      void flushSave();
      return;
    }
    setSaveState('pending');
    if (!composing) {
      debounceTimer = window.setTimeout(() => {
        debounceTimer = undefined;
        void flushSave();
      }, 600);
    }
  }

  function applyUpdate(patch: Partial<ImageGenValues>, immediate = false) {
    const next: ImageGenValues = { ...currentValues, ...patch };
    setCurrent(next);
    if (patch.comfyui_config !== undefined) {
      setJsonText(formatConfigJson(next.comfyui_config));
      setJsonErr('');
    }
    if (!existing()) {
      props.onDraftChange?.(patch);
      return;
    }
    scheduleSave(immediate);
  }

  function toggleAutoImageGen() {
    if (props.disabled) return;
    applyUpdate({ auto_image_gen: !currentValues.auto_image_gen }, true);
  }

  function selectTrigger(trigger: ImageGenTrigger) {
    if (props.disabled) return;
    applyUpdate({ image_gen_trigger: trigger }, true);
  }

  function updateInterval(raw: string) {
    setIntervalText(raw);
    const trimmed = raw.trim();
    if (!trimmed) return;
    const parsed = Number.parseInt(trimmed, 10);
    if (Number.isFinite(parsed) && parsed >= 1) {
      applyUpdate({ image_gen_interval: parsed }, false);
    }
  }

  function normalizeIntervalOnBlur() {
    const clamped = coerceInterval(currentIntervalInput);
    setIntervalText(String(clamped));
    if (clamped !== currentValues.image_gen_interval) {
      applyUpdate({ image_gen_interval: clamped }, true);
    } else if (hasPendingDiff()) {
      void flushSave();
    }
  }

  function updateComfyField(spec: ComfyFieldSpec, raw: string) {
    const nextCfg = cloneConfig(currentValues.comfyui_config);
    const trimmed = raw.trim();
    if (trimmed === '') {
      delete nextCfg[spec.key];
    } else if (spec.kind === 'int') {
      const parsed = Number.parseInt(trimmed, 10);
      if (!Number.isFinite(parsed)) return;
      nextCfg[spec.key] = parsed;
    } else if (spec.kind === 'float') {
      const parsed = Number.parseFloat(trimmed);
      if (!Number.isFinite(parsed)) return;
      nextCfg[spec.key] = parsed;
    } else {
      nextCfg[spec.key] = raw;
    }
    applyUpdate({ comfyui_config: nextCfg }, false);
  }

  function updateComfyJson(raw: string) {
    setJsonText(raw);
    const trimmed = raw.trim();
    if (!trimmed) {
      setJsonErr('');
      setCurrent({ ...currentValues, comfyui_config: {} });
      if (!existing()) {
        props.onDraftChange?.({ comfyui_config: {} });
      } else {
        scheduleSave(false);
      }
      return;
    }
    try {
      const parsed: unknown = JSON.parse(trimmed);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        setJsonErr('comfyui_config は JSON オブジェクト（{}）で指定してください。');
        clearTimer();
        return;
      }
      setJsonErr('');
      const nextCfg = cloneConfig(parsed);
      setCurrent({ ...currentValues, comfyui_config: nextCfg });
      if (!existing()) {
        props.onDraftChange?.({ comfyui_config: nextCfg });
      } else {
        scheduleSave(false);
      }
    } catch {
      setJsonErr('JSON 構文を確認してください。');
      clearTimer();
    }
  }

  function onCompositionStart() {
    composing = true;
    clearTimer();
  }

  function onCompositionEnd() {
    composing = false;
    if (existing() && (queued || hasPendingDiff()) && !currentJsonError) {
      scheduleSave(false);
    }
  }

  function onBlurFlush() {
    if (existing() && !composing && !currentJsonError && hasPendingDiff()) {
      void flushSave();
    }
  }

  const statusText = createMemo(() => {
    if (!existing()) return '未作成';
    switch (saveState()) {
      case 'saving': return '保存中…';
      case 'saved': return '自動保存済み';
      case 'pending': return '自動保存待機中…';
      case 'error': return '保存エラー';
      default: return '変更なし';
    }
  });

  return (
    <section class={css.imageGen} aria-labelledby="image-gen-heading">
      <div class={css.imageGenHead}>
        <div class={css.imageGenTitle}>
          <h3 id="image-gen-heading">自動画像生成</h3>
          <span
            class={css.imageGenBadge}
            data-state={saveState()}
            role="status"
            aria-live="polite"
          >
            {statusText()}
          </span>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={values().auto_image_gen ? 'true' : 'false'}
          aria-label="自動画像生成のON/OFF"
          class={css.switch}
          disabled={props.disabled}
          onClick={toggleAutoImageGen}
        >
          <span class={css.switchTrack} aria-hidden="true">
            <span class={css.switchThumb} />
          </span>
          <span>{values().auto_image_gen ? 'ON' : 'OFF'}</span>
        </button>
      </div>

      <Show when={saveError()}>
        <div class={css.imageGenError}>
          <p role="alert">{saveError()}</p>
          <Show when={existing()}>
            <button type="button" class="outline" onClick={() => void flushSave()}>再試行</button>
          </Show>
        </div>
      </Show>

      <div class={css.imageGenBody}>
        <div class={css.imageGenRow}>
          <span class={css.fieldLabel} id="image-gen-trigger-label">画像の生成条件</span>
          <div class={css.triggerGroup} role="radiogroup" aria-labelledby="image-gen-trigger-label">
            <For each={TRIGGERS}>{item => (
              <button
                type="button"
                role="radio"
                aria-checked={values().image_gen_trigger === item.value ? 'true' : 'false'}
                class={css.triggerBtn}
                disabled={props.disabled}
                onClick={() => selectTrigger(item.value)}
              >
                {item.label}
              </button>
            )}</For>
          </div>
        </div>

        <label class={css.intervalField}>
          生成間隔（往復数）
          <input
            type="number"
            min="1"
            step="1"
            inputmode="numeric"
            value={intervalInput()}
            disabled={props.disabled}
            onInput={e => updateInterval(e.currentTarget.value)}
            onBlur={normalizeIntervalOnBlur}
          />
        </label>

        <label>
          外見タグ
          <textarea
            rows={3}
            value={values().appearance_tags}
            disabled={props.disabled}
            onCompositionStart={onCompositionStart}
            onCompositionEnd={onCompositionEnd}
            onInput={e => applyUpdate({ appearance_tags: e.currentTarget.value }, false)}
            onBlur={onBlurFlush}
          />
        </label>

        <label>
          ネガティブタグ
          <textarea
            rows={2}
            value={values().negative_tags}
            disabled={props.disabled}
            onCompositionStart={onCompositionStart}
            onCompositionEnd={onCompositionEnd}
            onInput={e => applyUpdate({ negative_tags: e.currentTarget.value }, false)}
            onBlur={onBlurFlush}
          />
        </label>

        <div class={css.comfyBlock}>
          <span class={css.fieldLabel}>手動画像生成の ComfyUI 設定</span>
          <div class={css.comfyGrid}>
            <For each={COMFY_FIELDS}>{spec => (
              <label>
                {spec.label}
                <input
                  type={spec.kind === 'text' ? 'text' : 'number'}
                  min={spec.min}
                  step={spec.kind === 'text' ? undefined : 'any'}
                  value={values().comfyui_config[spec.key] === undefined ? '' : String(values().comfyui_config[spec.key])}
                  disabled={props.disabled}
                  onCompositionStart={onCompositionStart}
                  onCompositionEnd={onCompositionEnd}
                  onInput={e => updateComfyField(spec, e.currentTarget.value)}
                  onBlur={onBlurFlush}
                />
              </label>
            )}</For>
          </div>

          <details class={css.comfyJsonDetails}>
            <summary>詳細 JSON (comfyui_config)</summary>
            <label>
              ComfyUI 設定 JSON
              <textarea
                rows={4}
                class={css.comfyJson}
                spellcheck="false"
                value={jsonText()}
                disabled={props.disabled}
                aria-invalid={jsonError() ? 'true' : undefined}
                onCompositionStart={onCompositionStart}
                onCompositionEnd={onCompositionEnd}
                onInput={e => updateComfyJson(e.currentTarget.value)}
                onBlur={onBlurFlush}
              />
            </label>
            <Show when={jsonError()}>
              <p role="alert">{jsonError()}</p>
            </Show>
          </details>
        </div>
      </div>
    </section>
  );
}
