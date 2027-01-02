import { createSignal, onSettled, Show, untrack } from 'solid-js';
import { Choice } from '../../Choice';
import { Icon } from '../../Icon';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { showModal } from '../../shell/layers';
import { Read } from '../../shell/Read';
import type { App } from './AppPackage';
import styles from './register.module.css';

const base = '/api/apps';

const visibilityOptions = [
  { value: 'private', label: '非公開' },
  { value: 'public', label: '公開' },
] as const;

export function NewAppDialog(props: {
  screen: ScreenProps;
  defaultProjectId?: string | undefined;
  opener?: HTMLElement | null | undefined;
  onDone: () => void;
  onClose: () => void;
}) {
  const initialProject = untrack(() => props.defaultProjectId ?? '');
  const draftKey = () => 'apps:new:' + (initialProject || 'global');
  const draft = createDraft({
    key: draftKey,
    actor: () => props.screen.user?.id,
    initial: () => ({
      name: '',
      description: '',
      visibility: 'private' as 'private' | 'public',
      projectId: initialProject,
    }),
    isEmpty: v =>
      !v.name.trim() &&
      !v.description.trim() &&
      v.visibility === 'private' &&
      v.projectId === initialProject,
  });
  const name = () => draft.value().name;
  const description = () => draft.value().description;
  const visibility = () => draft.value().visibility;
  const projectId = () => draft.value().projectId;
  const setName = (v: string) => draft.set(prev => ({ ...prev, name: v }));
  const setDescription = (v: string) => draft.set(prev => ({ ...prev, description: v }));
  const setVisibility = (v: 'private' | 'public') => draft.set(prev => ({ ...prev, visibility: v }));
  const setProjectId = (v: string) => draft.set(prev => ({ ...prev, projectId: v }));
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');

  let dialog!: HTMLDialogElement;
  let nameInput!: HTMLInputElement;
  let closed = false;
  let disposed = false;
  const fallbackOpener = document.activeElement instanceof HTMLElement ? document.activeElement : null;

  function finishClose(restoreFocus: boolean) {
    if (closed) return;
    closed = true;
    if (dialog?.open) dialog.close();
    props.onClose();
    if (restoreFocus) {
      const target = props.opener ?? fallbackOpener;
      if (target && target.isConnected) {
        onSettled(() => target.focus({ preventScroll: true }));
      }
    }
  }

  function requestClose() {
    if (busy()) return;
    finishClose(true);
  }

  onSettled(() => {
    if (dialog && !dialog.open) showModal(dialog, 'modal');
    nameInput?.focus({ preventScroll: true });
    return () => {
      disposed = true;
      if (dialog?.open) dialog.close();
    };
  });

  async function submit(e: Event) {
    e.preventDefault();
    if (busy() || !props.screen.online || !name().trim()) return;
    const savedActor = props.screen.user?.id;
    const savedKey = draftKey();
    setBusy(true);
    setError('');
    try {
      const scope = projectId().trim() || undefined;
      const payload: Record<string, unknown> = {
        name: name().trim(),
        description: description(),
        visibility: visibility(),
        ...(scope ? { origin_project_id: scope } : {}),
      };
      const result = await api<{ app: App }>(base, json('POST', payload));
      if (!result.app?.id) throw new ApiError(502, '作成結果を確認できませんでした。');
      deleteDraft('session', savedActor, savedKey);
      if (disposed) return;
      draft.clear();
      setBusy(false);
      props.onDone();
      finishClose(false);
      props.screen.navigate('apps', result.app.id, scope);
    } catch (reason) {
      if (!disposed) {
        setError(message(reason));
        setBusy(false);
      }
    }
  }

  return (
    <dialog
      ref={dialog}
      class={styles.modalDialog}
      aria-label="新しいアプリ"
      onCancel={e => {
        e.preventDefault();
        requestClose();
      }}
    >
      <div class={styles.dialogBody}>
        <header class={styles.dialogHeader}>
          <h2>新しいアプリ</h2>
          <button
            type="button"
            class="icon"
            aria-label="閉じる"
            title="閉じる"
            disabled={busy()}
            onClick={requestClose}
          >
            <Icon name="close" />
          </button>
        </header>

        <form class={styles.formBare} onSubmit={submit}>
          <DraftNotice
            resumed={draft.resumed()}
            disabled={busy()}
            onDiscard={() => { draft.discard(); setError(''); }}
          />
          <label class={styles.field}>
            <span class={styles.fieldLabel}>アプリ名</span>
            <input
              ref={nameInput}
              name="name"
              required
              maxlength={255}
              autocomplete="off"
              disabled={busy()}
              value={name()}
              onInput={e => setName(e.currentTarget.value)}
            />
          </label>

          <label class={styles.field}>
            <span class={styles.fieldLabel}>説明（任意）</span>
            <textarea
              name="description"
              rows={3}
              disabled={busy()}
              value={description()}
              onInput={e => setDescription(e.currentTarget.value)}
            />
          </label>

          <div class={styles.rowTwo}>
            <div class={styles.field}>
              <span class={styles.fieldLabel}>公開設定</span>
              <Choice
                label="公開設定"
                class={styles.choiceField}
                value={visibility()}
                options={visibilityOptions}
                disabled={busy()}
                onChange={value => setVisibility(value === 'public' ? 'public' : 'private')}
              />
            </div>

            <div class={styles.field}>
              <span class={styles.fieldLabel}>所属プロジェクト（任意）</span>
              <Read<{ projects: { id: string; name: string }[] }> path="/api/projects">
                {data => (
                  <ComboBox
                    label="所属プロジェクト"
                    class={styles.comboFull}
                    value={projectId()}
                    disabled={busy()}
                    placeholder="指定しない"
                    options={[
                      { value: '', label: '指定しない' },
                      ...data.projects.map(project => ({
                        value: project.id,
                        label: project.name,
                        icon: 'projects' as const,
                      })),
                    ]}
                    change={setProjectId}
                  />
                )}
              </Read>
            </div>
          </div>

          <Show when={error()}><p role="alert">{error()}</p></Show>

          <div class={styles.actions}>
            <button type="button" class="outline" disabled={busy()} onClick={requestClose}>
              キャンセル
            </button>
            <button
              type="submit"
              class="primary"
              disabled={busy() || !props.screen.online || !name().trim()}
            >
              {busy() ? '作成中…' : '作成する'}
            </button>
          </div>
        </form>
      </div>
    </dialog>
  );
}
