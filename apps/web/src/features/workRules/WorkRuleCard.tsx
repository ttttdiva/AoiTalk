import { createMemo, createSignal, For, Show } from 'solid-js';
import { message } from '../../platform';
import { confirmWorkRuleProposal, rejectWorkRuleProposal, undoWorkRuleProposal } from './api';
import type { WorkRuleOperation, WorkRuleProposalPayload, WorkRuleScopeKind } from './types';
import css from './workRuleCard.module.css';

const OPERATION_LABELS: Record<WorkRuleOperation, string> = {
  add: 'ルール追加',
  update: 'ルール変更・統合',
  delete: 'ルール削除',
};

const SCOPE_OPTIONS: Array<{ value: WorkRuleScopeKind; label: string }> = [
  { value: 'global', label: '全体' },
  { value: 'project', label: 'プロジェクト' },
  { value: 'file_type', label: 'ファイル種別' },
  { value: 'work_type', label: '作業種別' },
];

export interface WorkRuleCardProps {
  proposal: WorkRuleProposalPayload;
  disabled?: boolean | undefined;
  onUpdated?: ((proposal: WorkRuleProposalPayload) => void) | undefined;
}

export function WorkRuleCard(props: WorkRuleCardProps) {
  const [override, setOverride] = createSignal<WorkRuleProposalPayload | undefined>(undefined);
  const current = createMemo(() => {
    const local = override();
    return local && local.proposal_id === props.proposal.proposal_id ? local : props.proposal;
  });
  const [editing, setEditing] = createSignal(false);
  const [draftText, setDraftText] = createSignal('');
  const [draftScope, setDraftScope] = createSignal<WorkRuleScopeKind>('global');
  const [draftFileType, setDraftFileType] = createSignal('');
  const [draftWorkType, setDraftWorkType] = createSignal('');
  const [draftStoragePath, setDraftStoragePath] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');

  function applyUpdate(next: WorkRuleProposalPayload) {
    setOverride(next);
    setEditing(false);
    setError('');
    props.onUpdated?.(next);
  }

  async function handleConfirm(edited: boolean) {
    if (busy() || props.disabled) return;
    const item = current();
    const text = edited ? draftText().trim() : item.rule_text;
    if (edited && !text) {
      setError('ルールの文面を入力してください。');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const scopeKind = draftScope();
      const storage = edited ? (draftStoragePath().trim() || null) : item.storage_path ?? null;
      const res = await confirmWorkRuleProposal(item.proposal_id, edited
        ? {
            rule_text: text,
            scope_kind: scopeKind,
            project_id: scopeKind === 'project' ? (item.project_id ?? null) : null,
            file_type: scopeKind === 'file_type' ? (draftFileType().trim() || null) : null,
            work_type: scopeKind === 'work_type' ? (draftWorkType().trim() || null) : null,
            storage_path: storage,
          }
        : undefined);
      applyUpdate({
        ...res.proposal,
        confirmation_text: res.proposal.confirmation_text ?? res.confirmation_text,
      });
    } catch (err) {
      setError(message(err) || 'ルールの確定に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  async function handleReject() {
    if (busy() || props.disabled) return;
    setBusy(true);
    setError('');
    try {
      const res = await rejectWorkRuleProposal(current().proposal_id);
      applyUpdate(res.proposal);
    } catch (err) {
      setError(message(err) || '却下に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  async function handleUndo() {
    if (busy() || props.disabled) return;
    setBusy(true);
    setError('');
    try {
      const res = await undoWorkRuleProposal(current().proposal_id);
      applyUpdate(res.proposal);
    } catch (err) {
      setError(message(err) || '元に戻す処理に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  function startEdit() {
    const item = current();
    setDraftText(item.rule_text);
    setDraftScope(item.scope_kind);
    setDraftFileType(item.file_type ?? '');
    setDraftWorkType(item.work_type ?? '');
    setDraftStoragePath(item.storage_path ?? '');
    setError('');
    setEditing(true);
  }

  const opLabel = () => OPERATION_LABELS[current().operation] ?? '仕事ルール';

  return (
    <section
      class={css.card}
      data-testid="work-rule-card"
      data-proposal-id={current().proposal_id}
      data-status={current().status}
      aria-label={`仕事のルール確認: ${opLabel()}`}
    >
      <div class={css.header}>
        <span class={css.opBadge} data-op={current().operation}>{opLabel()}</span>
        <span class={css.scopeBadge}>{current().scope_label || current().scope_kind}</span>
        <Show when={current().status === 'confirmed'}>
          <span class={css.statusBadge}>確定済み</span>
        </Show>
        <Show when={current().status === 'rejected'}>
          <span class={css.statusBadge}>見送り</span>
        </Show>
        <Show when={current().status === 'reverted'}>
          <span class={css.statusBadge}>取り消し済み</span>
        </Show>
      </div>

      <Show when={current().previous_rule_text || current().conflict_summary}>
        <div class={css.metaBox}>
          <Show when={current().conflict_summary}>
            <div><span class={css.metaLabel}>既存ルールとの整理</span>{current().conflict_summary}</div>
          </Show>
          <Show when={current().previous_rule_text}>
            <div><span class={css.metaLabel}>変更前</span><span class={css.previousText}>{current().previous_rule_text}</span></div>
          </Show>
        </div>
      </Show>

      <Show when={!editing()} fallback={
        <div class={css.editor}>
          <label class={css.field}>
            <span>ルール文面</span>
            <textarea
              class={css.textarea}
              value={draftText()}
              disabled={busy()}
              onInput={e => setDraftText(e.currentTarget.value)}
            />
          </label>
          <div class={css.editorRow}>
            <label class={css.field}>
              <span>適用範囲</span>
              <select
                class={css.select}
                value={draftScope()}
                disabled={busy()}
                onChange={e => setDraftScope(e.currentTarget.value as WorkRuleScopeKind)}
              >
                <For each={SCOPE_OPTIONS} keyed={o => o.value}>{opt => <option value={opt().value}>{opt().label}</option>}</For>
              </select>
            </label>
            <label class={css.field}>
              <span>保存先フォルダ（任意）</span>
              <input
                type="text"
                class={css.input}
                value={draftStoragePath()}
                disabled={busy()}
                onInput={e => setDraftStoragePath(e.currentTarget.value)}
              />
            </label>
          </div>
          <Show when={draftScope() === 'file_type'}>
            <label class={css.field}>
              <span>ファイル種別</span>
              <input
                type="text"
                class={css.input}
                value={draftFileType()}
                disabled={busy()}
                onInput={e => setDraftFileType(e.currentTarget.value)}
              />
            </label>
          </Show>
          <Show when={draftScope() === 'work_type'}>
            <label class={css.field}>
              <span>作業種別</span>
              <input
                type="text"
                class={css.input}
                value={draftWorkType()}
                disabled={busy()}
                onInput={e => setDraftWorkType(e.currentTarget.value)}
              />
            </label>
          </Show>
          <div class={css.actions}>
            <button type="button" class={css.primary} disabled={busy() || props.disabled} onClick={() => void handleConfirm(true)}>
              {busy() ? '保存中…' : 'この内容で確定'}
            </button>
            <button type="button" class={css.secondary} disabled={busy()} onClick={() => { setEditing(false); setError(''); }}>
              キャンセル
            </button>
          </div>
        </div>
      }>
        <p class={css.ruleBody}>{current().rule_text}</p>
        <Show when={current().storage_path}>
          <div class={css.pathRow}>
            <span>保存先:</span>
            <code class={css.pathCode}>{current().storage_path}</code>
          </div>
        </Show>
      </Show>

      <Show when={current().status === 'pending' && !editing()}>
        <div class={css.actions}>
          <button type="button" class={css.primary} disabled={busy() || props.disabled} onClick={() => void handleConfirm(false)}>
            {busy() ? '処理中…' : 'はい'}
          </button>
          <button type="button" class={css.secondary} disabled={busy() || props.disabled} onClick={() => void handleReject()}>
            いいえ
          </button>
          <Show when={current().operation !== 'delete'}>
            <button type="button" class={css.ghost} disabled={busy() || props.disabled} onClick={startEdit}>
              文面を直す
            </button>
          </Show>
        </div>
      </Show>

      <Show when={current().status === 'confirmed'}>
        <p class={css.confirmation}>{current().confirmation_text || '仕事のルールを保存しました。'}</p>
        <Show when={current().can_undo}>
          <div class={css.actions}>
            <button type="button" class={css.secondary} disabled={busy() || props.disabled} onClick={() => void handleUndo()}>
              {busy() ? '取り消し中…' : '元に戻す'}
            </button>
          </div>
        </Show>
      </Show>

      <Show when={current().status === 'rejected'}>
        <p class={css.mutedStatus}>保存しませんでした。</p>
      </Show>

      <Show when={current().status === 'reverted'}>
        <p class={css.mutedStatus}>直前の変更を元に戻しました。</p>
      </Show>

      <Show when={error()}>
        <p class={css.error} role="alert">{error()}</p>
      </Show>
    </section>
  );
}
