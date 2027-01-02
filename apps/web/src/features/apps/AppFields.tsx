import { createEffect, createMemo, createSignal, onSettled, Show, untrack } from 'solid-js';
import { Choice } from '../../Choice';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { MessageBody } from '../chat/MessageBody';
import { createAutosave } from '../settings/autosave';
import type { App } from './AppPackage';
import styles from './apps.module.css';
import d from './AppDetail.module.css';

const base = '/api/apps';

export function canManage(app: App, screen: ScreenProps) {
  return app.permission === 'admin' &&
    (!screen.route.sub || app.owner_user_id === screen.user?.id || screen.user?.role === 'admin');
}

export function canDevelop(app: App) {
  return ['developer', 'maintainer', 'admin'].includes(app.permission ?? '');
}

export function canRelease(app: App) {
  return ['maintainer', 'admin'].includes(app.permission ?? '');
}

export function visibilityLabel(value?: string | null) {
  return value === 'public' ? '公開' : '非公開';
}

const visibilityOptions = [
  { value: 'private', label: '非公開' },
  { value: 'public', label: '公開' },
] as const;

async function patchApp(appId: string, projectId: string | undefined, body: Record<string, unknown>) {
  const path = base + '/' + encodeURIComponent(appId) + (projectId ? '?project_id=' + encodeURIComponent(projectId) : '');
  const result = await api<{ app: App }>(path, json('PATCH', body));
  if (!result.app?.id || result.app.id !== appId) {
    throw new ApiError(502, '保存内容を確認できませんでした。');
  }
  return result.app;
}

function useAppField(options: {
  screen: () => ScreenProps;
  value: () => string;
  clean: (text: string) => string;
  send: (text: string) => Promise<void>;
  whole?: boolean;
}) {
  const [draft, setDraft] = createSignal<string>();
  const [focused, setFocused] = createSignal(false);
  let typed: string | undefined;
  let baseValue = '';
  let sent: string | undefined = '';

  function type(text?: string) {
    typed = text;
    setDraft(text);
  }

  const save = createAutosave(async () => {
    const text = options.clean(typed ?? baseValue);
    if (text === sent) return;
    try {
      await options.send(text);
    } catch (reason) {
      if (!(reason instanceof ApiError) || !reason.status) sent = undefined;
      else if ([403, 409].includes(reason.status)) throw reason;
      throw new ApiError(400, message(reason));
    }
    sent = text;
  });

  createEffect(
    () => !focused() && ['', '✓'].includes(save.state()),
    settled => {
      if (settled) type();
    },
  );

  function edit(text: string) {
    type(text);
    if (!options.whole) save.change();
  }

  function commit() {
    if (options.whole && typed !== undefined && (options.clean(typed) !== sent || save.pending())) {
      save.change(true);
    } else {
      void save.flush();
    }
  }

  onSettled(() => {
    const unregister = options.screen().registerGuard(() => {
      commit();
      return !save.error() || window.confirm('保存できていない入力があります。破棄して移動しますか？');
    });
    return unregister;
  });

  return {
    text: () => draft() ?? options.value(),
    save,
    edit,
    focus() {
      if (typed === undefined) {
        baseValue = sent = untrack(options.value);
      }
      setFocused(true);
    },
    blur() {
      commit();
      setFocused(false);
    },
    composing: save.onCompositionStart,
    composed(text: string) {
      type(text);
      save.onCompositionEnd();
    },
    key(event: KeyboardEvent & { currentTarget: HTMLElement }, singleLine = false) {
      if (event.isComposing || event.keyCode === 229) return;
      if (singleLine && event.key === 'Enter') {
        event.preventDefault();
        event.currentTarget.blur();
        return;
      }
      if (event.key === 'Escape' && typed !== undefined && (typed !== baseValue || save.pending())) {
        event.preventDefault();
        event.stopPropagation();
        type(baseValue);
        save.reset();
        if (save.pending() || sent !== baseValue) save.change(true);
      }
    },
  };
}

function SaveNote(props: { field: ReturnType<typeof useAppField> }) {
  const state = () => props.field.save.state();
  const visible = () => !!props.field.save.error() || !!state();
  return (
    <Show when={visible()}>
      <span class={styles.saveNote}>
        <Show
          when={props.field.save.error()}
          fallback={
            <span role="status" class={styles.saveState}>
              {state() === '✓' ? '保存済み' : state()}
            </span>
          }
        >
          {error => (
            <span role="alert" class={styles.saveError}>
              {error()}{' '}
              <Show when={!props.field.save.blocked()}>
                <button type="button" class={styles.inlineLink} onClick={() => props.field.save.retry()}>
                  再試行
                </button>
              </Show>
            </span>
          )}
        </Show>
      </span>
    </Show>
  );
}

export function AppNameField(props: {
  app: App;
  screen: ScreenProps;
  editable: boolean;
  onSaved: () => void;
}) {
  const field = useAppField({
    screen: () => props.screen,
    value: () => props.app.name,
    clean: text => text.trim(),
    whole: true,
    async send(name) {
      if (!name) throw new ApiError(400, 'アプリ名を入力してください。');
      await patchApp(props.app.id, props.screen.route.sub, { name });
      props.onSaved();
    },
  });

  return (
    <Show
      when={props.editable && !props.app.archived_at}
      fallback={<h2 class={d.titleHeading} title={props.app.name}>{props.app.name}</h2>}
    >
      <div class={d.titleWrap}>
        <input
          type="text"
          class={d.titleInput}
          aria-label="アプリ名"
          maxlength={255}
          autocomplete="off"
          disabled={!props.screen.online}
          value={field.text()}
          onFocus={field.focus}
          onBlur={field.blur}
          onInput={e => field.edit(e.currentTarget.value)}
          onCompositionStart={field.composing}
          onCompositionEnd={e => field.composed(e.currentTarget.value)}
          onKeyDown={e => field.key(e, true)}
        />
        <SaveNote field={field} />
      </div>
    </Show>
  );
}

export function AppDescriptionField(props: {
  app: App;
  screen: ScreenProps;
  editable: boolean;
  onSaved: () => void;
}) {
  let textareaRef: HTMLTextAreaElement | undefined;
  const field = useAppField({
    screen: () => props.screen,
    value: () => props.app.description ?? '',
    clean: text => text,
    async send(description) {
      await patchApp(props.app.id, props.screen.route.sub, { description });
      props.onSaved();
    },
  });

  function syncHeight(el?: HTMLTextAreaElement) {
    if (!el) return;
    el.style.height = 'auto';
    if (el.scrollHeight > 0) el.style.height = `${el.scrollHeight}px`;
  }

  createEffect(
    () => field.text(),
    () => syncHeight(textareaRef),
  );

  return (
    <Show
      when={props.editable && !props.app.archived_at}
      fallback={
        <Show when={props.app.description?.trim()}>
          <div class={d.descRead}><MessageBody text={props.app.description ?? ''} /></div>
        </Show>
      }
    >
      <div class={d.descWrap}>
        <textarea
          ref={el => { textareaRef = el; syncHeight(el); }}
          class={d.descInput}
          aria-label="アプリの説明"
          rows={1}
          placeholder="説明を追加"
          disabled={!props.screen.online}
          value={field.text()}
          onFocus={field.focus}
          onBlur={field.blur}
          onInput={e => {
            field.edit(e.currentTarget.value);
            syncHeight(e.currentTarget);
          }}
          onCompositionStart={field.composing}
          onCompositionEnd={e => {
            field.composed(e.currentTarget.value);
            syncHeight(e.currentTarget);
          }}
          onKeyDown={e => field.key(e, false)}
        />
        <SaveNote field={field} />
      </div>
    </Show>
  );
}

export function AppVisibilityControl(props: {
  app: App;
  screen: ScreenProps;
  editable: boolean;
  onSaved: () => void;
}) {
  const [busy, setBusy] = createSignal(false);
  const [status, setStatus] = createSignal('');
  const [error, setError] = createSignal('');
  const [optimistic, setOptimistic] = createSignal<string>();
  const current = () => optimistic() ?? (props.app.visibility === 'public' ? 'public' : 'private');
  const serverVisibility = createMemo(() => props.app.visibility);
  createEffect(serverVisibility, () => setOptimistic(undefined));

  async function change(next: string) {
    if (busy() || !props.screen.online || next === current()) return;
    setBusy(true);
    setError('');
    setStatus('保存中');
    setOptimistic(next);
    try {
      await patchApp(props.app.id, props.screen.route.sub, { visibility: next });
      setStatus('保存済み');
      props.onSaved();
      setTimeout(() => setStatus(prev => (prev === '保存済み' ? '' : prev)), 2200);
    } catch (reason) {
      setOptimistic(undefined);
      setStatus('');
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div class={styles.visibilityWrap}>
      <Show
        when={props.editable && !props.app.archived_at}
        fallback={<span>{visibilityLabel(props.app.visibility)}</span>}
      >
        <Choice
          label="公開設定"
          class={styles.visibilityChoice}
          value={current()}
          options={visibilityOptions}
          disabled={busy() || !props.screen.online}
          onChange={value => void change(value)}
        />
      </Show>
      <Show when={status()}><span role="status" class={styles.saveState}>{status()}</span></Show>
      <Show when={error()}><span role="alert" class={styles.saveError}>{error()}</span></Show>
    </div>
  );
}
