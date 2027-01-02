import { createEffect, createMemo, createSignal, For, Match, onSettled, Show, Switch, untrack } from 'solid-js';
import type { components } from '../../openapi';
import { Choice } from '../../Choice';
import { Icon } from '../../Icon';
import { api, ApiError, json, message, type ScreenProps } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { showModal } from '../../shell/layers';
import { Read } from '../../shell/Read';
import type { App } from './AppPackage';
import { ProjectSourcePicker } from './ProjectSourcePicker';
import {
  applySourceImport,
  formatRejectedNotice,
  inferSourceUploadName,
  previewSourceImport,
  SourceFilesInput,
  type SourceFileEntry,
} from './SourceFilesInput';
import styles from './register.module.css';

type Repository = components['schemas']['RepositoryResponse'];

export type RegisterSource = 'folder' | 'project' | 'upload';

const base = '/api/apps';

const visibilityOptions = [
  { value: 'private', label: '非公開' },
  { value: 'public', label: '公開' },
] as const;

export function normalizeLocalPath(raw: string): string {
  const trimmed = raw.trim();
  if (
    trimmed.length >= 2 &&
    ((trimmed.startsWith('"') && trimmed.endsWith('"')) ||
      (trimmed.startsWith("'") && trimmed.endsWith("'")))
  ) {
    return trimmed.slice(1, -1).trim();
  }
  return trimmed;
}

export function inferAppName(pathOrName: string, isDirectory = false): string {
  const normalized = pathOrName.replaceAll('\\', '/').replace(/\/+$/, '');
  const baseName = normalized.split('/').pop() ?? normalized;
  if (!baseName) return '';
  if (isDirectory) return baseName;
  const dot = baseName.lastIndexOf('.');
  if (dot > 0) return baseName.slice(0, dot);
  return baseName;
}

export function RegisterAppDialog(props: {
  screen: ScreenProps;
  initialSource?: RegisterSource | undefined;
  defaultProjectId?: string | undefined;
  opener?: HTMLElement | null | undefined;
  onDone: () => void;
  onNotice?: (appId: string, text: string) => void;
  onClose: () => void;
}) {
  const isAdmin = () => props.screen.user?.role === 'admin';
  const initialProject = untrack(() => props.defaultProjectId ?? '');
  const initialSource = untrack(() => (props.initialSource === 'folder' && !isAdmin() ? undefined : props.initialSource));
  const draftKey = () => 'apps:register:' + (initialProject || 'global');
  const draft = createDraft<{
    source: RegisterSource | undefined;
    repoPath: string;
    isParent: boolean;
    projectId: string;
    sourcePath: string;
    name: string;
    nameEdited: boolean;
    description: string;
    visibility: 'private' | 'public';
  }>({
    key: draftKey,
    actor: () => props.screen.user?.id,
    initial: () => ({
      source: initialSource,
      repoPath: '',
      isParent: false,
      projectId: initialProject,
      sourcePath: '',
      name: '',
      nameEdited: false,
      description: '',
      visibility: 'private',
    }),
    isEmpty: v =>
      !v.repoPath.trim() &&
      !v.sourcePath.trim() &&
      !v.name.trim() &&
      !v.description.trim() &&
      !v.isParent &&
      v.visibility === 'private' &&
      v.projectId === initialProject,
  });
  const source = () => draft.value().source;
  const setSource = (v: RegisterSource | undefined) => draft.set(prev => ({ ...prev, source: v }));
  const shouldClearFolder = createMemo(() => !isAdmin() && source() === 'folder');
  createEffect(
    shouldClearFolder,
    shouldClear => { if (shouldClear) setSource(undefined); },
  );
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');

  // Folder (repository) state
  const repoPath = () => draft.value().repoPath;
  const setRepoPath = (v: string) => draft.set(prev => ({ ...prev, repoPath: v }));
  const isParent = () => draft.value().isParent;
  const setIsParent = (v: boolean) => draft.set(prev => ({ ...prev, isParent: v }));

  // Project source & Local upload shared fields
  const projectId = () => draft.value().projectId;
  const setProjectId = (v: string) => draft.set(prev => ({ ...prev, projectId: v }));
  const sourcePath = () => draft.value().sourcePath;
  const setSourcePath = (v: string) => draft.set(prev => ({ ...prev, sourcePath: v }));
  const name = () => draft.value().name;
  const setName = (v: string) => draft.set(prev => ({ ...prev, name: v }));
  const nameEdited = () => draft.value().nameEdited;
  const setNameEdited = (v: boolean) => draft.set(prev => ({ ...prev, nameEdited: v }));
  const description = () => draft.value().description;
  const setDescription = (v: string) => draft.set(prev => ({ ...prev, description: v }));
  const visibility = () => draft.value().visibility;
  const setVisibility = (v: 'private' | 'public') => draft.set(prev => ({ ...prev, visibility: v }));

  // Local upload state
  const [selectedFiles, setSelectedFiles] = createSignal<SourceFileEntry[]>([]);
  const [readingFiles, setReadingFiles] = createSignal(false);
  const [createdAppId, setCreatedAppId] = createSignal('');
  const [createdAppName, setCreatedAppName] = createSignal('');

  let dialog!: HTMLDialogElement;
  const radioRefs: Partial<Record<RegisterSource, HTMLButtonElement>> = {};
  let closed = false;
  let disposed = false;
  const fallbackOpener = document.activeElement instanceof HTMLElement ? document.activeElement : null;

  const sourceItems = createMemo(() => [
    {
      key: 'folder' as const,
      icon: 'server' as const,
      title: 'このPCのフォルダをGit連携',
      disabled: !isAdmin(),
      reason: !isAdmin() ? '管理者のみ登録できます' : undefined,
    },
    {
      key: 'project' as const,
      icon: 'projects' as const,
      title: 'プロジェクトのファイルをコピー',
      disabled: false,
      reason: undefined,
    },
    {
      key: 'upload' as const,
      icon: 'files' as const,
      title: '手元のファイル・ZIPをアップロード',
      disabled: false,
      reason: undefined,
    },
  ]);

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
    const firstKey = source() ?? sourceItems().find(item => !item.disabled)?.key;
    if (firstKey) radioRefs[firstKey]?.focus({ preventScroll: true });
    return () => {
      disposed = true;
      if (dialog?.open) dialog.close();
    };
  });

  function selectSource(next: RegisterSource) {
    if (busy()) return;
    const item = sourceItems().find(entry => entry.key === next);
    if (!item || item.disabled) return;
    setSource(next);
    setError('');
  }

  function onRadioKeyDown(e: KeyboardEvent, currentKey: RegisterSource) {
    if (e.isComposing || e.keyCode === 229) return;
    const enabled = sourceItems().filter(item => !item.disabled);
    if (!enabled.length) return;
    const idx = enabled.findIndex(item => item.key === currentKey);
    let nextIndex = -1;
    if (e.key === 'ArrowDown' || e.key === 'ArrowRight') {
      nextIndex = (idx + 1) % enabled.length;
    } else if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') {
      nextIndex = (idx - 1 + enabled.length) % enabled.length;
    } else if (e.key === 'Home') {
      nextIndex = 0;
    } else if (e.key === 'End') {
      nextIndex = enabled.length - 1;
    }
    if (nextIndex < 0) return;
    e.preventDefault();
    const target = enabled[nextIndex]!;
    selectSource(target.key);
    radioRefs[target.key]?.focus({ preventScroll: true });
  }

  function applyUploadFiles(files: SourceFileEntry[]) {
    setSelectedFiles(files);
    setError('');
    if (files.length && !nameEdited() && !createdAppId()) {
      const inferred = inferSourceUploadName(files);
      if (inferred) setName(inferred);
    }
  }

  async function submitFolder(e: Event) {
    e.preventDefault();
    const cleaned = normalizeLocalPath(repoPath());
    if (busy() || !props.screen.online || !isAdmin() || !cleaned) return;
    const savedActor = props.screen.user?.id;
    const savedKey = draftKey();
    setBusy(true);
    setError('');
    try {
      const item = await api<Repository>(
        base + '/repositories',
        json('POST', { kind: isParent() ? 'parent' : 'external', path: cleaned }),
      );
      if (!item.id || !item.name) {
        throw new ApiError(502, '登録結果を確認できませんでした。');
      }
      deleteDraft('session', savedActor, savedKey);
      if (disposed) return;
      draft.clear();
      setBusy(false);
      props.onDone();
      finishClose(false);
      props.screen.navigate('apps', 'repositories', item.id);
    } catch (reason) {
      if (!disposed) {
        setError(message(reason));
        setBusy(false);
      }
    }
  }

  async function submitProject(e: Event) {
    e.preventDefault();
    const targetProject = projectId().trim();
    const targetSource = sourcePath().trim();
    const appName = name().trim();
    if (busy() || !props.screen.online || !targetProject || !targetSource || !appName) return;
    const savedActor = props.screen.user?.id;
    const savedKey = draftKey();
    setBusy(true);
    setError('');
    try {
      const result = await api<{ app: App }>(
        base + '/import-project-source',
        json('POST', {
          project_id: targetProject,
          source_path: targetSource,
          name: appName,
          description: description(),
          visibility: visibility(),
        }),
      );
      if (!result.app?.id) throw new ApiError(502, '取り込み結果を確認できませんでした。');
      deleteDraft('session', savedActor, savedKey);
      if (disposed) return;
      draft.clear();
      setBusy(false);
      props.onDone();
      finishClose(false);
      props.screen.navigate('apps', result.app.id, targetProject);
    } catch (reason) {
      if (!disposed) {
        setError(message(reason));
        setBusy(false);
      }
    }
  }

  async function submitUpload(e: Event) {
    e.preventDefault();
    const files = selectedFiles();
    const appName = name().trim();
    if (busy() || readingFiles() || !props.screen.online || !files.length || (!createdAppId() && !appName)) return;
    const savedActor = props.screen.user?.id;
    const savedKey = draftKey();
    setBusy(true);
    setError('');
    const scope = props.defaultProjectId || undefined;

    try {
      let appId = createdAppId();
      if (!appId) {
        const created = await api<{ app: App }>(
          base,
          json('POST', {
            name: appName,
            description: description(),
            visibility: visibility(),
            ...(scope ? { origin_project_id: scope } : {}),
          }),
        );
        if (!created.app?.id) throw new ApiError(502, 'アプリの作成結果を確認できませんでした。');
        appId = created.app.id;
        if (!disposed) {
          setCreatedAppId(appId);
          setCreatedAppName(created.app.name || appName);
        }
        props.onDone();
      }

      const parsed = await previewSourceImport(appId, files, scope);
      await applySourceImport(appId, parsed, scope);

      const rejectedNotice = formatRejectedNotice(parsed);
      if (rejectedNotice) props.onNotice?.(appId, rejectedNotice);

      deleteDraft('session', savedActor, savedKey);
      if (disposed) return;
      draft.clear();
      setBusy(false);
      props.onDone();
      finishClose(false);
      props.screen.navigate('apps', appId, scope);
    } catch (reason) {
      if (!disposed) {
        setError(message(reason));
        setBusy(false);
      }
    }
  }

  const firstEnabledKey = createMemo(() => sourceItems().find(item => !item.disabled)?.key);

  return (
    <dialog
      ref={dialog}
      class={`${styles.modalDialog} ${styles.modalDialogWide}`}
      aria-label="既存のアプリを登録"
      onCancel={e => {
        e.preventDefault();
        requestClose();
      }}
    >
      <div class={styles.dialogBody}>
        <header class={styles.dialogHeader}>
          <h2>既存のアプリを登録</h2>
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

        <DraftNotice
          resumed={draft.resumed()}
          disabled={busy()}
          onDiscard={() => { draft.discard(); setSelectedFiles([]); setError(''); }}
        />

        <div class={styles.sourceList} role="radiogroup" aria-label="アプリは今どこにありますか">
          <p class={styles.sectionLabel}>アプリは今どこにありますか</p>
          <For each={sourceItems()}>
            {item => {
              const checked = () => source() === item.key;
              const tabIndex = () => {
                if (item.disabled) return -1;
                if (source()) return checked() ? 0 : -1;
                return firstEnabledKey() === item.key ? 0 : -1;
              };
              return (
                <button
                  ref={el => { radioRefs[item.key] = el; }}
                  type="button"
                  role="radio"
                  aria-checked={checked() ? 'true' : 'false'}
                  aria-disabled={item.disabled ? 'true' : undefined}
                  disabled={item.disabled || busy()}
                  tabindex={tabIndex()}
                  class={styles.sourceOption}
                  onClick={() => selectSource(item.key)}
                  onKeyDown={e => onRadioKeyDown(e, item.key)}
                >
                  <span class={styles.sourceIcon} aria-hidden="true">
                    <Icon name={item.icon} />
                  </span>
                  <span class={styles.sourceText}>
                    <span class={styles.sourceTitle}>{item.title}</span>
                    <Show when={item.reason}>
                      <span class={styles.sourceReason}>{item.reason}</span>
                    </Show>
                  </span>
                  <Show when={checked()}>
                    <span class={styles.sourceCheck} aria-hidden="true">
                      <Icon name="check" />
                    </span>
                  </Show>
                </button>
              );
            }}
          </For>
        </div>

        <Switch>
          <Match when={source() === 'folder'}>
            <form class={styles.form} onSubmit={submitFolder}>
              <div class={styles.field}>
                <label class={styles.field}>
                  <span class={styles.fieldLabel}>
                    {isParent() ? '親フォルダの絶対パス' : 'リポジトリの絶対パス'}
                  </span>
                  <input
                    name="path"
                    required
                    autocomplete="off"
                    spellcheck="false"
                    disabled={busy() || !isAdmin()}
                    value={repoPath()}
                    onInput={e => setRepoPath(e.currentTarget.value)}
                  />
                </label>
              </div>

              <label class={styles.checkRow}>
                <input
                  type="checkbox"
                  checked={isParent()}
                  disabled={busy() || !isAdmin()}
                  onChange={e => setIsParent(e.currentTarget.checked)}
                />
                中にある複数のリポジトリをまとめて登録
              </label>

              <Show when={error()}><p role="alert">{error()}</p></Show>

              <div class={styles.actions}>
                <button type="button" class="outline" disabled={busy()} onClick={requestClose}>
                  キャンセル
                </button>
                <button
                  type="submit"
                  class="primary"
                  disabled={busy() || !props.screen.online || !isAdmin() || !normalizeLocalPath(repoPath())}
                >
                  {busy() ? '登録中…' : '登録する'}
                </button>
              </div>
            </form>
          </Match>

          <Match when={source() === 'project'}>
            <form class={styles.form} onSubmit={submitProject}>
              <div class={styles.field}>
                <span class={styles.fieldLabel}>プロジェクト</span>
                <Read<{ projects: { id: string; name: string }[] }> path="/api/projects">
                  {data => (
                    <ComboBox
                      label="取り込み元プロジェクト"
                      class={styles.comboFull}
                      value={projectId()}
                      disabled={busy()}
                      placeholder="プロジェクトを選択…"
                      options={data.projects.map(project => ({
                        value: project.id,
                        label: project.name,
                        icon: 'projects' as const,
                      }))}
                      change={value => {
                        setProjectId(value);
                        setSourcePath('');
                      }}
                    />
                  )}
                </Read>
              </div>

              <Show when={projectId()}>
                <div class={styles.field}>
                  <span class={styles.fieldLabel}>フォルダまたはファイル</span>
                  <ProjectSourcePicker
                    projectId={projectId()}
                    selectedPath={sourcePath()}
                    disabled={busy()}
                    onSelect={(path, isDirectory) => {
                      setSourcePath(path);
                      if (!nameEdited()) {
                        const inferred = inferAppName(path, isDirectory);
                        if (inferred) setName(inferred);
                      }
                    }}
                    onClear={() => setSourcePath('')}
                  />
                </div>
              </Show>

              <label class={styles.field}>
                <span class={styles.fieldLabel}>アプリ名</span>
                <input
                  name="name"
                  required
                  maxlength={255}
                  autocomplete="off"
                  disabled={busy()}
                  value={name()}
                  onInput={e => {
                    setName(e.currentTarget.value);
                    setNameEdited(true);
                  }}
                />
              </label>

              <label class={styles.field}>
                <span class={styles.fieldLabel}>説明（任意）</span>
                <textarea
                  name="description"
                  rows={2}
                  disabled={busy()}
                  value={description()}
                  onInput={e => setDescription(e.currentTarget.value)}
                />
              </label>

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

              <Show when={error()}><p role="alert">{error()}</p></Show>

              <div class={styles.actions}>
                <button type="button" class="outline" disabled={busy()} onClick={requestClose}>
                  キャンセル
                </button>
                <button
                  type="submit"
                  class="primary"
                  disabled={busy() || !props.screen.online || !projectId().trim() || !sourcePath().trim() || !name().trim()}
                >
                  {busy() ? '登録中…' : '登録する'}
                </button>
              </div>
            </form>
          </Match>

          <Match when={source() === 'upload'}>
            <form class={styles.form} onSubmit={submitUpload}>
              <SourceFilesInput
                files={selectedFiles()}
                disabled={busy()}
                onChange={applyUploadFiles}
                onReadingChange={setReadingFiles}
              />

              <label class={styles.field}>
                <span class={styles.fieldLabel}>アプリ名</span>
                <input
                  name="name"
                  required
                  maxlength={255}
                  autocomplete="off"
                  disabled={busy() || !!createdAppId()}
                  value={name()}
                  onInput={e => {
                    setName(e.currentTarget.value);
                    setNameEdited(true);
                  }}
                />
              </label>

              <label class={styles.field}>
                <span class={styles.fieldLabel}>説明（任意）</span>
                <textarea
                  name="description"
                  rows={2}
                  disabled={busy() || !!createdAppId()}
                  value={description()}
                  onInput={e => setDescription(e.currentTarget.value)}
                />
              </label>

              <div class={styles.field}>
                <span class={styles.fieldLabel}>公開設定</span>
                <Choice
                  label="公開設定"
                  class={styles.choiceField}
                  value={visibility()}
                  options={visibilityOptions}
                  disabled={busy() || !!createdAppId()}
                  onChange={value => setVisibility(value === 'public' ? 'public' : 'private')}
                />
              </div>

              <Show when={createdAppId() && error()}>
                <div class={styles.partialNotice} role="alert">
                  <p>
                    アプリ「{createdAppName()}」は作成済みです。ファイルの取り込みに失敗しました。
                  </p>
                  <p>{error()}</p>
                  <div>
                    <button
                      type="button"
                      class="outline"
                      disabled={busy()}
                      onClick={() => {
                        const id = createdAppId();
                        draft.clear();
                        finishClose(false);
                        props.screen.navigate('apps', id, props.defaultProjectId);
                      }}
                    >
                      作成したアプリを開く
                    </button>
                  </div>
                </div>
              </Show>

              <Show when={!createdAppId() && error()}>
                <p role="alert">{error()}</p>
              </Show>

              <div class={styles.actions}>
                <button type="button" class="outline" disabled={busy()} onClick={requestClose}>
                  キャンセル
                </button>
                <button
                  type="submit"
                  class="primary"
                  disabled={
                    busy() ||
                    readingFiles() ||
                    !props.screen.online ||
                    !selectedFiles().length ||
                    (!createdAppId() && !name().trim())
                  }
                >
                  {busy() ? '登録中…' : createdAppId() ? '取り込みをやり直す' : '登録する'}
                </button>
              </div>
            </form>
          </Match>
        </Switch>
      </div>
    </dialog>
  );
}
