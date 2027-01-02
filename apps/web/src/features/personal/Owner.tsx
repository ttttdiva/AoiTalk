import { createSignal, onSettled, Show, untrack } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import type { components } from '../../openapi';
import s from './personal.module.css';

export type Schema = components['schemas'];
export type Owner = { ctx: ScreenProps };
export const field = (data: FormData, key: string) => String(data.get(key) ?? '').trim();
export function required(data: FormData, key: string) {
  const value = field(data, key);
  if (!value) throw new ApiError(400, '入力が必要な項目を確認してください。');
  return value;
}
export function ref(value: string) {
  if (!value || value === '.' || value === '..' || /[\\/]/.test(value))
    throw new ApiError(400, '参照先を確認してください。');
  return encodeURIComponent(value);
}
export type Command = { path: string; data: Record<string, unknown>; preview?: boolean };
type Serialized = { path: string; init: RequestInit; preview: boolean };

function freeze(command: Command): Serialized {
  const data = command.preview ? command.data : {...command.data, idempotency_key: crypto.randomUUID()};
  return {path: command.path, init: json('POST', data), preview: !!command.preview};
}

// The authenticated cookie is the only authority. A pending command exists
// only in this form, with immutable serialized bytes, never in browser storage.
export function Submit<T = unknown>(props: Owner & {
  label: string;
  prepare: (data: FormData) => Command | Command[] | Promise<Command>;
  done: (response: T) => void;
  verify?: (response: T) => boolean;
  children?: JSX.Element;
  disabled?: boolean;
  secondary?: boolean;
  confirm?: string;
  cancel?: () => void;
  inline?: boolean;
  onLock?: (locked: boolean) => void;
}) {
  const draftKey = () => 'personal:submit:' + [
    props.ctx.route.section, props.ctx.route.id ?? '', props.ctx.route.sub ?? '', props.label,
  ].join(':');
  const formDraft = createDraft<Record<string, string | boolean>>({
    key: draftKey,
    actor: () => props.ctx.user?.id,
    storage: 'memory',
    initial: () => ({}),
    isEmpty: v => Object.keys(v).length === 0,
  });
  const [error, setError] = createSignal('');
  const [pending, setPending] = createSignal(false);
  const [busy, setBusy] = createSignal(false);
  let inFlight = false;
  let disposed = false;
  let retry: Serialized[] = [];
  let owner = '';
  let form!: HTMLFormElement;
  onSettled(() => {
    if (untrack(formDraft.resumed)) {
      const saved = untrack(formDraft.value);
      for (const el of Array.from(form.elements)) {
        if (el instanceof HTMLInputElement) {
          if (!el.name || el.type === 'file' || el.type === 'password' || el.type === 'hidden') continue;
          if (!(el.name in saved)) continue;
          if (el.type === 'checkbox') el.checked = Boolean(saved[el.name]);
          else if (el.type === 'radio') el.checked = el.value === String(saved[el.name]);
          else el.value = String(saved[el.name]);
        } else if (el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) {
          if (el.name && el.name in saved) el.value = String(saved[el.name]);
        }
      }
    }
    if (props.inline) form.querySelector<HTMLElement>('input:enabled:not([readonly],[type=hidden]),textarea:enabled')?.focus();
    return () => { disposed = true; retry = []; };
  });
  function captureField(target: EventTarget | null) {
    if (target instanceof HTMLInputElement) {
      if (!target.name || target.type === 'file' || target.type === 'password' || target.type === 'hidden') return;
      const val = target.type === 'checkbox' ? target.checked : target.value;
      formDraft.set(prev => ({ ...prev, [target.name]: val }));
    } else if (target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) {
      if (!target.name) return;
      formDraft.set(prev => ({ ...prev, [target.name]: target.value }));
    }
  }
  const valid = () => !disposed && !!owner && owner === props.ctx.user?.id
    && props.ctx.capabilities?.profile === 'personal';
  function cancel() {
    formDraft.clear();
    props.cancel?.();
  }
  async function send(data?: FormData) {
    if (disposed || inFlight || !props.ctx.online || props.disabled) return;
    if (data && retry.length) return;
    if (data) owner = props.ctx.user?.id || '';
    if (!valid()) return;
    const savedKey = draftKey();
    const savedOwner = owner;
    inFlight = true;
    props.onLock?.(true);
    setBusy(true);
    setError('');
    let result: T;
    let complete = false;
    try {
      if (data) {
        const request = await props.prepare(data);
        if (!valid()) return;
        retry = (Array.isArray(request) ? request : [request]).map(freeze);
      }
      while (retry.length) {
        const next = retry[0]!;
        result = await api<T>(next.path, {
          ...next.init,headers:{...next.init.headers,'X-AoiTalk-Personal-Owner':owner},
        });
        if (!valid()) return;
        if (result == null || (retry.length === 1 && props.verify && !props.verify(result)))
          throw new ApiError(502, '応答の内容を確認できません。');
        retry.shift();
      }
      complete = true;
      deleteDraft('memory', savedOwner, savedKey);
    } catch (reason) {
      if (!valid()) return;
      const ambiguous = !(reason instanceof ApiError) || !reason.status || reason.status === 408 || reason.status >= 500;
      if (retry.length && !retry[0]?.preview && ambiguous) {
        setPending(true);
        setError('保存結果が未確認です。同じ内容と操作IDで照合してください。');
      } else {
        retry = [];
        setPending(false);
        setError(reason instanceof ApiError && reason.status === 403
          ? '本人のセッションで再度ログインしてください。'
          : reason instanceof ApiError && reason.status === 409
            ? '内容が変わりました。最新の記録を確認してください。' : message(reason));
      }
    } finally {
      inFlight = false;
      if (valid()) {
        setBusy(false);
        props.onLock?.(retry.length > 0);
      }
    }
    if (complete && valid()) {
      formDraft.clear();
      setPending(false);
      props.done(result!);
    }
  }
  return <form class={s.form} ref={el => { form = el; }}
    onInput={e => captureField(e.target)}
    onChange={e => captureField(e.target)}
    onKeyDown={e => {
      if (!props.inline || !props.cancel || e.key !== 'Escape' || e.isComposing || e.keyCode === 229 || e.defaultPrevented) return;
      e.preventDefault();
      e.stopPropagation();
      cancel();
    }}
    onSubmit={e => {
      e.preventDefault();
      if (props.confirm && !window.confirm(props.confirm)) return;
      void send(new FormData(form));
    }}>
    <DraftNotice resumed={formDraft.resumed()} disabled={busy() || pending()} onDiscard={() => { formDraft.discard(); form?.reset(); setError(''); }} />
    <fieldset class={s.fields} disabled={busy() || pending() || !!(props.inline && props.disabled)}>
      {props.children}
      <div class={s.row}>
        <button type="submit" class={props.secondary ? 'outline' : 'primary'}
          disabled={props.disabled || !props.ctx.online || busy() || pending()}>
          {busy() ? '送信中…' : props.label}
        </button>
        <Show when={props.cancel}><button type="button" onClick={cancel}>{props.inline ? 'キャンセル' : '戻る'}</button></Show>
      </div>
    </fieldset>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={pending()}>
      <div class={s.row}>
        <button class="outline" type="button" disabled={busy() || !props.ctx.online} onClick={() => void send()}>同じ操作を照合</button>
        <Show when={props.cancel}><button type="button" onClick={cancel}>閉じる</button></Show>
      </div>
    </Show>
  </form>;
}
