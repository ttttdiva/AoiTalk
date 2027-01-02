import { sendFile } from '../../upload';
import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { useFeedback } from '../../shell/copyFeedback';
import type { EditorView } from '@codemirror/view';
import { Choice } from '../../Choice';
import { Icon } from '../../Icon';
import { api, ApiError, json, message } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { showModal } from '../../shell/layers';
import { showAttributePicker } from './attributePicker';
import { parseCommands, titleCommands } from './commands';
import { taskOperation, useCommand, useGuard, useLoad } from './data';
import { DescriptionEditor } from './DescriptionEditor';
import {
  pathId, writable,
  type Person, type Schedule, type Space, type Tag, type TaskDetail, type TaskDraft, type Workspace,
} from './model';
import { priorityOptions, projectOptions, statusOptions } from './taskChoices';
import { TaskAssignees } from './TaskAssignees';
import { createTaskCompletion } from './TaskCompletion';
import { TaskDatePair, TaskDatePicker, useDateEditor, type DateTarget } from './TaskDates';
import { AttributeList, formatReminderLabel, ReminderPicker } from './TaskDetail';
import { AddRow, AttachmentGrid, formatBytes, IconButton, isImageFile, SectionHeader } from './TaskParts';
import { type RecurrenceDraft } from './TaskRecurrence';
import { TagOptions, TaskTags, type TagTarget } from './TaskTags';
import s from './tasks.module.css';
import css from './TaskDetail.module.css';

type CreateProps = {
  ctx: Workspace;
  draft: TaskDraft;
  saved: (id: string) => void;
  close: () => void;
  inline?: boolean;
};

function initialSchedule(draft: TaskDraft): Schedule {
  if (draft.interval) return { start_at: draft.interval.start, end_at: draft.interval.end, all_day: false };
  if (draft.day) return { start_at: draft.day, end_at: draft.day, all_day: true };
  return { start_at: null, end_at: null, all_day: false };
}

function hasAdvancedRecurrence(rule: RecurrenceDraft) {
  return !!(
    rule.skip_weekend ||
    rule.skip_holiday ||
    (rule.skip_mode && rule.skip_mode !== 'omit') ||
    (rule.trigger_status && rule.trigger_status !== 'closed') ||
    (rule.reset_status_to && rule.reset_status_to !== 'open') ||
    rule.create_new ||
    rule.recur_forever === false ||
    rule.end_count != null ||
    rule.end_date != null
  );
}

function TaskCreateModal(props: CreateProps) {
  let dialog!: HTMLDialogElement;
  let cancelHandler: ((e?: Event) => void) | undefined;
  onSettled(() => {
    const before = document.activeElement;
    showModal(dialog);
    return () => {
      dialog.close();
      if (before instanceof HTMLElement && before.isConnected && !document.querySelector('dialog[open]'))
        before.focus({ preventScroll: true });
    };
  });
  return <dialog ref={dialog} aria-label={props.draft.parent ? 'サブタスクを追加' : 'タスクを作成'} class={css.modal}
    onCancel={e => { e.preventDefault(); cancelHandler?.(e); }}>
    <TaskCreatePane {...props} dialog={dialog} registerCancel={fn => { cancelHandler = fn; }}/>
  </dialog>;
}

export function TaskCreateWindow(props: CreateProps) {
  return <Show when={props.inline} fallback={<TaskCreateModal {...props}/>}>
    <TaskCreatePane {...props} registerCancel={() => {}}/>
  </Show>;
}

function TaskCreatePane(props: CreateProps & { dialog?: HTMLDialogElement; registerCancel: (fn: (e?: Event) => void) => void }) {
  const initialDraft = untrack(() => props.draft);
  const initialSched = initialSchedule(initialDraft);
  const available = createMemo(() => props.ctx.projects.filter(p =>
    !p.is_completed && p.is_participating !== false && writable(props.ctx, p.id)));
  const [projectId, setProjectId] = createSignal(
    initialDraft.projectId || untrack(() => available()[0]?.id ?? ''));
  const [title, setTitle] = createSignal('');
  const [status, setStatus] = createSignal('open');
  const [priority, setPriority] = createSignal('medium');
  const [sched, setSched] = createSignal<Schedule>(initialSched);
  const [recurrenceRule, setRecurrenceRule] = createSignal<RecurrenceDraft | null>(null);
  const [notificationsEnabled, setNotificationsEnabled] = createSignal(true);
  const [notificationsTouched, setNotificationsTouched] = createSignal(false);
  const [reminderOffsets, setReminderOffsets] = createSignal<number[]>([]);
  const [autoCloseOnDue, setAutoCloseOnDue] = createSignal(false);
  const [estimatedHours, setEstimatedHours] = createSignal('');
  const [editingHours, setEditingHours] = createSignal(false);
  const [assignees, setAssignees] = createSignal<Person[]>([]);
  const [tags, setTags] = createSignal<Tag[]>([]);
  const [externalAgents, setExternalAgents] = createSignal<unknown>();
  const [description, setDescription] = createSignal('');
  const [subtasks, setSubtasks] = createSignal<string[]>([]);
  const [subtaskInput, setSubtaskInput] = createSignal('');
  const [addingSubtask, setAddingSubtask] = createSignal(false);
  const [subtaskComposing, setSubtaskComposing] = createSignal(false);
  const [pendingFiles, setPendingFiles] = createSignal<File[]>([]);
  const [uploadPercent, setUploadPercent] = createSignal<number>();
  const [dragging, setDragging] = createSignal(false);
  // The same complaint twice in a row is told twice.
  const [invalid, setInvalid] = createSignal('', { equals: false });
  const [dates, setDates] = createSignal<DateTarget>();
  const [picker, setPicker] = createSignal<'assignees' | 'tags' | 'reminders'>();
  const [tagTarget, setTagTarget] = createSignal<TagTarget>();
  const [tagRev, setTagRev] = createSignal(0);

  let host!: HTMLDivElement;
  let menu!: HTMLDetailsElement;
  let titleField!: HTMLTextAreaElement;
  let tagButton!: HTMLButtonElement;
  let reminderButton!: HTMLButtonElement;
  let upload!: HTMLInputElement;
  let hoursInput!: HTMLInputElement;
  let subtaskField: HTMLInputElement | undefined;
  let subtaskTrigger: HTMLButtonElement | undefined;

  const dateEditing = useDateEditor();
  const run = useCommand(() => props.ctx);
  useFeedback(() => run.error() && { text: run.error(), alert: true });
  useFeedback(() => invalid() && { text: invalid(), alert: true });
  const commit = taskOperation();
  const busy = () => run.busy();

  const tagSpaces = useLoad<{ spaces: Space[] }>(() =>
    props.ctx.projects.some(p => p.space_id) ? '/api/spaces' : '');
  const projectTags = useLoad<Tag[]>(() =>
    projectId() ? '/api/projects/' + pathId(projectId()) + '/tags' : '');
  const notificationPrefs = useLoad<{ task_notification_minutes_before: number }>(
    () => '/api/users/me/notification-preferences');
  const defaultReminder = () => notificationPrefs.data()?.task_notification_minutes_before ?? 30;
  const reminderLabel = () => formatReminderLabel(notificationsEnabled(), reminderOffsets(), defaultReminder());

  const projects = createMemo(() => {
    const list = available();
    const current = props.ctx.projects.find(p => p.id === projectId());
    const rows = current && !list.some(p => p.id === current.id) ? [current, ...list] : list;
    return projectOptions(rows, tagSpaces.data()?.spaces);
  });
  const currentProject = createMemo(() => props.ctx.projects.find(p => p.id === projectId()));
  const canManageTags = () => !!tagSpaces.data()?.spaces?.some(sp =>
    sp.can_write && sp.id === currentProject()?.space_id);

  const draftTask = createMemo<TaskDetail & { metadata?: Record<string, unknown> }>(() => {
    const rule = recurrenceRule();
    const ext = externalAgents();
    return {
      id: '',
      project_id: projectId(),
      project_name: currentProject()?.name ?? '',
      parent_task_id: props.draft.parent?.id ?? null,
      title: title(),
      description: description(),
      status: status(),
      priority: priority(),
      start_at: sched().start_at,
      end_at: sched().end_at,
      all_day: sched().all_day,
      estimated_hours: estimatedHours().trim() && Number.isFinite(Number(estimatedHours())) ? Number(estimatedHours()) : null,
      notifications_enabled: notificationsEnabled(),
      reminder_offsets: reminderOffsets(),
      auto_close_on_due: autoCloseOnDue(),
      assignees: assignees(),
      tags: tags(),
      recurrence: rule ? {} : null,
      recurrence_rule: rule ? {
        rrule: rule.rrule ?? '',
        timezone: rule.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone,
        skip_weekend: !!rule.skip_weekend,
        skip_holiday: !!rule.skip_holiday,
        skip_mode: rule.skip_mode ?? 'omit',
      } : null,
      ...(ext !== undefined && { metadata: { agent_assignees: ext } }),
      updated_at: '',
      comments: [],
      subtasks: [],
      time_entries: [],
      occurrences: [],
      active_time_entry: null,
    };
  });

  function changeProject(nextId: string) {
    if (!nextId || nextId === projectId()) return;
    const prevSpace = currentProject()?.space_id;
    const nextSpace = props.ctx.projects.find(p => p.id === nextId)?.space_id;
    setProjectId(nextId);
    setAssignees([]);
    if (!prevSpace || prevSpace !== nextSpace) setTags([]);
  }

  function applyDraftPatch(changes: Record<string, unknown>) {
    if ('notifications_enabled' in changes) {
      setNotificationsEnabled(!!changes.notifications_enabled);
      setNotificationsTouched(true);
    }
    if ('reminder_offsets' in changes && Array.isArray(changes.reminder_offsets)) {
      setReminderOffsets(changes.reminder_offsets as number[]);
    }
    if ('task_metadata' in changes && changes.task_metadata && typeof changes.task_metadata === 'object') {
      const meta = changes.task_metadata as Record<string, unknown>;
      if ('agent_assignees' in meta) setExternalAgents(meta.agent_assignees);
    }
  }

  function createDraftTag(name: string, refresh: () => void, done: () => void) {
    if (busy() || !projectId()) return;
    const path = '/api/projects/' + pathId(projectId()) + '/tags';
    void run.createRequest(async () => {
      let created: Tag;
      try {
        created = await api<Tag>(path, json('POST', { name }));
      } finally {
        refresh();
        projectTags.reload();
      }
      if (!created?.id || created.name !== name) throw new ApiError(502, 'タグの作成結果を確認できません。');
      setTags(prev => prev.some(t => t.id === created.id) ? prev : [...prev, created]);
    }, done);
  }

  function applyParsedCommands(value: string) {
    const suffix = titleCommands(value);
    const current = {
      title: value,
      projectId: projectId(),
      status: status(),
      priority: priority(),
      sched: sched(),
      tags: tags(),
    };
    if (!suffix) return current;
    try {
      const { changes, toggled } = parseCommands(suffix.commands, draftTask(), props.ctx, projectTags.data() ?? []);
      const next = { ...current, title: suffix.title };
      setTitle(suffix.title);
      if (typeof changes.project_id === 'string' && changes.project_id) {
        const prevSpace = currentProject()?.space_id;
        const nextSpace = props.ctx.projects.find(p => p.id === changes.project_id)?.space_id;
        changeProject(changes.project_id);
        next.projectId = changes.project_id;
        if (!prevSpace || prevSpace !== nextSpace) next.tags = [];
      }
      if (typeof changes.status === 'string' && changes.status) {
        setStatus(changes.status);
        next.status = changes.status;
      }
      if (typeof changes.priority === 'string' && changes.priority) {
        setPriority(changes.priority);
        next.priority = changes.priority;
      }
      if (toggled.length) {
        const catalog = new Map([...(projectTags.data() ?? []), ...next.tags].map(t => [t.id, t]));
        const nextIds = new Set(next.tags.map(t => t.id));
        for (const id of toggled) if (nextIds.has(id)) nextIds.delete(id); else nextIds.add(id);
        const nextTags = [...nextIds].flatMap(id => { const t = catalog.get(id); return t ? [t] : []; });
        setTags(nextTags);
        next.tags = nextTags;
      }
      if ('start_at' in changes || 'end_at' in changes) {
        const prev = next.sched;
        const nextStart = 'start_at' in changes ? (changes.start_at as string | null) : prev.start_at;
        const nextEnd = 'end_at' in changes ? (changes.end_at as string | null) : prev.end_at;
        const allDay = typeof changes.all_day === 'boolean' ? changes.all_day
          : (nextStart || nextEnd) ? (nextStart?.length ?? 0) <= 10 && (nextEnd?.length ?? 0) <= 10 : prev.all_day;
        const nextSched = { start_at: nextStart, end_at: nextEnd, all_day: allDay };
        setSched(nextSched);
        next.sched = nextSched;
      }
      setInvalid('');
      return next;
    } catch (error) {
      setInvalid(message(error));
      return null;
    }
  }

  const completion = createTaskCompletion({
    ctx: () => props.ctx,
    project: projectId,
    selected: () => tags().map(t => t.id),
    tags: () => projectTags.data() ?? [],
    spaces: () => tagSpaces.data()?.spaces ?? [],
    accept: text => { applyParsedCommands(text); },
  });

  const dirty = createMemo(() => {
    const sNow = sched();
    return !!(
      title().trim() ||
      description().trim() ||
      status() !== 'open' ||
      priority() !== 'medium' ||
      projectId() !== (initialDraft.projectId || available()[0]?.id || '') ||
      sNow.start_at !== initialSched.start_at ||
      sNow.end_at !== initialSched.end_at ||
      sNow.all_day !== initialSched.all_day ||
      recurrenceRule() !== null ||
      notificationsTouched() ||
      reminderOffsets().length > 0 ||
      autoCloseOnDue() ||
      estimatedHours().trim() ||
      assignees().length > 0 ||
      tags().length > 0 ||
      subtasks().length > 0 ||
      subtaskInput().trim() ||
      pendingFiles().length > 0
    );
  });

  function requestClose(event?: Event) {
    event?.preventDefault();
    if (busy()) return;
    if (dates()) { setDates(); return; }
    if (picker()) { setPicker(); return; }
    if (tagTarget()) { setTagTarget(); return; }
    if (dirty() && !window.confirm('入力中の変更を破棄して閉じますか？')) return;
    props.close();
  }

  createEffect(() => props.registerCancel, register => register(requestClose));
  useGuard(() => props.ctx, () => !dirty() || window.confirm('入力中の変更を破棄して閉じますか？'), dirty);

  onSettled(() => {
    titleField?.focus({ preventScroll: true });
    const target: HTMLElement = props.dialog ?? host;
    const controller = new AbortController();
    const { signal } = controller;
    target.addEventListener('dragover', event => {
      if (!event.dataTransfer?.types.includes('Files')) return;
      event.preventDefault();
      if (!busy()) setDragging(true);
    }, { signal });
    target.addEventListener('dragleave', event => {
      if (!target.contains(event.relatedTarget as Node | null)) setDragging(false);
    }, { signal });
    target.addEventListener('drop', event => {
      if (!event.dataTransfer?.files.length) return;
      event.preventDefault();
      setDragging(false);
      stageFiles(event.dataTransfer.files);
    }, { signal });
    return () => controller.abort();
  });

  createEffect(() => editingHours(), open => {
    if (open) onSettled(() => { hoursInput?.focus({ preventScroll: true }); hoursInput?.select(); });
  });

  function stageFiles(input: FileList | File[] | null | undefined) {
    if (!input?.length || busy()) return;
    const list = Array.from(input);
    setPendingFiles(prev => [...prev, ...list]);
  }

  function stagePastedImages(_view: EditorView, images: File[]) {
    setDragging(false);
    stageFiles(images);
  }

  function addSubtask() {
    const name = subtaskInput().trim();
    if (!name || busy()) return;
    setSubtasks(prev => [...prev, name]);
    setSubtaskInput('');
    onSettled(() => subtaskField?.focus({ preventScroll: true }));
  }

  function openSubtaskInline() {
    setAddingSubtask(true);
    onSettled(() => subtaskField?.focus({ preventScroll: true }));
  }

  function closeSubtaskInline() {
    setAddingSubtask(false);
    setSubtaskInput('');
    onSettled(() => {
      if (subtaskTrigger?.isConnected) subtaskTrigger.focus({ preventScroll: true });
    });
  }

  const pendingAttachmentItems = createMemo(() => pendingFiles().map((file, idx) => ({
    key: `${idx}:${file.name}:${file.size}:${file.lastModified}`,
    name: file.name,
    sizeBytes: file.size,
    file,
    isImage: isImageFile(file.name, file.type),
    metaTitle: `${file.name}（${formatBytes(file.size)}）`,
  })));

  function clearDate(field: 'start_at' | 'end_at') {
    setSched(prev => {
      const next = { ...prev, [field]: null };
      if (!next.start_at && !next.end_at) next.all_day = false;
      return next;
    });
  }

  function submit() {
    if (busy() || !props.ctx.online) return;
    setInvalid('');
    const resolved = applyParsedCommands(title());
    if (!resolved) return;
    const cleanTitle = resolved.title.trim();
    if (!cleanTitle) {
      setInvalid('タイトルを入力してください。');
      titleField?.focus({ preventScroll: true });
      return;
    }
    const rawHours = estimatedHours().trim();
    if (rawHours && (!Number.isFinite(Number(rawHours)) || Number(rawHours) < 0)) {
      setInvalid('見積工数には0以上の時間を入力してください。');
      return;
    }
    const currentSched = resolved.sched;
    const rule = recurrenceRule();
    if (rule && (!currentSched.start_at || !currentSched.end_at || (!currentSched.all_day && currentSched.start_at === currentSched.end_at))) {
      setInvalid('繰り返しにはStart DateとDue Dateの両方を指定してください。');
      return;
    }
    const pid = props.draft.parent?.project_id ?? resolved.projectId;
    const payload: Record<string, unknown> = {
      project_id: pid,
      title: cleanTitle,
      priority: resolved.priority || 'medium',
      status: resolved.status || 'open',
      ...(props.draft.parent && { parent_task_id: props.draft.parent.id }),
      ...(description().trim() && { description: description() }),
      ...(currentSched.start_at && { start_at: currentSched.start_at }),
      ...(currentSched.end_at && { end_at: currentSched.end_at }),
      ...((currentSched.start_at || currentSched.end_at) && { all_day: currentSched.all_day }),
      ...(rule && {
        recurrence_rrule: rule.rrule,
        recurrence_timezone: rule.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone,
      }),
      ...(rawHours && { estimated_hours: Number(rawHours) }),
      ...(notificationsTouched() && { notifications_enabled: notificationsEnabled() }),
      ...(autoCloseOnDue() && { auto_close_on_due: true }),
      ...(reminderOffsets().length > 0 && { reminder_offsets: reminderOffsets() }),
      ...(assignees().length > 0 && { assignee_ids: assignees().flatMap(p => p.user_id ? [p.user_id] : []) }),
      ...(resolved.tags.length > 0 && { tag_ids: resolved.tags.map(t => t.id) }),
      ...(externalAgents() !== undefined && { task_metadata: { agent_assignees: externalAgents() } }),
    };

    const queuedSubtasks = [...subtasks(), ...(subtaskInput().trim() ? [subtaskInput().trim()] : [])];
    const queuedFiles = pendingFiles();
    setUploadPercent(undefined);

    void run.createRequest(async () => {
      const created = await commit({ action: 'create', payload });
      const createdId = created.id;
      if (rule && hasAdvancedRecurrence(rule)) {
        await api('/api/tasks/' + pathId(createdId) + '/recurrence', json('PUT', rule));
      }
      for (const childTitle of queuedSubtasks) {
        const childCommit = taskOperation();
        await childCommit({
          action: 'create',
          payload: {
            project_id: pid,
            parent_task_id: createdId,
            title: childTitle,
            status: 'open',
            priority: 'medium',
          },
        });
      }
      for (const file of queuedFiles) {
        await sendFile('/api/tasks/' + pathId(createdId) + '/attachments', file, {
          progress: (_, percent) => setUploadPercent(percent),
        });
      }
      return createdId;
    }, createdId => {
      props.saved(createdId);
    });
  }

  function Picker(options: { kind: 'tags' | 'reminders' }) {
    let panel!: HTMLDivElement;
    const isTags = () => options.kind === 'tags';
    onSettled(() => showAttributePicker(panel, isTags() ? tagButton : reminderButton, () => setPicker()));
    return <div ref={panel} role="group" aria-label={isTags() ? 'タグの選択' : 'リマインダーの設定'} class={css.picker}>
      <Show when={isTags()} fallback={
        <ReminderPicker notificationsEnabled={notificationsEnabled()} reminderOffsets={reminderOffsets()}
          defaultReminder={defaultReminder()} disabled={busy()} apply={applyDraftPatch}/>
      }>
        <AttributeList task={draftTask()} field="tags" disabled={busy()} apply={applyDraftPatch}
          onSelect={(_ids, items) => setTags(items.map(item => ({ id: item.id, name: item.name, color: item.color ?? null })))}
          createTag={createDraftTag} revision={tagRev}
          manage={canManageTags() ? (tag, anchor) => setTagTarget({ task: draftTask(), tag, anchor }) : undefined}/>
      </Show>
    </div>;
  }

  function handleShortcutKey(event: KeyboardEvent) {
    if (event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.altKey) {
      event.preventDefault();
      if (!event.repeat) submit();
    }
  }

  return <div ref={host} class={[css.scroll, !props.inline && css.createScroll]} data-dragging={dragging() ? 'yes' : undefined}
    onClick={event => {
      if (menu.open && !menu.contains(event.target as Node)) menu.open = false;
    }}
    onKeyDown={event => {
      if (event.key === 'Escape' && props.inline && !event.isComposing && event.keyCode !== 229 && !event.defaultPrevented) {
        event.preventDefault();
        event.stopPropagation();
        requestClose();
      }
    }}>
    <header class={css.header}>
      <div class={css.breadcrumb}>
        <div class={css.crumbs}>
          <Show when={!props.draft.parent && projects().length > 0} fallback={
            <span class={s.link}><Icon name="projects"/>{currentProject()?.name || 'プロジェクト未選択'}</span>
          }>
            <ComboBox class={css.project} label="プロジェクト" searchLabel="プロジェクトを検索"
              value={projectId()} disabled={busy()} change={changeProject} options={projects()}/>
          </Show>
          <Show when={props.draft.parent}>{parent => <>
            <span aria-hidden="true">/</span>
            <span class={css.parentLink}><Icon name="parent"/><span>{parent().title}</span></span>
          </>}</Show>
        </div>
        <div class={css.windowActions}>
          <details class={css.menu} ref={menu}>
            <summary aria-label="タスクのその他の操作" title="タスクのその他の操作"><Icon name="more"/></summary>
            <div>
              <label class={s.inline}><input aria-label="Due Dateで自動完了" type="checkbox" disabled={busy()}
                checked={autoCloseOnDue()} onChange={e => setAutoCloseOnDue(e.currentTarget.checked)}/>Due Dateで自動完了</label>
            </div>
          </details>
          <button type="button" class={css.close} data-close-detail
            aria-label={props.draft.parent ? 'サブタスク追加を閉じる' : 'タスク作成を閉じる'}
            title="閉じる（Esc）" onClick={requestClose}><Icon name="close"/></button>
        </div>
      </div>
      <div class={css.titleSlot}>
        <textarea ref={titleField} data-autofocus class={[css.titleField, css.createTitle]} rows={1}
          aria-label="タスク名" placeholder={props.draft.parent ? 'サブタスク名を入力…' : 'タスク名を入力…'}
          maxlength="255" autocomplete="off" value={title()} disabled={busy()}
          onInput={event => {
            setTitle(event.currentTarget.value);
            if (invalid()) setInvalid('');
            completion.input(event.currentTarget);
          }}
          onKeyDown={event => {
            if (completion.key(event) || event.isComposing || event.keyCode === 229) return;
            if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.altKey) {
              event.preventDefault();
              if (!event.repeat) submit();
            } else if (event.key === 'Enter' && !event.shiftKey && !event.altKey) {
              event.preventDefault();
              if (titleCommands(event.currentTarget.value)) {
                if (!event.repeat) applyParsedCommands(event.currentTarget.value);
              }
            }
          }}
          onBlur={event => {
            completion.close();
            if (titleCommands(event.currentTarget.value)) applyParsedCommands(event.currentTarget.value);
          }}/>
        {completion.menu()}
      </div>
    </header>
    <dl class={css.grid} aria-label="タスクの属性">
      <div><dt><Icon name="status"/>ステータス</dt><dd>
        <Choice class={css.value} label="タスクのステータス" value={status()} disabled={busy()}
          options={statusOptions} onChange={setStatus}/>
      </dd></div>
      <div><dt><Icon name="people"/>担当者</dt><dd>
        <TaskAssignees ctx={props.ctx} task={draftTask()} open={picker() === 'assignees'}
          setOpen={open => setPicker(open ? 'assignees' : undefined)} command={run}
          disabled={busy()} apply={applyDraftPatch} reload={() => {}}>
          <AttributeList task={draftTask()} field="assignees" disabled={busy()} apply={applyDraftPatch}
            onSelect={(_ids, items) => setAssignees(items.map(item => ({ user_id: item.id, display_name: item.name })))}/>
        </TaskAssignees>
      </dd></div>
      <div><dt><Icon name="flag"/>優先度</dt><dd>
        <Choice class={css.value} label="タスクの優先度" value={priority()} disabled={busy()}
          options={priorityOptions} onChange={setPriority}/>
      </dd></div>
      <div><dt><Icon name="tag"/>タグ</dt><dd class={css.tagRow}>
        <Show when={tags().length}>
          <TaskTags detail task={draftTask()} active={tagTarget()} open={setTagTarget} disabled={busy()}
            manage={canManageTags()}
            detach={id => setTags(prev => prev.filter(t => t.id !== id))}/>
        </Show>
        <button ref={tagButton} type="button" class={css.addTag} title="タグを追加" aria-label="タグを追加" disabled={busy()}
          aria-expanded={picker() === 'tags' ? 'true' : 'false'} onClick={() => setPicker(picker() === 'tags' ? undefined : 'tags')}>
          <Icon name="add"/>
        </button>
        <Show when={tagTarget()} keyed>{target =>
          <TagOptions ctx={props.ctx} target={target} spaces={tagSpaces.data()?.spaces ?? []} editable={!busy()}
            close={() => setTagTarget()} reload={() => { projectTags.reload(); setTagRev(n => n + 1); }}/>
        }</Show>
      </dd></div>
      <div style={{ 'grid-column': '1 / -1' }}><dt><Icon name="calendar"/>日時</dt><dd class={css.dateRow}>
        <TaskDatePair editing={dateEditing} task={draftTask()} disabled={busy()}
          onClear={clearDate} active={dates()} open={setDates} repeat={{ rule: recurrenceRule() }}/>
      </dd></div>
      <div><dt><Icon name="notifications"/>リマインダー</dt><dd>
        <button ref={reminderButton} type="button" class={css.reminder} aria-label="リマインダーを編集" title={reminderLabel()}
          data-empty={!notificationsEnabled() ? 'true' : undefined}
          disabled={busy()} aria-expanded={picker() === 'reminders' ? 'true' : 'false'}
          onClick={() => setPicker(picker() === 'reminders' ? undefined : 'reminders')}>
          <span>{reminderLabel()}</span>
        </button>
      </dd></div>
      <div><dt><Icon name="reports"/>見積工数</dt><dd>
        <Show when={editingHours()} fallback={
          <button type="button" disabled={busy()} data-edit-field="estimated_hours"
            data-empty={!estimatedHours().trim() ? 'true' : undefined}
            title="見積工数を編集"
            onClick={() => setEditingHours(true)}>
            {estimatedHours().trim() ? estimatedHours().trim() + ' 時間' : '時間を入力'}
          </button>
        }>
          <input ref={hoursInput} data-inline-edit type="number" min="0" step="any" aria-label="見積の時間数"
            value={estimatedHours()} disabled={busy()}
            onInput={e => setEstimatedHours(e.currentTarget.value)}
            onKeyDown={e => {
              if (e.key === 'Enter' || e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setEditingHours(false); }
            }}
            onBlur={() => setEditingHours(false)}/>
        </Show>
      </dd></div>
    </dl>
    <section class={css.prose} aria-label="説明">
      <div class={css.description} data-detail-text="description" data-editable="true">
        <DescriptionEditor value={description()} locked={busy()}
          focus={() => {}} change={setDescription} compose={() => {}} composed={setDescription}
          key={handleShortcutKey} blur={() => {}} images={stagePastedImages}/>
      </div>
    </section>
    <Show when={!props.draft.parent}>
      <section class={css.section} aria-label="サブタスク">
        <SectionHeader icon="subtasks" title="サブタスク" count={subtasks().length}/>
        <Show when={subtasks().length > 0}>
          <div class={css.subtaskList}>
            <For each={subtasks()}>{(item, index) =>
              <div class={css.subtaskItem}>
                <span class={css.subtaskCheckStatic} aria-hidden="true"><span class={css.completeBox}/></span>
                <span class={css.subtaskTitle}>{item}</span>
                <IconButton icon="remove" danger label={item + ' を削除'} title="削除"
                  disabled={busy()} onClick={() => setSubtasks(prev => prev.filter((_, i) => i !== index()))}/>
              </div>}
            </For>
          </div>
        </Show>
        <Show when={addingSubtask()} fallback={
          <AddRow ref={el => { subtaskTrigger = el; }} label="サブタスクを追加"
            disabled={busy()} onClick={openSubtaskInline}/>
        }>
          <div class={css.subtaskInlineForm}>
            <input ref={el => { subtaskField = el; }} type="text" aria-label="サブタスク名" maxlength={255}
              placeholder="サブタスク名を入力…（Enterで追加）"
              value={subtaskInput()} disabled={busy()}
              onInput={e => setSubtaskInput(e.currentTarget.value)}
              onCompositionStart={() => setSubtaskComposing(true)}
              onCompositionEnd={e => { setSubtaskComposing(false); setSubtaskInput(e.currentTarget.value); }}
              onKeyDown={e => {
                if (e.isComposing || subtaskComposing() || e.keyCode === 229) return;
                if (e.key === 'Escape') {
                  e.preventDefault();
                  e.stopPropagation();
                  closeSubtaskInline();
                } else if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey && !e.altKey) {
                  e.preventDefault();
                  if (!e.repeat) addSubtask();
                } else handleShortcutKey(e);
              }}/>
            <button type="button" class={css.iconBtn} data-cancel-form
              aria-label="サブタスク入力を閉じる" title="閉じる（Esc）"
              disabled={busy()} onClick={closeSubtaskInline}>
              <Icon name="close"/>
            </button>
          </div>
        </Show>
      </section>
    </Show>
    <section class={css.section} aria-label="添付ファイル">
      <SectionHeader icon="paperclip" title="添付ファイル" count={pendingFiles().length}/>
      <input ref={upload} multiple hidden type="file" aria-label="添付ファイルを選択" onChange={e => {
        stageFiles(e.currentTarget.files); e.currentTarget.value = '';
      }}/>
      <AttachmentGrid items={pendingAttachmentItems()} canAdd={true} canRemove={true} busy={busy()}
        onAdd={() => upload.click()}
        onRemove={key => {
          const idx = pendingAttachmentItems().findIndex(item => item.key === key);
          if (idx >= 0) setPendingFiles(prev => prev.filter((_, i) => i !== idx));
        }}/>
    </section>
    <div class={css.footer}>
      <button type="button" disabled={busy()} onClick={requestClose}>キャンセル</button>
      <button type="button" class="primary" disabled={busy() || !props.ctx.online}
        title="Ctrl＋Enter / ⌘＋Enter" aria-keyshortcuts="Control+Enter Meta+Enter" onClick={submit}>
        {busy() ? uploadPercent() === undefined ? '作成中…' : '添付を送信中… ' + uploadPercent() + '%' : '作成'}
      </button>
    </div>
    <Show when={picker() === 'tags' || picker() === 'reminders'}>
      <Picker kind={picker() as 'tags' | 'reminders'}/>
    </Show>
    <Show when={dates()} keyed>{target =>
      <TaskDatePicker editing={dateEditing} ctx={props.ctx} target={target} close={() => setDates()}
        draft={{
          apply: next => setSched(next),
          rule: recurrenceRule(),
          saveRule: rule => setRecurrenceRule(rule),
        }}/>
    }</Show>
    <Show when={dragging()}><div class={css.drop}>ファイルをドロップして添付</div></Show>
  </div>;
}
