import { createMemo, createSignal, createUniqueId, For, onSettled, Show } from 'solid-js';
import type { components } from '../../openapi';
import { message, type ScreenProps } from '../../platform';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { createQuery } from '../operations/async';
import { rowActivation } from '../../shell/rowActivation';
import { stateName } from './opportunities/business';
import { modelLabel } from '../modelAvailability';
import { assigneeName, brief, cardWords, type CardStatus } from '../operations/domain';
import { Status } from '../operations/shared';
import d from './AppDetail.module.css';

type WorkItem = components['schemas']['WorkItem'];
type ChatChoices = components['schemas']['ChatChoices'];
type ChatDetail = components['schemas']['ChatDetail'];

const externalStates: Record<string, { label: string; status: string; ended: boolean }> = {
  working: { label: '作業中', status: 'running', ended: false },
  implemented: { label: '実装済み', status: 'running', ended: false },
  awaiting_integration: { label: '反映待ち', status: 'waiting', ended: false },
  awaiting_cleanup: { label: '片付け待ち', status: 'waiting', ended: false },
  done: { label: '完了', status: 'succeeded', ended: true },
  investigation_only: { label: '調査のみ', status: 'succeeded', ended: true },
  no_change_needed: { label: '変更不要', status: 'succeeded', ended: true },
  cancelled: { label: '中止', status: 'cancelled', ended: true },
};

const taskEndedStates = new Set(['closed', 'done', 'completed', 'cancelled', 'canceled', 'archived']);

function taskStatusInfo(status?: string | null) {
  const key = (status ?? '').toLowerCase();
  if (key === 'closed' || key === 'done' || key === 'completed') return { label: '完了', status: 'succeeded', ended: true };
  if (key === 'in_progress') return { label: stateName('in_progress'), status: 'running', ended: false };
  if (key === 'cancelled' || key === 'canceled') return { label: stateName('cancelled'), status: 'cancelled', ended: true };
  if (key === 'open') return { label: '未着手', status: 'queued', ended: false };
  return { label: stateName(status), status: key || 'unknown', ended: taskEndedStates.has(key) };
}

function cardStatusInfo(status: string, state: string) {
  if (Object.hasOwn(cardWords, status)) {
    const typed = status as CardStatus;
    const tone = status === 'done' ? 'succeeded' : status;
    return { label: cardWords[typed], status: tone, ended: !['queued', 'running', 'blocked'].includes(typed) };
  }
  const fallback = externalStates[state];
  if (fallback) return fallback;
  return { label: stateName(status || state), status: status || state, ended: ['done', 'succeeded', 'failed', 'cancelled', 'canceled'].includes(status) };
}

interface ProjectedWork {
  key: string;
  title: string;
  statusValue: string;
  statusLabel: string;
  assignee: string;
  summary: string;
  ended: boolean;
  open?: () => void;
}

function projectRows(items: readonly WorkItem[], screen: ScreenProps): ProjectedWork[] {
  const rows: ProjectedWork[] = [];
  for (const item of items) {
    for (const card of item.cards ?? []) {
      const info = cardStatusInfo(card.status, card.state);
      rows.push({
        key: 'card:' + card.id,
        title: card.title || item.title || '無題のチャット',
        statusValue: info.status,
        statusLabel: info.label,
        assignee: assigneeName(card.agent_name),
        summary: brief(card.result_summary || card.reason),
        ended: info.ended,
        open: () => screen.navigate('work', card.id),
      });
    }
    for (const ext of item.external_work ?? []) {
      const info = externalStates[ext.state] ?? {
        label: stateName(ext.state),
        status: ext.state,
        ended: ['done', 'cancelled', 'investigation_only', 'no_change_needed'].includes(ext.state),
      };
      rows.push({
        key: 'ext:' + ext.id,
        title: item.title || ext.branch || '外部作業',
        statusValue: info.status,
        statusLabel: info.label,
        assignee: assigneeName(ext.agent_name),
        summary: brief(ext.summary || ext.branch),
        ended: info.ended,
        ...(item.task_id ? { open: () => screen.navigate('tasks', item.task_id!) } : {}),
      });
    }
    if (!(item.cards?.length) && !(item.external_work?.length) && item.task_id) {
      const info = taskStatusInfo(item.task_status);
      rows.push({
        key: 'task:' + item.task_id,
        title: item.title || '無題のタスク',
        statusValue: info.status,
        statusLabel: info.label,
        assignee: '',
        summary: '',
        ended: info.ended,
        open: () => screen.navigate('tasks', item.task_id!),
      });
    }
  }
  return rows;
}

function buildChatTitle(targetName: string, bodyText: string) {
  const firstLine = bodyText.split(/\r?\n/).map(line => line.trim()).find(Boolean) ?? '';
  const clipped = firstLine.length > 80 ? firstLine.slice(0, 79) + '…' : firstLine;
  const prefix = targetName.trim();
  const title = prefix ? `${prefix}: ${clipped}` : clipped;
  return title.length > 255 ? title.slice(0, 254) + '…' : title;
}

function buildChatBody(bodyText: string, targetName: string, appId?: string | null) {
  const trimmed = bodyText.trim();
  const target = appId
    ? `対象アプリ: ${targetName} (ID: ${appId})`
    : `対象リポジトリ: ${targetName}`;
  return `${trimmed}\n\n${target}`;
}

export function AppDevelopment(props: {
  screen: ScreenProps;
  targetName: string;
  appId?: string | null | undefined;
  projectId?: string | undefined;
  notOwner?: boolean | undefined;
  folder?: string | null | undefined;
  folderLoading?: boolean | undefined;
  folderUnavailableReason?: string | undefined;
  onRetryFolder?: (() => void) | undefined;
  canDevelop: boolean;
  archived?: boolean | undefined;
  items?: readonly WorkItem[] | undefined;
  itemsLoading?: boolean | undefined;
  itemsError?: string | undefined;
  itemsUnavailableReason?: string | undefined;
  onRetryItems?: (() => void) | undefined;
  onSubmitted?: (() => void) | undefined;
}) {
  const draftKey = () => 'apps:dev:' + (props.appId || props.targetName);
  const draft = createDraft({
    key: draftKey,
    actor: () => props.screen.user?.id,
    initial: () => ({ body: '', assignee: '' }),
    isEmpty: v => !v.body.trim() && !v.assignee,
  });
  const body = () => draft.value().body;
  const assignee = () => draft.value().assignee;
  const setAssignee = (next: string) => draft.set(prev => ({ ...prev, assignee: next }));
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [createdChat, setCreatedChat] = createSignal<ChatDetail>();
  const requestInputId = createUniqueId();
  let disposed = false;
  onSettled(() => () => { disposed = true; });

  const showComposer = createMemo(() => !!props.screen.work && props.canDevelop && !props.archived && !props.notOwner);
  const row = rowActivation();

  const choices = createQuery<ChatChoices>(() => showComposer() && props.screen.online ? 'choices' : undefined,
    () => props.screen.work!.api.choices());

  const resolvedFolder = () => (props.folder ?? '').trim();
  const folderMissing = () => !props.folderLoading && !resolvedFolder();
  const canSubmit = () =>
    showComposer() &&
    !choices.data()?.members.some(row => row.id === assignee() && row.disabled_by) &&
    props.screen.online &&
    !busy() &&
    !props.folderLoading &&
    !!resolvedFolder() &&
    !!body().trim();

  function updateBody(next: string) {
    draft.set(prev => ({ ...prev, body: next }));
    if (error()) setError('');
  }

  async function submit() {
    if (!canSubmit()) return;
    const trimmed = body().trim();
    const folder = resolvedFolder();
    if (!trimmed || !folder) return;

    const savedActor = props.screen.user?.id;
    const savedKey = draftKey();

    setBusy(true);
    setError('');
    setCreatedChat(undefined);
    try {
      const chat = await props.screen.work!.start({
        title: buildChatTitle(props.targetName, trimmed),
        text: buildChatBody(trimmed, props.targetName, props.appId),
        folder,
        ...(props.projectId && {project_id: props.projectId}),
        ...(assignee() && {assignee: assignee()}),
      });
      deleteDraft('session', savedActor, savedKey);
      if (disposed) return;
      draft.clear();
      setCreatedChat(chat);
      props.onSubmitted?.();
    } catch (reason) {
      if (!disposed) setError(message(reason));
    } finally {
      if (!disposed) setBusy(false);
    }
  }

  function onComposerKeyDown(e: KeyboardEvent) {
    if (e.isComposing || e.keyCode === 229) return;
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      void submit();
    }
  }

  const projected = createMemo(() => projectRows(props.items ?? [], props.screen));
  const activeRows = createMemo(() => projected().filter(item => !item.ended));
  const endedRows = createMemo(() => projected().filter(item => item.ended));
  const [endedManual, setEndedManual] = createSignal<boolean>();
  const endedOpen = () => endedManual() ?? activeRows().length === 0;

  function renderWorkRow(item: ProjectedWork) {
    const content = (
      <>
        <Status value={item.statusValue} text={item.statusLabel} />
        <div class={d.workMain}>
          <span class={d.workTitle}>{item.title}</span>
          <Show when={item.summary}>
            <span class={d.workSummary}>{item.summary}</span>
          </Show>
        </div>
        <Show when={item.assignee}>
          <span class={d.workMeta}>{item.assignee}</span>
        </Show>
      </>
    );
    return (
      <Show
        when={item.open}
        fallback={<div class={d.workRow}>{content}</div>}
      >
        {open => (
          <button
            type="button"
            class={d.workRow}
            onPointerDown={row.down}
            onClick={e => { if (row.activate(e)) open()(); }}
          >
            {content}
          </button>
        )}
      </Show>
    );
  }

  return (
    <div class={d.devLayout}>
      <Show
        when={!props.notOwner}
        fallback={<Show when={props.screen.work}><p class="muted">開発の依頼権限なし</p></Show>}
      >
      <Show when={showComposer()}>
        <section class={d.composer} aria-label="開発の依頼">
          <label class={d.composerLabel} for={requestInputId}>AoiDotsに頼む</label>
          <DraftNotice
            resumed={draft.resumed()}
            disabled={busy()}
            onDiscard={() => { draft.discard(); setError(''); }}
          />
          <div class={d.composerBox}>
            <textarea
              id={requestInputId}
              class={d.composerTextarea}
              rows={2}
              disabled={busy() || !props.screen.online || folderMissing()}
              value={body()}
              onInput={e => updateBody(e.currentTarget.value)}
              onKeyDown={onComposerKeyDown}
            />
            <div class={d.composerFooter}>
              <span class={d.composerHint}>
                {!props.screen.online
                  ? 'オフライン中は依頼を送れません。'
                  : 'Ctrl+Enter で送信'}
              </span>
              <div class={d.composerControls}>
                <label class={d.assigneeLabel}>
                  担当
                  <select
                    class={d.assigneeSelect}
                    aria-label="担当"
                    value={assignee()}
                    disabled={busy() || !props.screen.online || folderMissing()}
                    onChange={e => setAssignee(e.currentTarget.value)}
                  >
                    <option value="">自動</option>
                    <For each={choices.data()?.members.filter(row => !row.disabled_by || row.id === assignee()) ?? []}>
                      {item => <option value={item.id} disabled={!!item.disabled_by} selected={item.id === assignee()}>{modelLabel(item.label, item.disabled_by)}</option>}
                    </For>
                  </select>
                </label>
                <button
                  type="button"
                  class="primary"
                  disabled={!canSubmit()}
                  onClick={() => void submit()}
                >
                  {busy() ? '送信中…' : 'チャットで頼む'}
                </button>
              </div>
            </div>
          </div>
          <Show when={folderMissing()}>
            <div class="read-error">
              <p class={d.composerReason} role="status">
                {props.folderUnavailableReason || 'このアプリの作業フォルダを確認できないため、ここからは依頼できません。'}
              </p>
              <Show when={props.onRetryFolder}>
                {retry => <button type="button" class="outline" onClick={() => retry()()}>再試行</button>}
              </Show>
            </div>
          </Show>
          <Show when={choices.error()}>
            <p role="alert">{choices.error()}<button type="button" class="outline" disabled={choices.busy()} onClick={choices.reload}>再試行</button></p>
          </Show>
          <Show when={error()}>
            <p role="alert">{error()}</p>
          </Show>
          <Show when={createdChat()}>
            {chat => (
              <div class={d.composerNotice} role="status">
                <span>チャットを始めました。</span>
                <button
                  type="button"
                  class={d.projectLink}
                  onClick={() => props.screen.navigate('work', chat().id)}
                >
                  チャットを開く
                </button>
              </div>
            )}
          </Show>
        </section>
      </Show>

      <Show when={!folderMissing() || !showComposer()}>
        <section class={d.section} aria-label="作業">
          <div class={d.sectionBar}>
            <h3 class={d.sectionTitle}>
              作業
              <Show when={!folderMissing() && (!props.itemsLoading || projected().length > 0) && !props.itemsError && !props.itemsUnavailableReason}>
                <span class={d.sectionCount}>{projected().length}件</span>
              </Show>
            </h3>
          </div>
          <Show
            when={!folderMissing()}
            fallback={
              <div class="read-error">
                <p class="muted" role="status">
                  {props.folderUnavailableReason || 'このアプリの作業フォルダを確認できないため、ここからは依頼できません。'}
                </p>
                <Show when={props.onRetryFolder}>
                  {retry => <button type="button" class="outline" onClick={() => retry()()}>再試行</button>}
                </Show>
              </div>
            }
          >
            <Show
              when={!props.itemsUnavailableReason}
              fallback={<p class="muted">{props.itemsUnavailableReason}</p>}
            >
              <Show
                when={!props.itemsError}
                fallback={
                  <div class="read-error">
                    <p role="alert">{props.itemsError}</p>
                    <Show when={props.onRetryItems}>
                      {retry => <button type="button" class="outline" onClick={() => retry()()}>再試行</button>}
                    </Show>
                  </div>
                }
              >
                <Show
                  when={!props.itemsLoading || projected().length > 0}
                  fallback={<p class="muted" role="status">作業を読み込み中…</p>}
                >
                  <Show
                    when={projected().length > 0}
                    fallback={<p class="muted">まだ作業はありません。</p>}
                  >
                    <Show when={activeRows().length > 0}>
                      <div class={d.workList}>
                        <For each={activeRows()}>{renderWorkRow}</For>
                      </div>
                    </Show>
                    <Show when={endedRows().length > 0}>
                      <details
                        class={d.endedDetails}
                        open={endedOpen()}
                        onToggle={e => {
                          const next = e.currentTarget.open;
                          if (next !== endedOpen()) setEndedManual(next);
                        }}
                      >
                        <summary>終わった作業 {endedRows().length}件</summary>
                        <div class={d.workList}>
                          <For each={endedRows()}>{renderWorkRow}</For>
                        </div>
                      </details>
                    </Show>
                  </Show>
                </Show>
              </Show>
            </Show>
          </Show>
        </section>
      </Show>
      </Show>
    </div>
  );
}
