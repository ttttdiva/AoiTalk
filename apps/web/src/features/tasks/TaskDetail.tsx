import { sendFile } from '../../upload';
import type { EditorView } from '@codemirror/view';
import { DescriptionEditor } from './DescriptionEditor';
import { ComboBox } from '../../shell/ComboBox';
import { Choice } from '../../Choice';
import { priorityOptions, projectOptions, statusOptions } from './taskChoices';
import { Icon, type IconName } from '../../Icon';
import { showAttributePicker } from './attributePicker';
import { stableId } from '../../stableId';
import { TagOptions, TaskTags, type TagTarget } from './TaskTags';
import { TaskCreateWindow } from './TaskCreate';
import { useExecutionRefresh } from './TaskExecution';
import { TaskChats } from './ProjectChats';
import { TaskAssignees } from './TaskAssignees';
import { showModal } from '../../shell/layers';
import { createEffect, createMemo, createSignal, For, lazy, onSettled, Show, untrack, type Component } from 'solid-js';
import { api, apiUrl, ApiError, autonomous, json, message } from '../../platform';
import { FetchState, Status } from './Controls';
import { type Load, useCommand, useGuard, useLoad, taskOperation, update } from './data';
import { MessageBody } from '../chat/MessageBody';
import { offerTaskDraft } from '../chat/handoff';
import { PointAction, taskRef } from '../work/side/resourcePoint';
import { commandChanges, titleCommands } from './commands';
import { createTaskCompletion } from './TaskCompletion';
import { useFeedback } from '../../shell/copyFeedback';
import { TaskCommand } from './TaskActions';
import { useListActions, type ListActions } from './listActions';
import {
  canonicalStatus, resourceColor, duration, pathId, person, priorities, reminderPresets as presets, schedule, singleAppointment, stamp, statusLabel, writable,
  type Occurrence, type Person, type Space, type Task, type Tag, type TaskDetail, type TaskDraft, type Workspace,
} from './model';
import { effectiveSchedule, useDateEditor, TaskDatePair, TaskDatePicker, type DateTarget } from './TaskDates';
import { CancelOccurrence, canCancelOccurrence } from './Occurrences';
import { Entries, EntryEditor, Timer } from './Time';
import { References, type Reference } from './References';
import { AddRow, AttachmentGrid, Avatar, formatBytes, IconButton, isImageFile, SectionHeader, type AttachmentRecord } from './TaskParts';
import { TaskSubtasks } from './TaskSubtasks';
import { TaskDependencies, type DependencyEdge } from './TaskDependencies';
import { TaskActivity } from './TaskActivity';
import { TaskComments } from './TaskComments';
import type { components } from '../../openapi';
import s from './tasks.module.css';
import css from './TaskDetail.module.css';

const loadStart = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined :
  () => import('./TaskChatStart');
const startTask = loadStart && lazy(loadStart);
type AddAppointment = Component<{ ctx: Workspace; task: TaskDetail }>;
const loadAppointment = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined :
  Object.values(import.meta.glob<{ default: AddAppointment }>('../personal-integrations/accounts/TaskCalendar.tsx'))[0];
const addAppointment = loadAppointment && lazy(loadAppointment);

type DetailProps = {
  ctx: Workspace;
  task: TaskDetail;
  reload: () => void;
  deleted: (task: Task, batch?: string) => void;
  close: () => void;
  refreshing?: boolean;
  showSchedule?: boolean | undefined;
  listActions?: ListActions;
  occurrence?: Occurrence | undefined;
  parentTitle?: string | undefined;
};
type Inline = { field: 'title' | 'description' | 'estimated_hours'; original: TaskDetail; value: string; initial: string };
type TabId = 'comments' | 'dependencies' | 'schedule' | 'time' | 'references' | 'activity';

type WindowProps = Omit<DetailProps, 'task'> & {
  id: string;
  request: Load<TaskDetail>;
  preview: Task | Occurrence | undefined;
};

function DetailFetchState(props: { query: Load<unknown>; label: string }) {
  const [slow, setSlow] = createSignal(false);
  createEffect(() => props.query.busy(), busy => {
    setSlow(false);
    if (!busy) return;
    const timer = window.setTimeout(() => setSlow(true), 400);
    return () => window.clearTimeout(timer);
  });
  return <Show when={props.query.error()} fallback={
    <Show when={slow() && props.query.busy()}><progress class={css.fetchProgress} aria-label={props.label}/></Show>
  }><FetchState query={props.query}/></Show>;
}

function PendingTask(props: WindowProps) {
  const task = () => props.preview && 'priority' in props.preview ? props.preview : undefined;
  return <div class={[css.scroll, css.preview]}>
    <header class={css.header}>
      <div class={css.breadcrumb}>{props.preview?.project_name}<span class={css.fill}/>
        <button type="button" class={css.close} aria-label="タスク詳細を閉じる" title="閉じる（Esc）" onClick={() => props.close()}>
          <Icon name="close"/>
        </button>
      </div>
      <h2 class={css.title}>{props.preview?.title || 'タスク詳細'}</h2>
    </header>
    <Show when={props.preview}>{row => <dl class={css.grid} aria-label="タスクの属性">
      <div><dt><Icon name="status"/>ステータス</dt><dd><Status value={task()?.effective_status ?? row().status}/></dd></div>
      <div><dt><Icon name="people"/>担当者</dt><dd>{task()?.assignees?.map(person).join('、')}</dd></div>
      <div><dt><Icon name="flag"/>優先度</dt><dd>{task() && priorities[task()!.priority]}</dd></div>
      <div><dt><Icon name="tag"/>タグ</dt><dd>
        <For each={row().tags}>{tag => <span class={s.tagChip} style={{ '--tag-color': resourceColor(tag.color) }}>#{tag.name}</span>}</For>
      </dd></div>
      <div><dt><Icon name="calendar"/>日時</dt><dd>{schedule(row())}</dd></div>
    </dl>}</Show>
    <Show when={task()?.description_excerpt}>{text => <section class={css.prose} aria-label="説明"><div class={css.description}><p>{text()}</p></div></section>}</Show>
    <DetailFetchState query={props.request} label="タスク詳細を取得中"/>
    <Show when={props.request.data() && !props.request.busy()}>
      <p role="alert">選択したタスクと取得した詳細が一致しません。</p>
    </Show>
  </div>;
}

// Keep the same top-layer dialog and focus return target through the first fetch.
// Only the verified panel can install editing, upload or shortcut handlers.
export function TaskWindow(props: WindowProps) {
  let dialog!: HTMLDialogElement;
  const active = () => props.request.data()?.id === props.id && (!props.preview || props.preview.project_id === props.request.data()?.project_id);
  onSettled(() => {
    const before = document.activeElement;
    showModal(dialog);
    dialog.tabIndex = -1;
    if (!props.showSchedule) dialog.focus({ preventScroll: true });
    return () => {
      dialog.close();
      if (before instanceof HTMLElement && before.isConnected && !document.querySelector('dialog[open]'))
        before.focus({ preventScroll: true });
    };
  });
  return <dialog ref={dialog} aria-label="タスク詳細" class={css.modal} aria-busy={props.request.busy() ? 'true' : 'false'}
    onCancel={e => { e.preventDefault(); if (!active()) props.close(); }}>
    <Show when={active()} fallback={<PendingTask {...props}/>}>
      <TaskPane {...props} dialog={dialog} refreshing={props.request.busy()} task={props.request.data()!}/>
    </Show>
  </dialog>;
}

function TaskPane(props: DetailProps & { dialog: HTMLDialogElement }) {
  let dialog!: HTMLDialogElement;
  let menu!: HTMLDetailsElement;
  let upload!: HTMLInputElement;
  const tabButtons = new Map<TabId, HTMLButtonElement>();
  const [dates, setDates] = createSignal<DateTarget>();
  const dateEditing = useDateEditor();
  const [cancelTarget, setCancelTarget] = createSignal<Occurrence>();
  const writableTask = () => writable(props.ctx, props.task.project_id);
  const [tagTarget, setTagTarget] = createSignal<TagTarget>();
  const tagSpaces = useLoad<{ spaces: Space[] }>(() => writableTask() && (props.task.tags?.length || props.ctx.projects.some(p => p.space_id)) ? '/api/spaces' : '');
  let tagButton!: HTMLButtonElement;
  const [tagRev, setTagRev] = createSignal(0);
  const canManageTags = () => !!writableTask() && !!tagSpaces.data()?.spaces?.some(sp =>
    sp.can_write && sp.id === props.ctx.projects.find(p => p.id === props.task.project_id)?.space_id);
  let reminderButton!: HTMLButtonElement;
  const [picker, setPicker] = createSignal<'assignees' | 'tags' | 'reminders'>();
  // Empty reminder_offsets means "follow my default" (30分前 unless changed
  // in settings); the label shows that effective timing, or なし when off.
  const notificationPrefs = useLoad<{ task_notification_minutes_before: number }>(() => '/api/users/me/notification-preferences');
  const defaultReminder = () => notificationPrefs.data()?.task_notification_minutes_before ?? 30;
  const reminderLabel = () => formatReminderLabel(props.task.notifications_enabled, props.task.reminder_offsets, defaultReminder());

  function Picker(options: { kind: string }) {
    let panel!: HTMLDivElement;
    const tags = () => options.kind === 'tags';
    onSettled(() => showAttributePicker(panel, tags() ? tagButton : reminderButton, () => setPicker()));
    return <div ref={panel} role="group" aria-label={tags() ? 'タグの選択' : 'リマインダーの設定'} class={css.picker}>
      <Show when={tags()} fallback={
        <ReminderPicker notificationsEnabled={props.task.notifications_enabled} reminderOffsets={props.task.reminder_offsets}
          defaultReminder={defaultReminder()} disabled={pending()} apply={patch}/>
      }>
        <AttributeList task={props.task} field="tags" disabled={pending()} apply={patch} createTag={createTag}
          revision={tagRev} manage={canManageTags() ? (tag, anchor) => setTagTarget({ task: props.task, tag, anchor }) : undefined}/>
      </Show>
    </div>;
  }

  const [slash, setSlash] = createSignal(false);
  const [dispatch, setDispatch] = createSignal(false);
  const [logging, setLogging] = createSignal(false);
  const initialTab: TabId = untrack(() => props.showSchedule) ? 'schedule' : 'comments';
  const [activeTab, setActiveTab] = createSignal<TabId>(initialTab);
  const [visitedTabs, setVisitedTabs] = createSignal<Set<TabId>>(new Set([initialTab]));
  const [dragging, setDragging] = createSignal(false);
  const [childDraft, setChildDraft] = createSignal<TaskDraft>();
  const [subtaskDraft, setSubtaskDraft] = createSignal('');
  const [subtaskPending, setSubtaskPending] = createSignal(false);
  const [subtaskSending, setSubtaskSending] = createSignal(false);
  const [depDirty, setDepDirty] = createSignal(false);
  const [depBusy, setDepBusy] = createSignal(false);
  const [refDirty, setRefDirty] = createSignal(false);
  const [refBusy, setRefBusy] = createSignal(false);
  const [timeEditDirty, setTimeEditDirty] = createSignal(false);
  const [timeEditBusy, setTimeEditBusy] = createSignal(false);
  const [timeLogDirty, setTimeLogDirty] = createSignal(false);
  const [timeLogBusy, setTimeLogBusy] = createSignal(false);
  const [draft, setDraft] = createSignal<Inline>();
  const completion = createTaskCompletion({
    ctx: () => props.ctx, project: () => props.task.project_id, selected: () => props.task.tags?.map(t => t.id) ?? [],
    accept: text => saveInline(false, text),
  });
  const [commentText, setCommentText] = createSignal('');
  const [filesError, setFilesError] = createSignal('');
  const [uploadPercent, setUploadPercent] = createSignal<number>();
  const progress = (_: number, percent: number) => setUploadPercent(percent);
  // The same complaint twice in a row is told twice.
  const [invalid, setInvalid] = createSignal('', { equals: false });

  const run = useCommand(() => props.ctx);
  const send = useCommand(() => props.ctx);
  const files = useCommand(() => props.ctx);
  const [statusChanged, setStatusChanged] = createSignal(false);
  const actions = useListActions(() => props.ctx, () => {
    setStatusChanged(false);
    props.reload();
  });
  const commit = taskOperation();
  const statusActions = () => props.listActions ?? actions;
  const undoActions = () => statusChanged() ? statusActions() : actions;
  const selectedOccurrence = createMemo<Occurrence | undefined>(() => {
    const base = props.occurrence;
    if (!base || base.source_kind === 'task') return undefined;
    const list = props.task.occurrences;
    if (!list) return base;
    const key = base.original_start_at ?? base.start_at;
    return list.find(o => o.id === base.id && o.source_kind !== 'recurrence_skip')
      ?? (key ? list.find(o => (o.original_start_at ?? o.start_at) === key && o.source_kind !== 'recurrence_skip') : undefined)
      ?? base;
  });
  const dateOccurrence = createMemo<Occurrence | undefined>(() => {
    const base = props.occurrence;
    if (!base) return undefined;
    if (base.source_kind === 'task') {
      return {
        ...base,
        start_at: props.task.start_at,
        end_at: props.task.end_at,
        all_day: props.task.all_day,
        status: props.task.status,
        task_updated_at: props.task.updated_at,
      };
    }
    return selectedOccurrence();
  });
  useFeedback(() => run.error() && { text: run.error(), alert: true });
  const displayedStatus = () => canonicalStatus(selectedOccurrence()?.status ?? statusActions().statusOf(props.task) ?? (props.task.recurrence?.current_occurrence_start_at
    ? props.task.effective_status || props.task.status : props.task.status));
  const blocked = () => !!props.refreshing || !writableTask() || !props.ctx.online || run.busy() || actions.locked() || !!props.listActions?.locked();
  const pending = () => !!draft() || blocked();
  const current = () => '/api/tasks/' + pathId(props.task.id);
  const localTask = () => !props.task.id.startsWith('remote:') && !props.task.project_id.startsWith('remote:');

  const canAsk = () => !!props.ctx.work && writableTask() && localTask() && autonomous(props.ctx.capabilities) &&
    !['done', 'closed', 'completed', 'cancelled'].includes(props.task.status);
  const attachments = useLoad<AttachmentRecord[]>(() => current() + '/attachments', async (url, signal) => {
    const rows = await api<AttachmentRecord[]>(url, { signal });
    if (!Array.isArray(rows)) throw new ApiError(502, '添付一覧を読み取れません。');
    return rows.filter(row => row.task_id === props.task.id && !!row.id);
  });
  const depLinks = useLoad<DependencyEdge[]>(() => localTask() ? '/api/task-dependencies?task_id=' + pathId(props.task.id) : '');
  const refLinks = useLoad<Reference[]>(() => current() + '/references');

  const occurrences = createMemo(() => {
    const single = !props.task.recurrence_rule && singleAppointment(props.task);
    return single ? [single] : (props.task.occurrences ?? []).filter(o => o.source_kind !== 'recurrence_skip');
  });
  const otherOccurrences = createMemo(() => occurrences().filter(row => row.id !== selectedOccurrence()?.id));
  const day = () => {
    const value = selectedOccurrence() ?? effectiveSchedule(props.task);
    return (value.start_at || value.end_at)?.slice(0, 10);
  };
  const elapsed = createMemo(() => (props.task.time_entries ?? []).reduce((sum, row) => sum + (row.duration_seconds ?? 0), 0));
  const parentLabel = () => props.task.parent_task_title || props.parentTitle || '親タスク';

  const tabMeta: Record<TabId, { label: string; icon: IconName }> = {
    comments: { label: 'コメント', icon: 'conversations' },
    dependencies: { label: '依存関係', icon: 'dependency' },
    schedule: { label: '予定', icon: 'calendar' },
    time: { label: '作業記録', icon: 'time' },
    references: { label: '参照', icon: 'link' },
    activity: { label: '変更履歴', icon: 'history' },
  };
  const tabIds = createMemo<TabId[]>(() => localTask()
    ? ['comments', 'dependencies', 'schedule', 'time', 'references', 'activity']
    : ['comments', 'schedule', 'time', 'references', 'activity']);
  function tabCount(id: TabId): number {
    if (id === 'comments') return props.task.comments?.length ?? 0;
    if (id === 'dependencies') return depLinks.data()?.length ?? 0;
    if (id === 'schedule') return otherOccurrences().length;
    if (id === 'time') return props.task.time_entries?.length ?? 0;
    if (id === 'references') return refLinks.data()?.length ?? 0;
    return 0;
  }

  function selectTab(id: TabId, focusTab = false) {
    setActiveTab(id);
    setVisitedTabs(prev => prev.has(id) ? prev : new Set([...prev, id]));
    if (focusTab) {
      onSettled(() => {
        const el = tabButtons.get(id);
        el?.focus({ preventScroll: true });
        el?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
      });
    }
  }

  function handleTabKey(event: KeyboardEvent, index: number) {
    const list = tabIds();
    if (!list.length) return;
    let nextIndex: number | undefined;
    if (event.key === 'ArrowRight') nextIndex = (index + 1) % list.length;
    else if (event.key === 'ArrowLeft') nextIndex = (index - 1 + list.length) % list.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = list.length - 1;
    if (nextIndex === undefined) return;
    event.preventDefault();
    const target = list[nextIndex]!;
    selectTab(target, true);
  }

  const textFields = (field?: Inline['field']): field is 'title' | 'description' => field === 'title' || field === 'description';
  useFeedback(() => textFields(draft()?.field) && invalid() && { text: invalid(), alert: true });
  const [editGeometry, setEditGeometry] = createSignal('');
  const [savedText, setSavedText] = createSignal<{ before: string; task: TaskDetail }>();
  const visibleTask = () => {
    const saved = savedText();
    const live = props.task;
    return saved?.task.id === live.id && (live.updated_at === saved.before || live.updated_at === saved.task.updated_at ||
      Date.parse(live.updated_at) < Date.parse(saved.task.updated_at))
      ? { ...live, updated_at: saved.task.updated_at, title: saved.task.title, description: saved.task.description } : live;
  };
  type TextEnd = 'stay' | 'leave' | 'close' | Inline['field'];
  let textEnd: TextEnd = 'stay';
  // Clicking into the body can precede the title's save receipt. Preserve
  // those keystrokes and use the returned version for the next write.
  const [queuedDescription, setQueuedDescription] = createSignal<string>();
  let textTimer: number | undefined;
  let composingText = false;
  let queuedText = false;
  const [unconfirmedText, setUnconfirmedText] = createSignal(false);
  let replayText: { item: Inline; value: string } | undefined;
  const textValue = (item: Inline) => item.field === 'title' ? item.value.trim() : item.value;
  const textInputAllowed = () => writableTask() && props.ctx.online;
  const textEditDisabled = () => !textInputAllowed() || (!textFields(draft()?.field) && pending());
  function clearTextTimer() {
    if (textTimer !== undefined) window.clearTimeout(textTimer);
    textTimer = undefined;
  }
  onSettled(() => clearTextTimer);
  function scheduleText() {
    queuedText = true;
    clearTextTimer();
    if (!composingText) textTimer = window.setTimeout(() => { textTimer = undefined; void flushText(); }, 600);
  }
  createEffect(() => blocked() || files.busy(), busy => {
    if (!busy && queuedText && textTimer === undefined) scheduleText();
  });
  function endText(original = visibleTask()) {
    const next = textEnd;
    if (next === 'stay') return;
    textEnd = 'stay';
    finishInline();
    if (queuedDescription() !== undefined) {
      openInline('description', original);
      if (next === 'close' || next === 'leave') onSettled(() => void flushText(next));
    } else if (next === 'close') onSettled(() => finishClose());
    else if (next !== 'leave') openInline(next, original);
  }
  async function flushText(end: TextEnd = 'stay') {
    const editing = draft();
    if (!editing || !textFields(editing.field)) return;
    if (end !== 'stay') textEnd = end;
    clearTextTimer();
    if (composingText || blocked() || files.busy()) { queuedText = true; return; }
    queuedText = false;
    if (editing.field === 'title' && !textValue(editing)) {
      setInvalid('タイトルを入力してください。');
      return;
    }
    // Autocomplete remains an explicit command. Do not dispatch slash
    // commands while the user pauses part-way through typing a title.
    if (!replayText && editing.field === 'title' && titleCommands(textValue(editing))) {
      if (textEnd !== 'stay') {
        const next = textEnd;
        textEnd = 'stay';
        saveInline(next === 'close', undefined, next === 'description');
      }
      return;
    }
    const attempt = replayText ?? { item: editing, value: textValue(editing) };
    const { item, value } = attempt;
    if (value === item.initial && !replayText) { endText(); return; }
    setInvalid('');
    await run.createRequest(async () => {
      try {
        const result = await commit(update(item.original, { [item.field]: value }));
        replayText = undefined;
        setUnconfirmedText(false);
        if (result.id !== item.original.id) throw new ApiError(502, '保存先を確認できません。');
        return result;
      } catch (error) {
        // Recover the exact pending operation before the newer draft. Never
        // send the newer content with the older request's receipt key.
        if (error instanceof ApiError && error.code === 'unconfirmed') { replayText = attempt; setUnconfirmedText(true); }
        else { replayText = undefined; setUnconfirmedText(false); }
        throw error;
      }
    }, result => {
      const latest = draft();
      if (!latest || latest.original.id !== item.original.id || latest.field !== item.field) return;
      const saved = { ...item.original, [item.field]: value, updated_at: result.updated_at ?? item.original.updated_at };
      const previous = savedText();
      setSavedText({
        before: previous?.task.id === saved.id && props.task.updated_at === previous.before
          ? previous.before : item.original.updated_at, task: saved,
      });
      setDraft({ ...latest, initial: value, original: saved });
      if (result.updated_at && textValue(latest) !== value) {
        if (textEnd === 'stay') scheduleText();
        else void flushText();
      } else if (textValue(latest) === value) endText(saved);
      props.reload();
    });
  }
  function writeText(value: string) {
    const item = draft();
    if (!item || !textFields(item.field)) return;
    write(item.field === 'title' && !composingText ? value.replace(/[\r\n]+/g, ' ') : value);
    setInvalid('');
    scheduleText();
  }
  function startTextComposition() { composingText = true; clearTextTimer(); }
  function finishTextComposition(value: string) {
    composingText = false;
    writeText(value);
    if (textEnd !== 'stay') void flushText();
  }
  function leaveText(event: FocusEvent) {
    if (!dialog.isConnected || composingText) return;
    const next = event.relatedTarget;
    if (!(next instanceof HTMLElement) || !dialog.contains(next) ||
      next.closest('[data-close-detail],[data-edit-field],[data-inline-edit]')) return;
    void flushText('leave');
  }
  function textKey(event: KeyboardEvent) {
    if (event.isComposing || composingText || event.keyCode === 229 || event.defaultPrevented) return;
    if (event.key === 'Escape' && !draft()) return;
    if (event.key === 'Escape' ||
      (event.key === 'Enter' && (event.target instanceof HTMLTextAreaElement || event.ctrlKey || event.metaKey)) ||
      ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's')) {
      event.preventDefault();
      event.stopPropagation();
      if (!event.repeat) void flushText('leave');
    }
  }

  const anyBusy = () => run.busy() || send.busy() || files.busy() || actions.busy() || statusActions().busy() ||
    subtaskSending() || depBusy() || refBusy() || timeEditBusy() || timeLogBusy();
  const unsaved = () => {
    const item = draft();
    return queuedDescription() !== undefined || !!commentText().trim() || !!subtaskDraft().trim() ||
      subtaskPending() || unconfirmedText() || depDirty() || refDirty() || timeEditDirty() || timeLogDirty() ||
      (!!item && textValue(item) !== item.initial);
  };
  let confirmedClose = false;
  useGuard(
    () => props.ctx,
    () => confirmedClose || !unsaved() || window.confirm('入力中の変更を破棄して閉じますか？'),
    () => !confirmedClose && unsaved(),
  );
  onSettled(() => {
    dialog = props.dialog;
    const controller = new AbortController();
    const { signal } = controller;
    dialog.addEventListener('cancel', closeStepwise, { signal });
    dialog.addEventListener('keydown', handleShortcut, { signal });
    dialog.addEventListener('dragover', event => {
      if (!event.dataTransfer?.types.includes('Files')) return;
      event.preventDefault();
      if (!blocked() && !files.busy()) setDragging(true);
    }, { signal });
    dialog.addEventListener('dragleave', event => {
      if (!dialog.contains(event.relatedTarget as Node | null)) setDragging(false);
    }, { signal });
    dialog.addEventListener('drop', event => {
      if (!event.dataTransfer?.files.length) return;
      event.preventDefault();
      setDragging(false);
      uploadFiles(event.dataTransfer.files);
    }, { signal });
    if (props.showSchedule) {
      selectTab('schedule', true);
    } else if (dialog.open && !dialog.contains(document.activeElement)) {
      dialog.focus({ preventScroll: true });
    }
    window.addEventListener('keydown', taskShortcut);
    return () => {
      window.removeEventListener('keydown', taskShortcut);
      controller.abort();
    };
  });
  function prepareAgent() {
    menu.open = false;
    if (pending() || !autonomous(props.ctx.capabilities)) return;
    void run.createRequest(() => api(current() + '/agent-triage', { method: 'POST' }), props.reload);
  }
  function duplicate() {
    menu.open = false;
    if (!pending()) actions.insert([props.task], false);
  }
  function taskShortcut(event: KeyboardEvent) {
    if (!dialog.open || childDraft() || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
      event.shiftKey || event.repeat || !writableTask() || menu.open || dates() || slash()) return;
    const target = event.target;
    if (target instanceof Element && (target.closest('input,textarea,select,[contenteditable],dialog dialog') ||
      (target !== document.body && !dialog.contains(target)))) return;
    const key = event.key.toLowerCase();
    if (key === 's' && event.altKey && !event.ctrlKey && !event.metaKey) {
      event.preventDefault();
      if (!pending()) dialog.querySelector<HTMLButtonElement>('[data-task-timer]:enabled')?.click();
    } else if (key === 'z' && !event.altKey && (event.ctrlKey || event.metaKey) &&
      undoActions().undoCount() && !pending()) {
      event.preventDefault();
      undoActions().undo();
    }
  }
  function handleShortcut(event: KeyboardEvent) {
    if (childDraft() || event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.altKey || event.metaKey || event.ctrlKey ||
      event.target instanceof Element && event.target.closest('input,textarea,select,[contenteditable],dialog dialog')) return;
    const key = event.key.toLowerCase();
    if (menu.open) {
      const items = [...menu.querySelectorAll<HTMLButtonElement>('button:enabled')];
      const cursor = items.findIndex(row => row === document.activeElement);
      if (key === 'arrowdown' || key === 'arrowup') {
        event.preventDefault();
        const next = key === 'arrowdown' ? cursor + 1 : cursor < 0 ? items.length - 1 : cursor - 1;
        items[(next + items.length) % items.length]?.focus();
        return;
      }
      if (!['a', 'c', 'd'].includes(key) || pending()) return;
      event.preventDefault();
      if (event.repeat) return;
      if (key === 'a') prepareAgent();
      if (key === 'c') duplicate();
      if (key === 'd') remove();
    } else if (key === '/' && !pending()) {
      event.preventDefault();
      if (!event.repeat) setSlash(true);
    }
  }
  function finishClose() {
    if (anyBusy()) return;
    if (unsaved()) {
      if (!window.confirm('入力中の変更を破棄して閉じますか？')) return;
      confirmedClose = true;
      try {
        props.close();
      } finally {
        confirmedClose = false;
      }
      return;
    }
    props.close();
  }
  function closeStepwise() {
    const cancelButtons = [...dialog.querySelectorAll<HTMLButtonElement>('[data-cancel-form]')];
    const visibleCancel = cancelButtons.find(btn => !btn.closest('[hidden]') && !btn.closest('details:not([open])'));
    if (visibleCancel) { visibleCancel.click(); return; }
    const hiddenCancel = cancelButtons.find(btn => !btn.closest('details:not([open])'));
    if (hiddenCancel) {
      const panel = hiddenCancel.closest<HTMLElement>('[role="tabpanel"][id^="task-panel-"]');
      const tabId = panel?.id.slice('task-panel-'.length) as TabId | undefined;
      if (tabId && tabId in tabMeta) {
        selectTab(tabId);
        onSettled(() => { if (hiddenCancel.isConnected) hiddenCancel.click(); });
        return;
      }
      hiddenCancel.click();
      return;
    }
    if (menu.open) { menu.open = false; menu.querySelector('summary')?.focus(); return; }
    if (textFields(draft()?.field)) { void flushText('close'); return; }
    if (draft() && unsaved() && !run.error()) { saveInline(true); return; }
    if (picker()) { setPicker(undefined); return; }
    finishClose();
  }
  function closeDirectly() {
    const item = draft();
    if (item && textFields(item.field) && (textValue(item) !== item.initial || unconfirmedText())) {
      void flushText('close');
      return;
    }
    if (item && textValue(item) !== item.initial && !run.error()) {
      saveInline(true);
      return;
    }
    finishClose();
  }
  function begin(field: Inline['field']) {
    const editing = draft();
    if (editing?.field === field) return;
    if (textFields(editing?.field) && textFields(field) && textInputAllowed()) {
      void flushText(field);
      return;
    }
    if (pending()) return;
    openInline(field, visibleTask());
  }
  function openInline(field: Inline['field'], task: TaskDetail) {
    const value = String(task[field] ?? '');
    setInvalid('');
    setEditGeometry(value);
    const queued = field === 'description' ? queuedDescription() : undefined;
    setDraft({ field, original: task, initial: value, value: queued ?? value });
    if (queued !== undefined) {
      setQueuedDescription(undefined);
      scheduleText();
    }
    onSettled(() => {
      if (field === 'description') {
        const body = dialog.querySelector<HTMLElement>('[data-edit-field="description"]');
        if (body && document.activeElement !== body) body.focus({ preventScroll: true });
        return;
      }
      const control = dialog.querySelector<HTMLInputElement | HTMLTextAreaElement>('[data-inline-edit]');
      control?.focus({ preventScroll: true });
      if (field === 'title') control?.setSelectionRange(value.length, value.length);
      else control?.select();
    });
  }
  function cancelInline() {
    if (run.busy() || files.busy()) return;
    finishInline();
  }
  function finishInline() {
    const field = draft()?.field;
    clearTextTimer(); queuedText = false;
    completion.close();
    setDraft(undefined);
    setInvalid('');
    onSettled(() => {
      if (field && (!document.activeElement || document.activeElement === document.body || document.activeElement === dialog))
        dialog.querySelector<HTMLElement>('[data-edit-field="' + field + '"]')?.focus({ preventScroll: true });
    });
  }
  const destinations = createMemo(() => props.ctx.projects.filter(p => p.id !== props.task.project_id &&
    !p.is_completed && p.is_participating !== false && writable(props.ctx, p.id)));
  const projects = createMemo(() => projectOptions([props.ctx.projects.find(p => p.id === props.task.project_id) ??
    { id: props.task.project_id, name: props.task.project_name }, ...destinations()], tagSpaces.data()?.spaces));
  function moveProject(id: string) {
    const next = projects().find(p => p.value === id);
    if (pending() || !next || id === props.task.project_id || !writable(props.ctx, id)) return;
    if (window.confirm('「' + props.task.title + '」を「' + next.label + '」へ移動しますか？')) {
      actions.insert([props.task], true, undefined, id);
    }
  }
  function focusDescription(original: TaskDetail) {
    openInline('description', original);
  }
  function saveInline(closeAfter = false, selected?: string, toDescription = false) {
    const item = draft();
    if (!item || blocked() || files.busy() || (textFields(item.field) && replayText)) return;
    if (textFields(item.field)) { clearTextTimer(); queuedText = false; }
    const value = item.field === 'description' ? item.value : (selected ?? item.value).trim();
    if (value === item.initial) {
      if (toDescription) focusDescription(item.original);
      else cancelInline();
      if (closeAfter) onSettled(() => finishClose());
      return;
    }
    if (item.field === 'title' && !value) { setInvalid('タイトルを入力してください。'); return; }
    if (item.field === 'estimated_hours' && value && (!Number.isFinite(Number(value)) || Number(value) < 0)) {
      setInvalid('見積工数には0以上の時間を入力してください。'); return;
    }
    const next = item.field === 'estimated_hours' ? (value ? Number(value) : null) : value;
    setInvalid('');
    completion.close();
    const suffix = item.field === 'title' ? titleCommands(value) : undefined;
    const changes: Record<string, unknown> = { [item.field]: next };
    void run.createRequest(async () => {
      if (suffix) {
        const tags = /(?:^|\s)\/t\s/i.test(suffix.commands) ?
          await api<Tag[]>('/api/projects/' + pathId(item.original.project_id) + '/tags') : [];
        const parsed = await commandChanges(suffix.commands, item.original, props.ctx, tags);
        if ('status' in parsed && (item.original.recurrence || item.original.recurrence_rule || selectedOccurrence()))
          throw new ApiError(400, '繰り返しの状態はステータス欄で変更してください。');
        Object.assign(changes, parsed, { title: suffix.title || item.original.title });
      }
      return commit(update(item.original, changes));
    }, result => {
      if ((toDescription || selected && suffix) && result.updated_at && !changes.project_id) {
        const title = String(changes.title);
        const original = { ...item.original, ...changes, title, updated_at: result.updated_at };
        if (toDescription) focusDescription(original);
        else {
          setDraft({ field: 'title', initial: title, value: title, original });
          onSettled(() => {
            const field = dialog.querySelector<HTMLInputElement>('[data-inline-edit]');
            field?.focus({ preventScroll: true });
            field?.setSelectionRange(title.length, title.length);
          });
        }
      } else finishInline();
      props.reload();
      if (closeAfter) onSettled(() => finishClose());
    });
  }
  function write(value: string) {
    setDraft(previous => previous ? { ...previous, value } : undefined);
  }
  function leaveField(event: FocusEvent) {
    if (draft()?.field !== 'estimated_hours' || !dialog.isConnected || run.error()) return;
    if (event.relatedTarget instanceof Element && event.relatedTarget.closest('[data-close-detail]')) return;
    saveInline();
  }
  function editorKey(event: KeyboardEvent) {
    if (event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      cancelInline();
    } else if ((event.key === 'Enter' && (draft()?.field !== 'description' || event.ctrlKey || event.metaKey)) ||
      ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's')) {
      event.preventDefault();
      if (!event.repeat) saveInline();
    }
  }
  function patch(changes: Record<string, unknown>) {
    if (pending()) return;
    const original = props.task;
    void run.createRequest(() => commit(update(original, changes)), props.reload);
  }
  function changeStatus(value: string) {
    if (pending()) return;
    const children = value === 'closed' && !selectedOccurrence() && !props.task.recurrence && !props.task.recurrence_rule &&
      props.task.subtasks?.filter(t => !['closed', 'cancelled'].includes(t.status));
    if (children && children.length && !window.confirm('未完了のサブタスク' + children.length + '件も一緒に完了しますか？')) return;
    setStatusChanged(true);
    statusActions().update([props.task], { status: value, ...(children && children.length && { close_incomplete_subtasks: true }) }, selectedOccurrence());
  }
  function createTag(name: string, refresh: () => void, done: () => void) {
    if (pending()) return;
    const original = props.task;
    const path = '/api/projects/' + pathId(original.project_id) + '/tags';
    void run.createRequest(async () => {
      let created: Tag;
      try {
        created = await api<Tag>(path, json('POST', { name }));
      } finally {
        // The tag may already exist if another request won, or assignment fails.
        refresh();
      }
      if (!created?.id || created.name !== name) throw new ApiError(502, 'タグの作成結果を確認できません。');
      const ids = new Set(original.tags?.map(t => t.id));
      ids.add(created.id);
      return commit(update(original, { tag_ids: [...ids] }));
    }, () => { done(); props.reload(); });
  }
  function remove() {
    menu.open = false;
    const t = props.task;
    if (pending()) return;
    void run.createRequest(() => commit({ action: 'delete', task_id: t.id, expected_updated_at: t.updated_at }),
      result => props.deleted(t, result.deletion_batch_id));
  }
  let childTrigger: HTMLButtonElement | undefined;
  function addChild(button: HTMLButtonElement) {
    if (pending()) return;
    childTrigger = button;
    setChildDraft({ parent: props.task, projectId: props.task.project_id });
  }
  function finishChild() {
    setChildDraft();
    const button = childTrigger;
    childTrigger = undefined;
    onSettled(() => { if (button?.isConnected) button.focus({ preventScroll: true }); });
  }
  function post() {
    const content = commentText().trim();
    if (!content || !writableTask() || send.busy()) return;
    void send.createRequest(() => api(current() + '/comments', json('POST', { content })),
      () => { setCommentText(''); props.reload(); });
  }
  function descriptionDraft(): Inline {
    const original = visibleTask();
    const value = original.description ?? '';
    return { field: 'description', original, initial: value, value };
  }
  function changeDescription(value: string) {
    if (draft()?.field === 'description') writeText(value);
    else if (draft()?.field === 'title') {
      setQueuedDescription(value);
      if (textEnd === 'stay') void flushText('description');
    } else if (!draft()) {
      setDraft({ ...descriptionDraft(), value });
      setInvalid('');
      scheduleText();
    }
  }
  function insertImages(field: EditorView, images: File[]) {
    setDragging(false);
    if (files.busy() || textEditDisabled()) return;
    const taskId = props.task.id;
    const documentAtPaste = field.state.doc;
    const url = current() + '/attachments';
    const { from: start, to: end } = field.state.selection.main;
    setFilesError('');
    void files.createRequest(async () => {
      const links: string[] = [];
      const failures: string[] = [];
      for (const file of images) {
        try {
          const attachment = await sendFile<AttachmentRecord>(url, file, { progress });
          if (attachment.task_id !== taskId || !attachment.id) throw new ApiError(502, '取得先を確認できません。');
          const name = attachment.display_name.replace(/[\\[\]\r\n]/g, '_');
          links.push('![' + name + '](' + url + '/' + pathId(attachment.id) + ')');
        } catch (error) { failures.push(file.name + '　' + message(error)); break; }
      }
      return { links, failures };
    }, result => {
      setUploadPercent(undefined);
      attachments.reload();
      if (result.failures.length) setFilesError('一部の画像を挿入できません。' + result.failures.join(' ／ '));
      if (!result.links.length || props.task.id !== taskId || !field.dom.isConnected ||
        !field.state.doc.eq(documentAtPaste) || !textInputAllowed()) return;
      const text = result.links.join('\n');
      field.dispatch({ changes: { from: start, to: end, insert: text }, selection: { anchor: start + text.length } });
      onSettled(() => field.focus());
    });
  }
  function uploadFiles(input: FileList | null | undefined) {
    if (!input?.length || blocked() || files.busy()) return;
    const choices = Array.from(input);
    const url = current() + '/attachments';
    setFilesError('');
    void files.createRequest(async () => {
      const failed: string[] = [];
      for (const file of choices) {
        if (blocked() || current() + '/attachments' !== url) { failed.push('権限または接続状態が変わりました。'); break; }
        try { await sendFile(url, file, { progress }); }
        catch (error) {
          failed.push(file.name + '　' + message(error));
          if (!(error instanceof ApiError) || error.status === 0 || error.status === 401 || error.status === 403) break;
        }
      }
      return failed;
    }, failed => {
      setUploadPercent(undefined);
      attachments.reload();
      if (failed.length) setFilesError('一部の添付結果を確認できません。再送前に一覧を確認してください。 ' + failed.join(' ／ '));
    });
  }
  function detach(row: AttachmentRecord) {
    if (blocked() || files.busy() || !window.confirm('添付ファイル「' + row.display_name + '」を削除しますか？')) return;
    void files.createRequest(() => api(current() + '/attachments/' + pathId(row.id), { method: 'DELETE' }), attachments.reload);
  }

  // A response lost between session creation and reference registration
  // reuses the same owner-scoped id. No chat turn is sent automatically.
  let handoff: { owner: string; task: string; project: string; key: string; session?: string; titled?: boolean; linked?: boolean } | undefined;
  function openChat() {
    const task = props.task;
    const owner = props.ctx.user?.id;
    if (!owner || pending() || !task.title?.trim() || send.busy() || files.busy()) return;
    if (!handoff || handoff.owner !== owner || handoff.task !== task.id || handoff.project !== task.project_id) {
      handoff = { owner, task: task.id, project: task.project_id, key: stableId() };
    }
    const step = handoff;
    const title = 'Task: ' + (task.title.length > 60 ? task.title.slice(0, 57).trimEnd() + '...' : task.title);
    void run.createRequest(async () => {
      if (!step.session) {
        const data = await api<{ session: { id: string; project_id: string } }>('/api/conversations/client/' + step.key,
          json('PUT', { project_id: task.project_id, initial_greeting: false }));
        if (!data.session?.id || data.session.project_id !== task.project_id) throw new ApiError(409, '会話の所属を確認できません。');
        step.session = data.session.id;
      }
      const id = step.session;
      if (!step.titled) {
        await api('/api/conversations/' + pathId(id), json('PUT', { title }));
        step.titled = true;
      }
      if (!step.linked) {
        await api('/api/tasks/' + pathId(task.id) + '/references', json('POST', {
          reference_type: 'conversation_session', relation_type: 'related', target_id: id,
          display_name: title, metadata: { source: 'task_open_in_chat' },
        }));
        step.linked = true;
      }
      return id;
    }, id => {
      if (props.ctx.user?.id !== owner || props.task.id !== task.id || props.task.project_id !== task.project_id) return;
      offerTaskDraft(owner, id, taskBrief(task));
      props.ctx.navigate('chat', id);
    });
  }

  const attachmentItems = createMemo(() => (attachments.data() ?? []).map(item => {
    const href = apiUrl(current() + '/attachments/' + pathId(item.id));
    const image = isImageFile(item.display_name);
    return {
      key: item.id,
      name: item.display_name,
      sizeBytes: item.size_bytes,
      href,
      previewSrc: image ? href : undefined,
      isImage: image,
      metaTitle: `${item.display_name}（${formatBytes(item.size_bytes)} · ${stamp(item.created_at)}）`,
    };
  }));

  return <div data-dragging={dragging() ? 'yes' : undefined}
    onClick={event => {
      if (menu.open && !menu.contains(event.target as Node)) menu.open = false;
    }}>
    <Show when={childDraft()} keyed>{value =>
      <TaskCreateWindow inline ctx={props.ctx} draft={value} close={finishChild} saved={() => {
        finishChild(); props.reload();
      }}/>}
    </Show>
    <div class={css.scroll} hidden={!!childDraft()}>
      <header class={css.header}>
        <div class={css.breadcrumb}>
          <div class={css.crumbs}>
            <Show when={writableTask() && destinations().length} fallback={
              <button type="button" class={s.link} onClick={() => props.ctx.navigate('projects', props.task.project_id)}>
                <Icon name="projects"/>{props.task.project_name}</button>
            }>
              <ComboBox class={css.project} label="プロジェクトを変更" searchLabel="プロジェクトを検索"
                value={props.task.project_id} disabled={pending()} change={moveProject}
                options={projects()}/>
              <button type="button" class={css.jump} title="プロジェクトを開く" aria-label="プロジェクトを開く"
                onClick={() => props.ctx.navigate('projects', props.task.project_id)}><Icon name="external"/></button>
            </Show>
            <Show when={props.task.parent_task_id}><span aria-hidden="true">/</span>
              <button type="button" class={css.parentLink} title={`親タスクを開く: ${parentLabel()}`}
                onClick={() => props.ctx.navigate('tasks', props.task.parent_task_id ?? undefined, props.ctx.route.sub)}>
                <Icon name="parent"/><span>{parentLabel()}</span>
              </button>
            </Show>
          </div>
          <div class={css.headerActions}>
            <Show when={writableTask()} fallback={<span class="muted">読み取り専用</span>}>
              <IconButton icon="conversations" label="チャットで開く" title="チャットで開く（会話にタスクの下書きを用意）"
                disabled={pending() || files.busy() || send.busy() || !props.task.title?.trim()}
                onClick={openChat}/>
              <Show when={startTask && canAsk()}>
                <button type="button" class={css.quick} disabled={pending()} onClick={() => setDispatch(true)}>
                  <Icon name="jobs"/>チャットで頼む
                </button>
              </Show>
            </Show>
          </div>
          <div class={css.windowActions}>
            <details class={css.menu} ref={menu}>
              <summary aria-label="タスクのその他の操作" title="タスクのその他の操作"><Icon name="more"/></summary>
              <div>
                <span><Icon name="time"/>更新　{stamp(props.task.updated_at)}</span>
                <PointAction target={()=>taskRef(props.task)} close={()=>{ menu.open=false; menu.querySelector('summary')?.focus(); }}/>
                <button type="button" onClick={() => { menu.open = false; props.ctx.navigate('calendar', day(), props.task.project_id); }}>
                  <Icon name="calendar"/>カレンダーで表示
                </button>
                <Show when={writableTask()}>
                  <Show when={autonomous(props.ctx.capabilities)}>
                    <button type="button" disabled={pending()} aria-keyshortcuts="A" onClick={prepareAgent}>
                      <Icon name="agents"/>担当の事前確認 <kbd>A</kbd>
                    </button>
                  </Show>
                  <label class={s.inline}><input aria-label="Due Dateで自動完了" type="checkbox" disabled={pending()}
                    checked={props.task.auto_close_on_due} onChange={event => {
                      const value = event.currentTarget.checked;
                      event.currentTarget.checked = props.task.auto_close_on_due;
                      patch({ auto_close_on_due: value });
                    }}/>Due Dateで自動完了</label>
                  <button type="button" disabled={pending()} aria-keyshortcuts="/" onClick={() => { menu.open = false; setSlash(true); }}>
                    <Icon name="command"/>タスクコマンド <kbd>/</kbd>
                  </button>
                  <button type="button" disabled={pending()} aria-keyshortcuts="C" onClick={duplicate}>
                    <Icon name="copy"/>複製 <kbd>C</kbd>
                  </button>
                  <Show when={canCancelOccurrence(selectedOccurrence())}>
                    <button type="button" class={s.remove} disabled={pending()} onClick={() => { menu.open = false; setCancelTarget(selectedOccurrence()); }}>
                      <Icon name="remove"/>この予定を削除
                    </button>
                  </Show>
                  <button type="button" class={s.remove} disabled={pending()} aria-keyshortcuts="D" onClick={remove}>
                    <Icon name="remove"/>{props.task.recurrence_rule ? '系列全体を削除' : '削除'} <kbd>D</kbd>
                  </button>
                </Show>
              </div>
            </details>
            <button type="button" class={css.close} data-close-detail aria-label="タスク詳細を閉じる" title="閉じる（Esc）" onClick={closeDirectly}>
              <Icon name="close"/>
            </button>
          </div>
        </div>
        <div class={css.titleSlot} data-detail-text="title" data-editing={draft()?.field === 'title' ? 'true' : undefined}>
          <h2 class={css.title} aria-hidden={draft()?.field === 'title' ? 'true' : undefined}>
            <Show when={writableTask()} fallback={visibleTask().title || '無題のタスク'}>
              <button type="button" data-edit-field="title" title="タスク名を編集" disabled={textEditDisabled()} onClick={() => begin('title')}>
                <span>{(draft()?.field === 'title' ? editGeometry() : visibleTask().title) || '無題のタスク'}</span><Icon name="edit"/>
              </button>
            </Show>
          </h2>
          <Show when={draft()?.field === 'title'}>
            <textarea data-inline-edit class={css.titleField} rows={1} aria-label="タスク名" maxlength="255" autocomplete="off" value={draft()?.value ?? ''}
              readonly={!textInputAllowed()} onInput={event => { writeText(event.currentTarget.value); completion.input(event.currentTarget); }}
              onCompositionStart={startTextComposition}
              onCompositionEnd={event => finishTextComposition(event.currentTarget.value)}
              onKeyDown={event => {
                if (completion.key(event) || event.isComposing || composingText || event.keyCode === 229) return;
                if (event.key === 'ArrowDown' && !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey &&
                  event.currentTarget.selectionEnd === event.currentTarget.value.length) {
                  event.preventDefault();
                  void flushText('description');
                } else if (event.key === 'Enter' && !event.ctrlKey && !event.metaKey && titleCommands(event.currentTarget.value)) {
                  event.preventDefault();
                  if (!event.repeat && !replayText) { clearTextTimer(); saveInline(false, event.currentTarget.value); }
                } else textKey(event);
              }} onBlur={event => { completion.close(); leaveText(event); }}/>
            {completion.menu()}
          </Show>
        </div>
        <Show when={slash()}><TaskCommand ctx={props.ctx} task={props.task} occurrence={selectedOccurrence()} actions={actions} close={() => setSlash(false)}/></Show>
      </header>
      <Show when={canAsk() && dispatch() && startTask} keyed>
        {Dispatch => <Dispatch ctx={props.ctx} task={props.task} close={() => setDispatch(false)}/>}
      </Show>
      <dl class={css.grid} aria-label="タスクの属性">
        <div><dt><Icon name="status"/>ステータス</dt><dd>
          <Show when={writableTask()} fallback={<Status value={selectedOccurrence()?.status ?? props.task.effective_status ?? props.task.status}/>}>
            <Choice class={css.value} label="タスクのステータス" value={displayedStatus()} disabled={pending()}
              options={statusOptions} onChange={changeStatus}/>
            <Show when={displayedStatus() !== 'cancelled'}>
              <button type="button" class={css.completeToggle} disabled={pending()}
                data-checked={displayedStatus() === 'closed' ? 'true' : undefined}
                aria-label={displayedStatus() === 'closed' ? 'オープンに戻す' : '完了にする'}
                title={displayedStatus() === 'closed' ? 'オープンに戻す' : '完了にする'}
                onClick={() => changeStatus(displayedStatus() === 'closed' ? 'open' : 'closed')}>
                <span class={css.completeBox}><Show when={displayedStatus() === 'closed'}><Icon name="check"/></Show></span>
              </button>
            </Show>
          </Show>
        </dd></div>
        <div><dt><Icon name="people"/>担当者</dt><dd>
          <TaskAssignees ctx={props.ctx} task={props.task} open={picker() === 'assignees'}
            setOpen={open => setPicker(open ? 'assignees' : undefined)} command={run}
            disabled={pending()} apply={patch} reload={props.reload}>
            <AttributeList task={props.task} field="assignees" disabled={pending()} apply={patch}/>
          </TaskAssignees>
        </dd></div>
        <div><dt><Icon name="flag"/>優先度</dt><dd>
          <Show when={writableTask()} fallback={priorities[props.task.priority] || props.task.priority}>
            <Choice class={css.value} label="タスクの優先度" value={props.task.priority} disabled={pending()}
              options={priorityOptions} onChange={priority => patch({ priority })}/>
          </Show>
        </dd></div>
        <div><dt><Icon name="tag"/>タグ</dt><dd class={css.tagRow}>
          <Show when={props.task.tags?.length} fallback={<Show when={!writableTask()}><span data-empty="true">なし</span></Show>}>
            <TaskTags detail task={props.task} active={tagTarget()} open={setTagTarget} disabled={pending()}
              manage={canManageTags()}
              detach={writableTask() ? id => patch({ tag_ids: props.task.tags?.filter(t => t.id !== id).map(t => t.id) }) : undefined}/>
          </Show>
          <Show when={writableTask()}>
            <button ref={tagButton} type="button" class={css.addTag} title="タグを追加" aria-label="タグを追加" disabled={pending()}
              aria-expanded={picker() === 'tags' ? 'true' : 'false'} onClick={() => setPicker(picker() === 'tags' ? undefined : 'tags')}>
              <Icon name="add"/>
            </button>
          </Show>
          <Show when={tagTarget()} keyed>{target =>
            <TagOptions ctx={props.ctx} target={target} spaces={tagSpaces.data()?.spaces ?? []} editable={!pending()}
              close={() => setTagTarget()} reload={() => { props.reload(); setTagRev(n => n + 1); }}/>
          }</Show>
        </dd></div>
        <div style={{ 'grid-column': '1 / -1' }}><dt><Icon name="calendar"/>日時</dt><dd>
          <TaskDatePair editing={dateEditing} task={props.task} occurrence={dateOccurrence()} disabled={pending()} actions={actions} active={dates()} open={setDates} plain/>
        </dd></div>
        <div><dt><Icon name="notifications"/>リマインダー</dt><dd>
          <button ref={reminderButton} type="button" class={css.reminder} aria-label="リマインダーを編集" title={reminderLabel()}
            data-empty={!props.task.notifications_enabled ? 'true' : undefined}
            disabled={pending()} aria-expanded={picker() === 'reminders' ? 'true' : 'false'}
            onClick={() => setPicker(picker() === 'reminders' ? undefined : 'reminders')}>
            <span>{reminderLabel()}</span>
          </button>
        </dd></div>
        <div><dt><Icon name="reports"/>見積工数</dt><dd>
          <Show when={draft()?.field === 'estimated_hours'} fallback={
            <button type="button" disabled={pending()} data-edit-field="estimated_hours"
              data-empty={props.task.estimated_hours == null ? 'true' : undefined}
              title="見積工数を編集" onClick={() => begin('estimated_hours')}>
              {props.task.estimated_hours == null ? '時間を入力' : props.task.estimated_hours + ' 時間'}</button>
          }>
            <input data-inline-edit type="number" min="0" step="any" aria-label="見積の時間数" value={draft()?.value ?? ''}
              disabled={blocked()} onInput={event => write(event.currentTarget.value)} onKeyDown={editorKey} onBlur={leaveField}/>
            <Show when={invalid()}><span role="alert">{invalid()}</span></Show>
          </Show>
        </dd></div>
        <div><dt><Icon name="time"/>時間計測</dt><dd>
          <span class={css.timer}>
            <Show when={writableTask()}><Timer ctx={props.ctx} task={props.task} saved={props.reload}/></Show>
            <button type="button" class={[s.link, css.timerTotal]}
              data-empty={elapsed() === 0 ? 'true' : undefined}
              title="作業記録を開く" onClick={() => selectTab('time', true)}>{duration(elapsed())}</button>
          </span>
        </dd></div>
      </dl>

      <Show when={writableTask() || !!visibleTask().description?.trim()}>
        <section class={css.prose} aria-label="説明">
          <div class={css.description} data-detail-text="description" data-editable={writableTask() ? 'true' : undefined}>
            <Show when={writableTask()} fallback={
              <Show when={visibleTask().description}>{body => <MessageBody text={body()}/>}</Show>
            }>
              <DescriptionEditor value={queuedDescription() ?? (draft()?.field === 'description' ? draft()!.value : visibleTask().description ?? '')}
                locked={files.busy() || textEditDisabled()}
                focus={() => { if (draft()?.field === 'title') begin('description'); }}
                change={changeDescription}
                compose={startTextComposition} composed={value => {
                  composingText = false;
                  changeDescription(value);
                  if (textEnd !== 'stay') void flushText();
                }}
                key={textKey} blur={leaveText} images={insertImages}/>
            </Show>
          </div>
        </section>
      </Show>

      <Show when={autonomous(props.ctx.capabilities)}>
        <Progress ctx={props.ctx} task={props.task} reload={props.reload}/>
      </Show>

      <TaskSubtasks ctx={props.ctx} task={props.task} writable={writableTask()} disabled={pending()}
        actions={actions} reload={props.reload} onOpenDetailedCreate={addChild}
        draftText={subtaskDraft()} onDraftChange={setSubtaskDraft}
        onPendingChange={setSubtaskPending} onSendingChange={setSubtaskSending}/>

      <section class={css.section} aria-label="添付ファイル">
        <SectionHeader icon="paperclip" title="添付ファイル" count={attachments.data()?.length}/>
        <Show when={writableTask()}>
          <input ref={upload} multiple hidden type="file" aria-label="添付ファイルを選択" onChange={e => {
            uploadFiles(e.currentTarget.files); e.currentTarget.value = '';
          }}/>
        </Show>
        <DetailFetchState query={attachments} label="添付ファイルを取得中"/>
        <Show when={files.busy() && uploadPercent() !== undefined}><small role="status">添付を送信中… {uploadPercent()}%</small></Show>
        <Show when={files.error() || filesError()}><p role="alert">{files.error() || filesError()}</p></Show>
        <Show when={attachments.data()}>
          <AttachmentGrid items={attachmentItems()} canAdd={writableTask()} canRemove={writableTask()}
            busy={blocked() || files.busy()} onAdd={() => upload.click()}
            onRemove={key => {
              const found = attachments.data()?.find(row => row.id === key);
              if (found) detach(found);
            }}/>
        </Show>
      </section>

      <section class={css.tabsSection} aria-label="関連情報">
        <div class={css.tabList} role="tablist" aria-label="タスクの関連情報">
          <For each={tabIds()}>{(tabId, index) => {
            const meta = tabMeta[tabId];
            const selected = () => activeTab() === tabId;
            const count = () => tabCount(tabId);
            return <button ref={el => { tabButtons.set(tabId, el); }} type="button"
              id={`task-tab-${tabId}`} role="tab" class={css.tab}
              aria-selected={selected() ? 'true' : 'false'}
              aria-controls={`task-panel-${tabId}`}
              tabindex={selected() ? 0 : -1}
              onClick={() => selectTab(tabId)}
              onKeyDown={e => handleTabKey(e, index())}>
              <Icon name={meta.icon}/>
              <span>{meta.label}</span>
              <Show when={count() > 0}><span class={css.tabCount}>{count()}</span></Show>
            </button>;
          }}</For>
        </div>

        <div id="task-panel-comments" role="tabpanel" aria-labelledby="task-tab-comments"
          class={css.tabPanel} hidden={activeTab() !== 'comments'}>
          <Show when={visitedTabs().has('comments')}>
            <TaskComments comments={props.task.comments} writable={writableTask()} online={props.ctx.online}
              value={commentText()} busy={send.busy()} error={send.error()}
              onInput={setCommentText} onSubmit={post}/>
          </Show>
        </div>

        <Show when={localTask()}>
          <div id="task-panel-dependencies" role="tabpanel" aria-labelledby="task-tab-dependencies"
            class={css.tabPanel} hidden={activeTab() !== 'dependencies'}>
            <Show when={visitedTabs().has('dependencies')}>
              <TaskDependencies ctx={props.ctx} task={props.task} links={depLinks} reload={props.reload}
                onDirtyChange={setDepDirty} onBusyChange={setDepBusy}/>
            </Show>
          </div>
        </Show>

        <div id="task-panel-schedule" role="tabpanel" aria-labelledby="task-tab-schedule"
          class={css.tabPanel} hidden={activeTab() !== 'schedule'}>
          <Show when={visitedTabs().has('schedule')}>
            <div class={css.tabToolbar}>
              <div class={css.tabToolbarActions}>
                <button type="button" class={css.tabAction} aria-label="カレンダーで表示" title="カレンダーで表示"
                  onClick={() => props.ctx.navigate('calendar', day(), props.task.project_id)}>
                  <Icon name="calendar"/><span>カレンダー</span>
                </button>
                <Show when={props.ctx.capabilities?.profile === 'personal' && addAppointment} keyed>
                  {Action => <Action ctx={props.ctx} task={props.task}/>}
                </Show>
              </div>
            </div>
            <For each={otherOccurrences()} fallback={<p class={css.emptyHint}>なし</p>}>{row =>
              <div class={css.scheduleRow}>
                <TaskDatePair editing={dateEditing} task={props.task} occurrence={row}
                  disabled={pending() || !writable(props.ctx, row.project_id)} actions={actions} active={dates()} open={setDates}/>
                <Show when={row.source_kind !== 'task'}><Status value={row.status}/></Show>
                <span class={css.sectionSpacer}/>
                <Show when={writable(props.ctx, row.project_id) && canCancelOccurrence(row)}>
                  <IconButton icon="remove" danger label="予定を削除" title="予定を削除"
                    disabled={pending()} onClick={() => setCancelTarget(row)}/>
                </Show>
              </div>}
            </For>
          </Show>
        </div>

        <div id="task-panel-time" role="tabpanel" aria-labelledby="task-tab-time"
          class={css.tabPanel} hidden={activeTab() !== 'time'}>
          <Show when={visitedTabs().has('time')}>
            <div class={css.tabToolbar}>
              <Show when={elapsed() > 0}>
                <span class={css.tabSummary}><Icon name="time"/><span>合計</span><strong>{duration(elapsed())}</strong></span>
              </Show>
              <div class={css.tabToolbarActions}>
                <button type="button" class={css.tabAction} aria-label="作業レポート" title="作業レポートを開く"
                  onClick={() => props.ctx.navigate('reports', undefined, props.task.project_id)}>
                  <Icon name="reports"/><span>レポート</span>
                </button>
              </div>
            </div>
            <Entries ctx={props.ctx} entries={props.task.time_entries} saved={props.reload}
              iconActions emptyText={writableTask() ? null : 'なし'}
              onDirtyChange={setTimeEditDirty} onBusyChange={setTimeEditBusy}/>
            <Show when={logging()} fallback={
              <Show when={writableTask()}>
                <AddRow label="作業時間を記録" disabled={!props.ctx.online} onClick={() => setLogging(true)}/>
              </Show>
            }>
              <EntryEditor ctx={props.ctx} taskId={props.task.id} saved={props.reload} close={() => setLogging(false)}
                onDirtyChange={setTimeLogDirty} onBusyChange={setTimeLogBusy}/>
            </Show>
          </Show>
        </div>

        <div id="task-panel-references" role="tabpanel" aria-labelledby="task-tab-references"
          class={css.tabPanel} hidden={activeTab() !== 'references'}>
          <Show when={visitedTabs().has('references')}>
            <References ctx={props.ctx} task={props.task} refs={refLinks}
              onDirtyChange={setRefDirty} onBusyChange={setRefBusy}/>
          </Show>
        </div>

        <div id="task-panel-activity" role="tabpanel" aria-labelledby="task-tab-activity"
          class={css.tabPanel} hidden={activeTab() !== 'activity'}>
          <TaskActivity id={props.task.id} active={visitedTabs().has('activity')}/>
        </div>
      </section>
    </div>
    <Show when={writableTask() && picker() !== 'assignees' && picker()} keyed>{kind => <Picker kind={kind}/>}</Show>
    <Show when={dates()} keyed>{target =>
      <TaskDatePicker editing={dateEditing} ctx={props.ctx} target={target} actions={actions} close={() => setDates()} reload={props.reload}/>}
    </Show>
    <Show when={cancelTarget()} keyed>{row =>
      <CancelOccurrence ctx={props.ctx} row={row} close={() => setCancelTarget()} saved={() => {
        if (row.id === selectedOccurrence()?.id) props.close();
        props.reload();
      }}/>}
    </Show>
    <Show when={dragging()}><div class={css.drop}>ファイルをドロップして添付</div></Show>
  </div>;
}

type RelationProps = Pick<DetailProps, 'ctx' | 'task' | 'reload'>;
type Proposal = components['schemas']['TaskProposal'];

function Progress(props: RelationProps) {
  const triage = createMemo(() => (props.task as TaskDetail & { metadata?: Record<string, unknown> }).metadata);
  const summary = createMemo(() => {
    const value = triage()?.agent_triage_summary;
    return typeof value === 'string' ? value : '';
  });
  const questions = createMemo(() => {
    const value = triage()?.agent_triage_questions;
    return Array.isArray(value) ? value.filter((q): q is string => typeof q === 'string') : [];
  });
  const suggestions = useLoad<{ proposals: Proposal[] }>(() => '/api/task-proposals?task_ids=' + pathId(props.task.id));
  useExecutionRefresh(() => props.ctx.online, suggestions);
  const run = useCommand(() => props.ctx);
  const writableTask = () => writable(props.ctx, props.task.project_id);
  const disabled = () => !writableTask() || !props.ctx.online || run.busy();
  const pending = createMemo(() => suggestions.data()?.proposals?.filter(item =>
    item.task_id === props.task.id && item.status === 'pending') ?? []);
  function decide(item: Proposal, action: 'approve' | 'reject') {
    if (disabled() || !pending().includes(item)) return;
    if (!window.confirm('「' + item.title + '」を' + (action === 'approve' ? '承認' : '却下') + 'しますか？')) return;
    const { session_id, agent_run_id, revision, plan_id, plan_digest, action_digest, material_action_preview_digest } = item;
    const request_id = item.id;
    void run.createRequest(async () => {
      const result = await api<components['schemas']['TaskProposalDecisionResponse']>(
        '/api/tasks/' + pathId(item.task_id) + '/agent-proposals/' + pathId(item.id) + '/decision',
        json('POST', { action, request_id, session_id, agent_run_id, revision, plan_id, plan_digest, action_digest, material_action_preview_digest }));
      if (!result.success || result.proposal_id !== item.id || result.action !== action)
        throw new ApiError(502, '提案への回答を確認できません。');
    }, () => { suggestions.reload(); props.reload(); });
  }
  return <>
    <Show when={summary() || questions().length}>
      <section class={css.section} aria-label="エージェントの事前確認">
        <SectionHeader icon="agents" title="エージェントの事前確認"/>
        <p class={s.copy}>{summary()}</p>
        <For each={questions()}>{question => <p>{question}</p>}</For>
      </section>
    </Show>
    <TaskChats ctx={props.ctx} task={props.task}/>
    <Show when={suggestions.error()}><FetchState query={suggestions}/></Show>
    <For each={pending()}>{item =>
      <details class={css.proposal}>
        <summary>提案　{item.title}</summary>
        <p>{item.summary}</p><p class={s.copy}>{item.plan_text}</p>
        <div class={s.row}>
          <button onClick={() => props.ctx.navigate('chat', item.session_id)}>確認</button>
          <button class="primary" disabled={disabled()} onClick={() => decide(item, 'approve')}>承認</button>
          <button disabled={disabled()} onClick={() => decide(item, 'reject')}>却下</button>
        </div>
      </details>}
    </For>
    <Show when={run.error()}><p role="alert">{run.error()}</p></Show>
  </>;
}

function taskBrief(task: TaskDetail) {
  const lines = [
    'このタスクの背景と関連資料を確認し、作業範囲、変更箇所、リスク、検証方法と確認事項を整理して実施案を提案してください。',
    'まず提案を確認したいので、コードやデータ、予定、プロジェクトの状態はまだ変更しないでください。',
    '',
    task.title,
    'タスクID　' + task.id,
    'プロジェクト　' + task.project_name + '（' + task.project_id + '）',
    '状態　' + statusLabel(task.status),
    '優先度　' + (priorities[task.priority] || task.priority),
  ];
  if (schedule(task)) lines.push('日時　' + schedule(task));
  if (task.estimated_hours != null) lines.push('見積工数　' + task.estimated_hours + '時間');
  if (task.tags?.length) lines.push('タグ　' + task.tags.map(tag => tag.name).join('、'));
  if (task.assignees?.length) lines.push('担当　' + task.assignees.map(person).join('、'));
  if (task.description?.trim()) lines.push('', '説明', task.description);
  const meta = (task as TaskDetail & { metadata?: Record<string, unknown> }).metadata;
  if (typeof meta?.agent_triage_summary === 'string') lines.push('', '事前確認', meta.agent_triage_summary);
  if (Array.isArray(meta?.agent_triage_questions))
    for (const question of meta.agent_triage_questions) if (typeof question === 'string') lines.push('- ' + question);
  if (task.subtasks?.length) lines.push('', 'サブタスク', ...task.subtasks.map(row => '- ' + row.title));
  return lines.join('\n');
}

export function formatReminderLabel(notificationsEnabled: boolean, reminderOffsets: number[] | undefined, defaultReminder: number) {
  if (!notificationsEnabled) return 'なし';
  const effective = reminderOffsets?.length ? reminderOffsets : [defaultReminder];
  return effective.map(offset =>
    presets.find(([minutes]) => minutes === offset)?.[1] ?? offset + '分前').join('、');
}

export function ReminderPicker(props: {
  notificationsEnabled: boolean;
  reminderOffsets: number[] | undefined;
  defaultReminder: number;
  disabled: boolean;
  apply: (changes: { notifications_enabled?: boolean; reminder_offsets?: number[] }) => void;
}) {
  const effectiveReminders = () => props.reminderOffsets?.length ? props.reminderOffsets : [props.defaultReminder];
  return <>
    <button type="button" disabled={props.disabled} onClick={() => props.apply({ notifications_enabled: !props.notificationsEnabled })}>
      {props.notificationsEnabled ? 'このタスクは通知しない' : '通知を再開'}</button>
    <For each={[...presets, ...(props.reminderOffsets ?? []).filter(n => !presets.some(([v]) => v === n))
      .map(n => [n, n + '分前'] as const)]}>{([minutes, label]) =>
      <button type="button" disabled={props.disabled || !props.notificationsEnabled}
        aria-pressed={effectiveReminders().includes(minutes) ? 'true' : 'false'}
        onClick={() => {
          // Turning off the inherited default means no reminder at all.
          if (!props.reminderOffsets?.length && minutes === props.defaultReminder) {
            props.apply({ notifications_enabled: false });
            return;
          }
          const values = new Set(props.reminderOffsets);
          if (!values.delete(minutes)) values.add(minutes);
          props.apply({ reminder_offsets: [...values].sort((a, b) => a - b) });
        }}>{label}</button>}
    </For>
    <form class={css.customReminder} onSubmit={event => {
      event.preventDefault();
      const input = event.currentTarget.querySelector('input')!;
      const minutes = input.valueAsNumber;
      if (!Number.isSafeInteger(minutes) || minutes < 0 || props.disabled || !props.notificationsEnabled) return;
      if (!props.reminderOffsets?.includes(minutes))
        props.apply({ reminder_offsets: [...props.reminderOffsets ?? [], minutes].sort((a, b) => a - b) });
      input.value = '';
    }}>
      <input aria-label="通知時刻（分前）" type="number" required min="0" step="1" placeholder="任意"
        disabled={!props.notificationsEnabled || props.disabled}/>分前
      <button type="submit" disabled={!props.notificationsEnabled || props.disabled}>追加</button>
    </form>
  </>;
}

export function AttributeList(props: {
  task: TaskDetail; field: 'assignees' | 'tags'; disabled: boolean; apply: (changes: Record<string, unknown>) => void;
  onSelect?: (ids: string[], items: { id: string; name: string; color?: string | null }[]) => void;
  createTag?: (name: string, refresh: () => void, done: () => void) => void;
  manage?: ((tag: Tag, anchor: HTMLButtonElement) => void) | undefined; revision?: (() => number) | undefined;
}) {
  const people = () => props.field === 'assignees';
  const [search, setSearch] = createSignal('');
  const values = useLoad<{ id: string; name: string; username?: string | null; color?: string | null }[]>(() =>
    '/api/projects/' + pathId(props.task.project_id) + (people() ? '/assignee-candidates' : '/tags'), async (url, signal) => {
      if (!people()) return api<Tag[]>(url, { signal });
      const result = await api<{ members: Person[] }>(url, { signal });
      return result.members.flatMap(row => row.user_id ? [{ id: row.user_id, name: person(row), username: row.username ?? null }] : []);
    });
  createEffect(() => props.revision?.() ?? 0, () => { values.reload(); }, { defer: true });
  const selected = createMemo(() => new Set(people()
    ? props.task.assignees?.flatMap(row => row.user_id ? [row.user_id] : [])
    : props.task.tags?.map(row => row.id)));
  const exact = createMemo(() => values.data()?.find(item => item.name.toLocaleLowerCase() === search().trim().toLocaleLowerCase()));
  function select(id: string, checked: boolean) {
    const next = new Set(selected());
    if (checked) next.add(id);
    else next.delete(id);
    const ids = [...next];
    if (props.onSelect) {
      const byId = new Map((values.data() ?? []).map(item => [item.id, item]));
      const existing = people()
        ? (props.task.assignees ?? []).flatMap(row => row.user_id ? [[row.user_id, { id: row.user_id, name: person(row) }] as const] : [])
        : (props.task.tags ?? []).map(row => [row.id, row] as const);
      for (const [k, v] of existing) if (!byId.has(k)) byId.set(k, v);
      props.onSelect(ids, ids.flatMap(itemId => { const hit = byId.get(itemId); return hit ? [hit] : []; }));
      return;
    }
    props.apply({ [people() ? 'assignee_ids' : 'tag_ids']: ids });
  }
  function submit() {
    const name = search().trim();
    if (people() || !name || props.disabled || !values.data() || values.busy()) return;
    const existing = exact();
    if (existing) {
      select(existing.id, !selected().has(existing.id));
      setSearch('');
    } else props.createTag?.(name, values.reload, () => {
      if (search().trim() === name) setSearch('');
    });
  }
  return <div class={people() ? css.members : css.attribute}>
    <Show when={!people() || (values.data()?.length ?? 0) > 6 || !!search()}>
      <input type="search" aria-label={people() ? '担当者を絞り込み' : 'タグを絞り込み'}
        maxlength={people() ? 200 : 100} placeholder={people() ? 'ユーザーを検索…' : 'タグを検索・作成…'}
        value={search()} onInput={event => setSearch(event.currentTarget.value)}
        onKeyDown={event => {
          if (people() || event.key !== 'Enter' || event.isComposing || event.keyCode === 229 ||
            event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
          event.preventDefault();
          if (!event.repeat) submit();
        }}/>
    </Show>
    <FetchState query={values}/>
    <Show when={values.data()}>
      <Show when={!people() && search().trim() && !exact()}>
        <button type="button" class={s.link} disabled={props.disabled || values.busy()} onClick={submit}>
          「{search().trim()}」を作成して追加
        </button>
      </Show>
      <Show when={people()} fallback={(() => {
        const filtered = () => values.data()?.filter(item =>
          item.name.toLocaleLowerCase().includes(search().trim().toLocaleLowerCase())) ?? [];
        const chip = (item: { id: string; name: string }) => <span class={css.tagUnit}>
          <button type="button" class={css.tagChip} disabled={props.disabled}
            aria-pressed={selected().has(item.id) ? 'true' : 'false'}
            title={selected().has(item.id) ? 'このタスクから外す' : 'このタスクに追加'}
            style={{ '--tag-color': resourceColor((item as Tag).color) }}
            onClick={() => select(item.id, !selected().has(item.id))}>{item.name}</button>
          <Show when={props.manage}>
            <button type="button" class={css.tagMore} disabled={props.disabled} title={item.name + ' の色・名前を編集'}
              aria-label={'タグ「' + item.name + '」の操作'}
              onClick={e => props.manage?.(item as Tag, e.currentTarget)}><Icon name="more"/></button>
          </Show>
        </span>;
        return <>
          <Show when={filtered().some(item => selected().has(item.id))}>
            <div class={[css.tagZone, css.tagZoneSelected]} role="group" aria-label="このタスクのタグ">
              <For each={filtered().filter(item => selected().has(item.id))}>{chip}</For>
            </div>
          </Show>
          <div class={css.tagZone} role="group" aria-label="タグ候補">
            <For each={filtered().filter(item => !selected().has(item.id))}
              fallback={<Show when={!search().trim() && !filtered().length}><span class="muted">候補なし</span></Show>}>{chip}</For>
          </div>
        </>;
      })()}>
        <div class={css.memberList} role="group" aria-label="ユーザー">
          <For each={values.data()?.filter(item => [item.name,item.username].some(value =>
            value?.toLocaleLowerCase().includes(search().trim().toLocaleLowerCase())))}
            fallback={<span class="muted">{search().trim() ? '一致するユーザーがいません' : '担当にできるユーザーがいません'}</span>}>{item =>
            <label class={[s.inline, css.member]}>
              <Avatar name={item.name}/>
              <span class={css.memberName}>{item.name}
                <Show when={item.username && item.username !== item.name}><small>@{item.username}</small></Show>
              </span>
              <input type="checkbox" checked={selected().has(item.id)} disabled={props.disabled}
                aria-label={item.username && item.username !== item.name ? item.name + ' @' + item.username : item.name}
                onChange={event => {
                  select(item.id, event.currentTarget.checked);
                  event.currentTarget.checked = selected().has(item.id);
                }}/>
            </label>}
          </For>
        </div>
      </Show>
    </Show>
  </div>;
}
