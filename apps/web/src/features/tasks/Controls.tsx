import { showDropdown, showModal } from '../../shell/layers';
import { createEffect, createSignal, createUniqueId, For, onSettled, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { useGuard, type Load } from './data';
import { field, statusLabel, type Project, type Space, type Workspace } from './model';
import type { ComboOption } from '../../shell/ComboBox';
import s from './tasks.module.css';

export function FetchState(props: { query: Load<unknown> }) {
  return <>
    <Show when={props.query.busy()}><p role="status" class={s.notice}>読み込み中…</p></Show>
    <Show when={props.query.error()}>
      <div role="alert" class={s.notice}>{props.query.error()}
        <button class="outline" type="button" onClick={() => props.query.reload()}>再試行</button>
      </div>
    </Show>
  </>;
}

export function Status(props: { value: string }) {
  return <span class={s.status} data-state={props.value}>{statusLabel(props.value)}</span>;
}

export function Options(props: { labels: Record<string, string>; selected?: string }) {
  return <For each={Object.entries(props.labels)}>{([value, label]) =>
    <option value={value} selected={props.selected === value}>{label}</option>
  }</For>;
}

export function Search(props: { label: string; value: string; onSearch: (q: string) => void }) {
  return <form class={s.search} role="search" onSubmit={e => {
    e.preventDefault();
    props.onSearch(field(new FormData(e.currentTarget), 'q'));
  }}>
    <input type="search" name="q" aria-label={props.label} placeholder={props.label}
      value={props.value} maxlength={200} onInput={e => {
        if (!e.currentTarget.value && props.value) props.onSearch('');
      }} />
    <button type="submit" class="outline">検索</button>
  </form>;
}

/** Spaces and projects of others, open for reading. One's own are chosen in the shared header. */
export function referenceOptions(names:ReadonlyMap<string,string>, spaces:Space[], projects:Project[], selected=''):ComboOption[] {
  // 完了済み・削除済みプロジェクトは出さない。ただし現在選択中の
  // スコープだけはラベルと選択表示が壊れないよう「（完了）」付きで残す。
  const shown=projects.filter(project=>(!project.is_completed && !project.deleted_at) || 'browse:project:'+project.id===selected);
  return [
    // 表示できるプロジェクトが無いスペースは出さない（選択中のスペースは残す）。
    ...spaces.filter(space=>shown.some(project=>project.space_id===space.id) || selected==='browse:space:'+space.id)
      .map((space):ComboOption=>({value:'browse:space:'+space.id,label:space.name,icon:'apps',group:'スペース · 読み取り専用'})),
    ...shown.map((project):ComboOption=>({
      value:'browse:project:'+project.id,label:project.name+(project.is_completed?'（完了）':''),icon:'projects',
      group:'プロジェクト · 読み取り専用',
      detail:project.space_id ? names.get(project.space_id) ?? 'スペース名未取得' : 'スペースなし',
    })),
  ];
}

export function FormDialog(props: {
  ctx: Workspace;
  anchor?: HTMLElement;
  inline?: boolean | undefined;
  hideHeading?: boolean;
  title: string;
  submit: string;
  busy: boolean;
  error: string;
  disabled?: boolean;
  danger?: boolean;
  onDirtyChange?: ((dirty: boolean) => void) | undefined;
  onBusyChange?: ((busy: boolean) => void) | undefined;
  confirmDiscard?: boolean;
  close: () => void;
  save: (data: FormData, committed: () => void) => void;
  children: JSX.Element;
}) {
  let dialog!: HTMLDialogElement;
  let form!: HTMLFormElement;
  const [changed, setChanged] = createSignal(false);
  const [committed, setCommitted] = createSignal(false);
  const label = createUniqueId();
  const dirty = () => !committed() && changed();
  const allow = () => committed() || (!props.busy && (!changed() || props.confirmDiscard === false ||
    window.confirm('入力中の内容を破棄して閉じますか？')));
  const cancel = () => { if (allow()) props.close(); };
  createEffect(dirty, value => { props.onDirtyChange?.(value); });
  createEffect(() => props.busy, value => { props.onBusyChange?.(value); });
  onSettled(() => () => {
    props.onDirtyChange?.(false);
    props.onBusyChange?.(false);
  });
  useGuard(
    () => props.ctx,
    () => props.onDirtyChange ? !props.busy : allow(),
    () => props.onDirtyChange ? props.busy : (!committed() && (changed() || props.busy)),
  );
  onSettled(() => {
    if (props.inline) {
      const previous = document.activeElement;
      form.querySelector<HTMLElement>('input:not([type=hidden]):enabled,select:enabled,textarea:enabled')?.focus({preventScroll:true});
      form.scrollIntoView?.({block:'nearest'});
      return () => {
        if (previous instanceof HTMLElement && previous.isConnected) previous.focus({preventScroll:true});
      };
    }
    if(props.anchor) return showDropdown(dialog,props.anchor,'right');
    showModal(dialog);
    return () => dialog.close?.();
  });
  const body = () => (
    <form ref={form} aria-labelledby={label} class={props.inline ? s.embedded : undefined}
      onKeyDown={event => {
        if (props.inline && event.key === 'Escape' && !(event.isComposing || event.keyCode === 229) && !event.defaultPrevented) {
          event.preventDefault(); event.stopPropagation(); cancel();
        }
      }} onInput={() => setChanged(true)} onChange={() => setChanged(true)} onSubmit={e => {
      e.preventDefault();
      if (!props.disabled && !props.busy && props.ctx.online)
        props.save(new FormData(e.currentTarget), () => setCommitted(true));
    }}>
      <div class={props.hideHeading ? s.srOnly : s.bar}><h2 id={label}>{props.title}</h2></div>
      <div class={s.fields}><fieldset disabled={props.busy} class={s.form}>{props.children}</fieldset></div>
      <Show when={props.error}><p role="alert" class={s.notice}>{props.error}</p></Show>
      <div class={s.foot}>
        <button type="button" class="outline" data-cancel-form disabled={props.busy} onClick={cancel}>キャンセル</button>
        <button type="submit" class={props.danger ? s.danger : 'primary'}
          disabled={props.busy || props.disabled || !props.ctx.online}>
          {props.busy ? '送信中…' : props.submit}
        </button>
      </div>
    </form>
  );
  return <Show when={props.inline} fallback={
    <dialog class={s.dialog} ref={el => { dialog = el; }} aria-labelledby={label}
      onCancel={event => { event.preventDefault(); cancel(); }}>
      {body()}
    </dialog>
  }>{body()}</Show>;
}
