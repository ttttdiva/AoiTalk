import { createEffect, createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { Status } from './Controls';
import { taskOperation, useGuard } from './data';
import type { ListActions } from './listActions';
import { ApiError, message } from '../../platform';
import { canonicalStatus, person, schedule, type Task, type TaskDetail, type Workspace } from './model';
import { AddRow, IconButton, SectionHeader } from './TaskParts';
import css from './TaskDetail.module.css';

type PendingSubtask = {
  id: number;
  title: string;
  commit: ReturnType<typeof taskOperation>;
  state: 'queued' | 'sending' | 'failed';
  error?: string | undefined;
  unconfirmed?: boolean | undefined;
};

function canToggleSubtask(child: Task, writable: boolean, online: boolean): boolean {
  if (!writable || !online) return false;
  if (child.has_recurrence || child.recurrence) return false;
  const eff = canonicalStatus(child.effective_status ?? child.status);
  if (eff === 'cancelled' || eff === 'waiting_next_occurrence' || canonicalStatus(child.status) === 'cancelled') return false;
  return true;
}

export function TaskSubtasks(props: {
  ctx: Workspace;
  task: TaskDetail;
  writable: boolean;
  disabled: boolean;
  actions: ListActions;
  reload: () => void;
  onOpenDetailedCreate: (button: HTMLButtonElement) => void;
  draftText: string;
  onDraftChange: (value: string) => void;
  onPendingChange?: ((hasPending: boolean) => void) | undefined;
  onSendingChange?: ((sending: boolean) => void) | undefined;
}) {
  const [composing, setComposing] = createSignal(false);
  const [adding, setAdding] = createSignal(false);
  const [sending, setSending] = createSignal(false);
  const [halted, setHalted] = createSignal(false);
  const [pending, setPending] = createSignal<PendingSubtask[]>([]);
  const [error, setError] = createSignal('');
  let queue: PendingSubtask[] = [];
  let nextPendingId = 0;
  let running = false;
  let disposed = false;
  let inputRef: HTMLInputElement | undefined;
  let addTriggerRef: HTMLButtonElement | undefined;

  function syncQueue() {
    setPending(queue.slice());
  }

  createEffect(() => pending().length > 0, hasPending => {
    if (!disposed) props.onPendingChange?.(hasPending);
  });
  createEffect(() => sending(), isSending => {
    if (!disposed) props.onSendingChange?.(isSending);
  });
  onSettled(() => () => {
    disposed = true;
    props.onPendingChange?.(false);
    props.onSendingChange?.(false);
  });
  useGuard(() => props.ctx, () => !sending(), sending);

  const subtasks = () => props.task.subtasks ?? [];
  const subtaskIds = createMemo(() => subtasks().map(t => t.id));
  const subtaskById = createMemo(() => new Map(subtasks().map(t => [t.id, t])));
  const closedCount = createMemo(() => subtasks().filter(t => canonicalStatus(t.effective_status ?? t.status) === 'closed').length);
  const totalCount = () => subtasks().length;
  const progressPct = () => totalCount() ? Math.round((closedCount() / totalCount()) * 100) : 0;
  const visiblePending = () => halted()
    ? pending()
    : pending().filter(item => item.state === 'failed');

  function openInline() {
    setAdding(true);
    onSettled(() => inputRef?.focus({ preventScroll: true }));
  }

  function closeInline() {
    if (sending()) return;
    setAdding(false);
    setError('');
    props.onDraftChange('');
    onSettled(() => {
      if (addTriggerRef?.isConnected) addTriggerRef.focus({ preventScroll: true });
    });
  }

  async function drainQueue() {
    if (running || disposed) return;
    running = true;
    setSending(true);
    let createdAny = false;
    try {
      while (!disposed) {
        const current = queue[0];
        if (!current) break;
        if (!props.writable || !props.ctx.online) {
          const msg = 'オフラインです。再接続後に操作してください。';
          setError(msg);
          queue = queue.map((item, idx) =>
            idx === 0 ? { ...item, state: 'failed', error: msg } : item);
          syncQueue();
          setHalted(true);
          break;
        }
        queue = queue.map(item =>
          item.id === current.id ? { ...item, state: 'sending', error: undefined } : item);
        syncQueue();
        try {
          await current.commit({
            action: 'create',
            payload: {
              project_id: props.task.project_id,
              parent_task_id: props.task.id,
              title: current.title,
              status: 'open',
              priority: 'medium',
            },
          });
        } catch (reason) {
          if (!disposed) {
            const unconfirmed = reason instanceof ApiError && reason.code === 'unconfirmed';
            const msg = reason instanceof ApiError && reason.code === 'task_cas_stale'
              ? 'このタスクは別の画面で更新されました。入力内容を控え、再読み込みしてください。'
              : message(reason);
            setError(msg);
            queue = queue.map(item =>
              item.id === current.id
                ? { ...item, state: 'failed', error: msg, unconfirmed }
                : item);
            syncQueue();
            setHalted(true);
          }
          break;
        }
        queue = queue.filter(item => item.id !== current.id);
        syncQueue();
        createdAny = true;
        if (!disposed && props.draftText.trim() === current.title) {
          props.onDraftChange('');
        }
        if (!disposed && queue.length === 0) {
          props.reload();
          createdAny = false;
        }
      }
      if (!disposed && createdAny) props.reload();
    } finally {
      running = false;
      if (!disposed) setSending(false);
    }
  }

  function createInline() {
    const title = props.draftText.trim();
    if (!title || !props.writable) return;
    if (!props.ctx.online) {
      setError('オフラインです。再接続後に操作してください。');
      return;
    }
    const item: PendingSubtask = {
      id: ++nextPendingId,
      title,
      commit: taskOperation(),
      state: 'queued',
    };
    queue = [...queue, item];
    syncQueue();
    if (props.draftText.trim() === title) {
      props.onDraftChange('');
    }
    if (!halted()) {
      setError('');
      void drainQueue();
    }
  }

  function retryPending(targetId: number) {
    if (running || disposed || !props.writable) return;
    if (!props.ctx.online) {
      setError('オフラインです。再接続後に操作してください。');
      return;
    }
    const target = queue.find(item => item.id === targetId);
    if (!target) return;
    const rest = queue.filter(item => item.id !== targetId);
    queue = [{ ...target, state: 'queued', error: undefined }, ...rest];
    syncQueue();
    setError('');
    setHalted(false);
    void drainQueue();
  }

  function cancelPending(targetId: number) {
    if (running && queue[0]?.id === targetId) return;
    queue = queue.filter(item => item.id !== targetId);
    syncQueue();
    if (!queue.some(item => item.state === 'failed')) {
      if (queue.length === 0) {
        setError('');
        setHalted(false);
        return;
      }
      if (!props.writable || !props.ctx.online) {
        setError('オフラインです。再接続後に操作してください。');
        setHalted(true);
        return;
      }
      setError('');
      setHalted(false);
      void drainQueue();
    }
  }

  const toggleDisabled = () => props.disabled || props.actions.locked();

  function toggleChild(child: Task) {
    if (toggleDisabled()) return;
    if (!canToggleSubtask(child, props.writable, props.ctx.online)) return;
    const isClosed = canonicalStatus(child.effective_status ?? child.status) === 'closed';
    props.actions.update([child], { status: isClosed ? 'open' : 'closed' });
  }

  return <section class={css.section} aria-label="サブタスク">
    <SectionHeader icon="subtasks" title="サブタスク"
      count={totalCount() ? `${closedCount()}/${totalCount()}` : undefined}
      extra={
        <Show when={totalCount() > 0}>
          <span class={css.progressTrack} aria-hidden="true">
            <span class={css.progressFill} style={{ width: `${progressPct()}%` }}/>
          </span>
        </Show>
      }/>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={totalCount() > 0} fallback={
      <Show when={!props.writable && visiblePending().length === 0}><p class={css.emptyHint}>なし</p></Show>
    }>
      <div class={css.subtaskList}>
        <For each={subtaskIds()}>{id => {
          const child = () => subtaskById().get(id);
          return <Show when={child()}>{row => {
            const eff = () => canonicalStatus(row().effective_status ?? row().status);
            const isClosed = () => eff() === 'closed';
            const toggleable = () => canToggleSubtask(row(), props.writable, props.ctx.online);
            const due = () => schedule(row());
            const people = () => row().assignees?.length ? row().assignees!.map(person).join('、') : '';
            const showStatus = () => eff() !== 'open' && eff() !== 'closed';
            return <div class={css.subtaskItem} data-closed={isClosed() ? 'true' : undefined}>
              <Show when={toggleable()} fallback={
                <span class={css.subtaskCheckStatic} data-checked={isClosed() ? 'true' : undefined} aria-hidden="true">
                  <span class={css.completeBox}><Show when={isClosed()}><Icon name="check"/></Show></span>
                </span>
              }>
                <button type="button" class={css.subtaskCheck} data-checked={isClosed() ? 'true' : undefined}
                  aria-disabled={toggleDisabled() ? 'true' : undefined}
                  aria-label={isClosed() ? `${row().title} をオープンに戻す` : `${row().title} を完了にする`}
                  title={isClosed() ? 'オープンに戻す' : '完了にする'}
                  onClick={() => toggleChild(row())}>
                  <span class={css.completeBox}><Show when={isClosed()}><Icon name="check"/></Show></span>
                </button>
              </Show>
              <button type="button" class={css.subtaskTitle}
                onClick={() => props.ctx.navigate('tasks', row().id, props.ctx.route.sub)}>
                {row().title}
              </button>
              <Show when={due() || people() || showStatus()}>
                <span class={css.subtaskMeta}>
                  <Show when={due()}><span>{due()}</span></Show>
                  <Show when={people()}><span>{people()}</span></Show>
                  <Show when={showStatus()}><Status value={row().effective_status ?? row().status}/></Show>
                </span>
              </Show>
            </div>;
          }}</Show>;
        }}</For>
      </div>
    </Show>
    <Show when={visiblePending().length > 0}>
      <div class={css.subtaskPendingList} aria-label="未保存のサブタスク">
        <For each={visiblePending()}>{item =>
          <div class={css.subtaskPendingItem} data-failed={item.state === 'failed' ? 'true' : undefined}>
            <span class={css.subtaskPendingTitle} title={item.title}>{item.title}</span>
            <span class={css.subtaskPendingStatus}>
              {item.state === 'failed' ? (item.unconfirmed ? '未確認' : '失敗') : '未送信'}
            </span>
            <div class={css.subtaskPendingActions}>
              <IconButton icon="reload" label={`${item.title} を再試行`} title="再試行"
                disabled={sending() || !props.writable}
                onClick={() => retryPending(item.id)}/>
              <IconButton icon="close" label={`${item.title} を取り消し`} title="取り消し"
                danger disabled={sending()}
                onClick={() => cancelPending(item.id)}/>
            </div>
          </div>
        }</For>
      </div>
    </Show>
    <Show when={props.writable}>
      <Show when={adding()} fallback={
        <AddRow ref={el => { addTriggerRef = el; }} label="サブタスクを追加"
          disabled={props.disabled} onClick={openInline}/>
      }>
        <div class={css.subtaskInlineForm}>
          <input ref={el => { inputRef = el; }} type="text" maxlength={255}
            aria-label="サブタスク名" placeholder="サブタスク名…"
            value={props.draftText}
            onInput={e => props.onDraftChange(e.currentTarget.value)}
            onCompositionStart={() => setComposing(true)}
            onCompositionEnd={e => { setComposing(false); props.onDraftChange(e.currentTarget.value); }}
            onKeyDown={e => {
              if (e.isComposing || composing() || e.keyCode === 229) return;
              if (e.key === 'Escape') {
                e.preventDefault();
                e.stopPropagation();
                closeInline();
              } else if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey && !e.altKey) {
                e.preventDefault();
                if (!e.repeat) createInline();
              }
            }}/>
          <IconButton icon="expand" label="詳しい画面でサブタスクを作成" title="詳しい画面で作成"
            disabled={sending() || props.disabled}
            onClick={e => props.onOpenDetailedCreate(e.currentTarget)}/>
          <button type="button" class={css.iconBtn} data-cancel-form
            aria-label="サブタスク入力を閉じる" title="閉じる（Esc）"
            disabled={sending()} onClick={closeInline}>
            <Icon name="close"/>
          </button>
        </div>
      </Show>
    </Show>
  </section>;
}
