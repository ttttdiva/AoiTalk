import { createEffect, createMemo, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import { Icon } from '../../Icon';
import { api, ApiError, apiUrl, message, type ScreenProps } from '../../platform';
import { showModal } from '../../shell/layers';
import { dateTime } from '../../shell/Read';
import { MessageBody } from '../chat/MessageBody';
import { stripLeadingCommitUuid } from './commitSubject';
import { createQuery } from '../operations/async';
import d from './AppDetail.module.css';
import {
  applySourceImport,
  formatRejectedNotice,
  previewSourceImport,
  SourceFilesInput,
  summarizeSourcePreview,
  type SourceFileEntry,
  type SourceImportPreview,
} from './SourceFilesInput';

const base = '/api/apps';

interface AppFileEntry {
  path: string;
  filename?: string;
  size_bytes?: number;
}

interface AppFilesResponse {
  files: AppFileEntry[];
  release_id?: string | null;
}

interface AppFileContentResponse {
  path: string;
  content: string;
  sha256?: string;
  release_id?: string | null;
}

interface AppGitStatus {
  available?: boolean;
  fixed_release?: boolean;
  clean?: boolean | null;
  dirty?: boolean | null;
  branch?: string | null;
  revision?: string | null;
  files?: { code?: string; path: string }[];
}

interface GitHistoryEntry {
  revision: string;
  date: string;
  author: string;
  message: string;
}

interface TreeNode {
  name: string;
  path: string;
  isDir: boolean;
  file?: AppFileEntry;
  children: TreeNode[];
}

function buildTree(files: readonly AppFileEntry[]): TreeNode[] {
  const root: Map<string, { node: TreeNode; map: Map<string, any> }> = new Map();
  for (const file of files) {
    const parts = file.path.split('/').filter(Boolean);
    let currentMap = root;
    let prefix = '';
    for (let i = 0; i < parts.length; i++) {
      const name = parts[i]!;
      prefix = prefix ? `${prefix}/${name}` : name;
      const isDir = i < parts.length - 1;
      let bucket = currentMap.get(name);
      if (!bucket) {
        bucket = {
          node: { name, path: prefix, isDir, ...(isDir ? {} : { file }), children: [] },
          map: new Map(),
        };
        currentMap.set(name, bucket);
      } else if (!isDir) {
        bucket.node.file = file;
      }
      currentMap = bucket.map;
    }
  }
  function sortMap(map: Map<string, { node: TreeNode; map: Map<string, any> }>): TreeNode[] {
    const entries = Array.from(map.values()).map(({ node, map: childMap }) => {
      node.children = sortMap(childMap);
      return node;
    });
    entries.sort((a, b) => {
      if (a.isDir !== b.isDir) return a.isDir ? -1 : 1;
      return a.name.localeCompare(b.name, 'ja', { numeric: true, sensitivity: 'base' });
    });
    return entries;
  }
  return sortMap(root);
}

function filterTree(nodes: readonly TreeNode[], term: string): TreeNode[] {
  if (!term) return [...nodes];
  const lower = term.toLocaleLowerCase();
  const out: TreeNode[] = [];
  for (const node of nodes) {
    if (node.isDir) {
      const kids = filterTree(node.children, term);
      if (kids.length > 0 || node.path.toLocaleLowerCase().includes(lower)) {
        out.push({ ...node, children: kids.length > 0 ? kids : node.children });
      }
    } else if (node.path.toLocaleLowerCase().includes(lower)) {
      out.push(node);
    }
  }
  return out;
}

function pickInitialFile(files: readonly AppFileEntry[]): string {
  if (!files.length) return '';
  const rootReadme = files.find(f => /^readme(?:\.md|\.markdown|\.txt)?$/i.test(f.path));
  if (rootReadme) return rootReadme.path;
  const anyReadme = files.find(f => /(^|\/)readme(?:\.md|\.markdown|\.txt)?$/i.test(f.path));
  if (anyReadme) return anyReadme.path;
  return files[0]!.path;
}

function isReadme(path: string) {
  return /(^|\/)readme(?:\.md|\.markdown)?$/i.test(path);
}

function formatSize(bytes?: number) {
  if (bytes == null) return '';
  if (bytes >= 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
  if (bytes >= 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return bytes + ' B';
}

function TreeBranch(props: {
  nodes: readonly TreeNode[];
  selected: string;
  forceOpen: boolean;
  openDirs: ReadonlySet<string>;
  onToggleDir: (path: string) => void;
  onSelect: (path: string) => void;
}) {
  return (
    <For each={props.nodes}>
      {node => {
        const expanded = () => props.forceOpen || props.openDirs.has(node.path);
        return (
          <Show
            when={node.isDir}
            fallback={
              <button
                type="button"
                class={d.treeRow}
                aria-current={props.selected === node.path ? 'true' : undefined}
                title={node.path}
                onClick={() => props.onSelect(node.path)}
              >
                <span class={d.treeName}>{node.name}</span>
              </button>
            }
          >
            <div>
              <button
                type="button"
                class={d.treeRow}
                aria-expanded={expanded() ? 'true' : 'false'}
                title={node.path}
                onClick={() => props.onToggleDir(node.path)}
              >
                <Icon name="chevron" />
                <span class={d.treeName}>{node.name}</span>
              </button>
              <Show when={expanded()}>
                <div class={d.treeNested}>
                  <TreeBranch
                    nodes={node.children}
                    selected={props.selected}
                    forceOpen={props.forceOpen}
                    openDirs={props.openDirs}
                    onToggleDir={props.onToggleDir}
                    onSelect={props.onSelect}
                  />
                </div>
              </Show>
            </div>
          </Show>
        );
      }}
    </For>
  );
}

function SourceImportDialog(props: {
  appId: string;
  projectId?: string | undefined;
  online: boolean;
  onClose: () => void;
  onApplied: (rejectedNotice: string) => void;
}) {
  let dialog!: HTMLDialogElement;
  const [selectedFiles, setSelectedFiles] = createSignal<SourceFileEntry[]>([]);
  const [readingFiles, setReadingFiles] = createSignal(false);
  const [preview, setPreview] = createSignal<SourceImportPreview>();
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');

  onSettled(() => {
    showModal(dialog);
    return () => dialog.close?.();
  });

  async function previewImport() {
    const files = selectedFiles();
    if (busy() || readingFiles() || !props.online || !files.length) return;
    setBusy(true);
    setError('');
    setPreview(undefined);
    try {
      const parsed = await previewSourceImport(props.appId, files, props.projectId);
      setPreview(parsed);
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }

  async function applyImport() {
    const current = preview();
    if (busy() || !props.online || !current?.import_id) return;
    setBusy(true);
    setError('');
    try {
      await applySourceImport(props.appId, current, props.projectId);
      props.onApplied(formatRejectedNotice(current));
      props.onClose();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={dialog}
      class={d.importDialog}
      aria-label="ファイルを取り込む"
      onCancel={e => {
        e.preventDefault();
        if (!busy()) props.onClose();
      }}
    >
      <div class={d.importBody}>
        <header class={d.importHeader}>
          <h2>ファイルを取り込む</h2>
          <button type="button" class="icon" aria-label="閉じる" disabled={busy()} onClick={() => props.onClose()}>
            <Icon name="close" />
          </button>
        </header>
        <SourceFilesInput
          files={selectedFiles()}
          disabled={busy() || !props.online}
          onChange={files => {
            setSelectedFiles(files);
            setPreview(undefined);
            setError('');
          }}
          onReadingChange={setReadingFiles}
        />
        <Show when={preview()}>
          {item => {
            const info = createMemo(() => summarizeSourcePreview(item()));
            const changedLines = () => info().changedLines.slice(0, 12);
            const hiddenChanged = () => Math.max(0, info().changedLines.length - 12);
            const rejectedLines = () => info().rejectedLines.slice(0, 8);
            const hiddenRejected = () => Math.max(0, info().rejectedLines.length - 8);
            return (
              <div class={d.importPreview}>
                <strong>追加 {info().added}件 ／ 更新 {info().modified}件 ／ 変更なし {info().unchanged}件</strong>
                <Show when={changedLines().length > 0}>
                  <pre class={d.diffPre}>
                    {changedLines().join('\n')}
                    {hiddenChanged() > 0 ? `\n…ほか ${hiddenChanged()}件` : ''}
                  </pre>
                </Show>
                <Show when={info().rejectedCount > 0}>
                  <p role="alert">取り込めないファイル {info().rejectedCount}件</p>
                  <Show when={rejectedLines().length > 0}>
                    <pre class={d.diffPre}>
                      {rejectedLines().join('\n')}
                      {hiddenRejected() > 0 ? `\n…ほか ${hiddenRejected()}件` : ''}
                    </pre>
                  </Show>
                </Show>
              </div>
            );
          }}
        </Show>
        <Show when={error()}><p role="alert">{error()}</p></Show>
        <div class={d.importActions}>
          <button type="button" class="outline" disabled={busy()} onClick={() => props.onClose()}>キャンセル</button>
          <Show
            when={preview()}
            fallback={
              <button
                type="button"
                class="primary"
                disabled={busy() || readingFiles() || !props.online || !selectedFiles().length}
                onClick={() => void previewImport()}
              >
                {busy() ? '確認中…' : '差分を確認'}
              </button>
            }
          >
            <button
              type="button"
              class="primary"
              disabled={busy() || readingFiles() || !props.online}
              onClick={() => void applyImport()}
            >
              {busy() ? '反映中…' : '変更を適用'}
            </button>
          </Show>
        </div>
      </div>
    </dialog>
  );
}

export function AppSource(props: {
  appId: string;
  projectId?: string | undefined;
  screen: ScreenProps;
  canDevelop: boolean;
  archived: boolean;
  reloadTick?: number;
  onImported?: () => void;
}) {
  const [mode, setMode] = createSignal<'source' | 'history'>('source');
  const [filter, setFilter] = createSignal('');
  const [selectedPath, setSelectedPath] = createSignal('');
  const [showImport, setShowImport] = createSignal(false);
  const [importNotice, setImportNotice] = createSignal('');
  const [expandedCommit, setExpandedCommit] = createSignal('');
  const [openDirs, setOpenDirs] = createSignal<Set<string>>(new Set());
  const [contentVersion, setContentVersion] = createSignal(0);

  const appId = createMemo(() => props.appId);
  const projectId = createMemo(() => props.projectId);
  const reloadTick = createMemo(() => props.reloadTick ?? 0);
  const projectQuery = createMemo(() => projectId() ? '?project_id=' + encodeURIComponent(projectId()!) : '');

  const filesQuery = createQuery<AppFilesResponse>(() =>
    base + '/' + encodeURIComponent(appId()) + '/files' + projectQuery(),
  );
  const gitStatusQuery = createQuery<AppGitStatus>(() =>
    base + '/' + encodeURIComponent(appId()) + '/git/status' + projectQuery(),
  );
  const historyQuery = createQuery<{ history: GitHistoryEntry[] }>(() =>
    mode() === 'history'
      ? base + '/' + encodeURIComponent(appId()) + '/git/history?limit=11' + (projectId() ? '&project_id=' + encodeURIComponent(projectId()!) : '')
      : undefined,
  );

  let lastFiles: readonly AppFileEntry[] = [];
  const stableFiles = createMemo<readonly AppFileEntry[]>(() => {
    const next = filesQuery.data()?.files ?? [];
    if (
      lastFiles.length === next.length &&
      lastFiles.every((item, i) =>
        item.path === next[i]!.path &&
        item.size_bytes === next[i]!.size_bytes &&
        item.filename === next[i]!.filename,
      )
    ) {
      return lastFiles;
    }
    lastFiles = next;
    return next;
  });

  // Reset state only when switching to a different app
  createEffect(appId, () => {
    setSelectedPath('');
    setFilter('');
    setExpandedCommit('');
    setImportNotice('');
    setOpenDirs(new Set<string>());
  });

  // External reload trigger
  createEffect(reloadTick, tick => {
    if (tick > 0) {
      untrack(() => {
        void filesQuery.reload();
        void gitStatusQuery.reload();
        if (mode() === 'history') void historyQuery.reload();
      });
    }
  });

  // Auto-select README or first file when file list changes and current selection is missing
  createEffect(stableFiles, files => {
    if (!files.length) {
      if (untrack(selectedPath)) setSelectedPath('');
      return;
    }
    const current = untrack(selectedPath);
    if (!current || !files.some(f => f.path === current)) {
      setSelectedPath(pickInitialFile(files));
    }
  });

  const [fileContent, setFileContent] = createSignal<{
    key: string;
    path: string;
    loading: boolean;
    content?: string;
    unreadable?: boolean;
    error?: string;
  }>();

  const fileKey = createMemo(() => {
    const path = selectedPath();
    if (mode() !== 'source' || !path) return '';
    return `${appId()}\0${projectId() ?? ''}\0${path}\0${contentVersion()}\0${reloadTick()}`;
  });

  createEffect(fileKey, key => {
    if (!key) {
      setFileContent(undefined);
      return;
    }
    const targetAppId = untrack(appId);
    const targetProjectId = untrack(projectId);
    const path = untrack(selectedPath);
    const targetKey = `${targetAppId}\0${targetProjectId ?? ''}\0${path}`;
    const prev = untrack(fileContent);
    const keepPrevious = prev?.key === targetKey && (prev.content !== undefined || prev.unreadable);
    const controller = new AbortController();
    if (!keepPrevious) {
      setFileContent({ key: targetKey, path, loading: true });
    }
    const params = new URLSearchParams({ path });
    if (targetProjectId) params.set('project_id', targetProjectId);
    api<AppFileContentResponse>(
      base + '/' + encodeURIComponent(targetAppId) + '/files/content?' + params,
      { signal: controller.signal },
    )
      .then(data => {
        if (!controller.signal.aborted) {
          setFileContent(current => {
            if (
              current &&
              current.key === targetKey &&
              !current.loading &&
              !current.unreadable &&
              !current.error &&
              current.content === data.content
            ) {
              return current;
            }
            return { key: targetKey, path, loading: false, content: data.content };
          });
        }
      })
      .catch(reason => {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && reason.status === 415) {
          setFileContent(current => {
            if (current && current.key === targetKey && !current.loading && current.unreadable && !current.error) {
              return current;
            }
            return { key: targetKey, path, loading: false, unreadable: true };
          });
        } else {
          setFileContent({ key: targetKey, path, loading: false, error: message(reason) });
        }
      });
    return () => controller.abort();
  });

  const [diffState, setDiffState] = createSignal<{
    revision: string;
    loading: boolean;
    diff?: string;
    error?: string;
  }>();

  const historyList = createMemo(() => (historyQuery.data()?.history ?? []).slice(0, 10));

  const diffKey = createMemo(() => {
    const rev = expandedCommit();
    if (!rev) return '';
    const all = historyQuery.data()?.history ?? [];
    const idx = all.findIndex(entry => entry.revision === rev);
    const parentRev = idx >= 0 && all[idx + 1] ? all[idx + 1]!.revision : `${rev}~1`;
    return `${appId()}\0${projectId() ?? ''}\0${rev}\0${parentRev}\0${idx === all.length - 1 ? '1' : '0'}`;
  });

  createEffect(diffKey, key => {
    if (!key) {
      setDiffState(undefined);
      return;
    }
    const targetAppId = untrack(appId);
    const targetProjectId = untrack(projectId);
    const rev = untrack(expandedCommit);
    const all = untrack(() => historyQuery.data()?.history ?? []);
    const controller = new AbortController();
    setDiffState({ revision: rev, loading: true });
    const idx = all.findIndex(entry => entry.revision === rev);
    const parentRev = idx >= 0 && all[idx + 1] ? all[idx + 1]!.revision : `${rev}~1`;
    const params = new URLSearchParams({ rev_a: parentRev, rev_b: rev });
    if (targetProjectId) params.set('project_id', targetProjectId);
    api<{ diff?: string; fixed_release?: boolean }>(
      base + '/' + encodeURIComponent(targetAppId) + '/git/diff?' + params,
      { signal: controller.signal },
    )
      .then(data => {
        if (!controller.signal.aborted) {
          setDiffState({ revision: rev, loading: false, diff: data.diff ?? '' });
        }
      })
      .catch(reason => {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && reason.status === 400 && idx === all.length - 1) {
          setDiffState({ revision: rev, loading: false, diff: '' });
        } else {
          setDiffState({ revision: rev, loading: false, error: message(reason) });
        }
      });
    return () => controller.abort();
  });

  const tree = createMemo(() => buildTree(stableFiles()));
  const visibleTree = createMemo(() => filterTree(tree(), filter().trim()));
  const selectedEntry = createMemo(() => stableFiles().find(f => f.path === selectedPath()));
  const fixedRelease = createMemo(() => Boolean(gitStatusQuery.data()?.fixed_release || filesQuery.data()?.release_id));
  const uncommittedCount = createMemo(() => gitStatusQuery.data()?.files?.length ?? 0);
  const canImport = () => props.canDevelop && !props.archived && !fixedRelease();

  function toggleDir(path: string) {
    setOpenDirs(prev => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }

  function downloadUrl(path: string) {
    const params = new URLSearchParams({ path });
    if (projectId()) params.set('project_id', projectId()!);
    return apiUrl(base + '/' + encodeURIComponent(appId()) + '/files/download?' + params);
  }

  function handleApplied(rejectedNotice: string) {
    setImportNotice(rejectedNotice ? `ソースファイルを取り込みました。${rejectedNotice}` : 'ソースファイルを取り込みました。');
    setContentVersion(v => v + 1);
    void filesQuery.reload();
    void gitStatusQuery.reload();
    if (mode() === 'history') void historyQuery.reload();
    props.onImported?.();
  }

  return (
    <section class={d.sourceSection} aria-label="ソースと変更履歴">
      <div class={d.sourceHeader}>
        <div class={d.sourceHeaderLeft}>
          <div class={d.segment} role="group" aria-label="ソースの表示切替">
            <button
              type="button"
              aria-pressed={mode() === 'source' ? 'true' : 'false'}
              onClick={() => setMode('source')}
            >
              ソース
            </button>
            <button
              type="button"
              aria-pressed={mode() === 'history' ? 'true' : 'false'}
              onClick={() => setMode('history')}
            >
              変更履歴
            </button>
          </div>

          <div class={d.gitMeta}>
            <Show when={gitStatusQuery.data()?.branch}>
              {branch => <span class={d.badge}>{branch()}</span>}
            </Show>
            <Show
              when={fixedRelease()}
              fallback={
                <Show when={gitStatusQuery.data()?.available}>
                  <span class={[d.badge, uncommittedCount() > 0 ? d.badgeWarn : d.badgeOk]}>
                    {uncommittedCount() > 0 ? `未コミット ${uncommittedCount()}件` : '変更なし'}
                  </span>
                </Show>
              }
            >
              <span class={[d.badge, d.badgeInfo]}>固定された配布版</span>
            </Show>
          </div>
        </div>

        <Show when={canImport()}>
          <button
            type="button"
            class="outline"
            disabled={!props.screen.online}
            onClick={() => {
              setImportNotice('');
              setShowImport(true);
            }}
          >
            ファイルを取り込む
          </button>
        </Show>
      </div>

      <Show when={importNotice()}><p role="status" class={d.composerNotice}>{importNotice()}</p></Show>

      <Show when={mode() === 'source'}>
        <Show
          when={!filesQuery.error()}
          fallback={
            <div class="read-error">
              <p role="alert">{filesQuery.error()}</p>
              <button type="button" class="outline" onClick={() => void filesQuery.reload()}>再試行</button>
            </div>
          }
        >
          <Show
            when={!filesQuery.busy() || (filesQuery.data()?.files?.length ?? 0) > 0}
            fallback={<p class="muted" role="status">ファイルを読み込み中…</p>}
          >
            <Show
              when={(filesQuery.data()?.files?.length ?? 0) > 0}
              fallback={<p class="muted">表示できるファイルがありません。</p>}
            >
              <div class={d.sourceSplit}>
                <div class={d.treePane} aria-label="ファイル一覧">
                  <div class={d.treeFilter}>
                    <input
                      type="search"
                      aria-label="ファイルを絞り込み"
                      placeholder="ファイル名で絞り込み…"
                      autocomplete="off"
                      value={filter()}
                      onInput={e => setFilter(e.currentTarget.value)}
                    />
                  </div>
                  <div class={d.treeList}>
                    <Show
                      when={visibleTree().length > 0}
                      fallback={<p class="muted">一致するファイルがありません。</p>}
                    >
                      <TreeBranch
                        nodes={visibleTree()}
                        selected={selectedPath()}
                        forceOpen={!!filter().trim()}
                        openDirs={openDirs()}
                        onToggleDir={toggleDir}
                        onSelect={setSelectedPath}
                      />
                    </Show>
                  </div>
                </div>

                <div class={d.viewerPane} aria-label="ファイルの内容">
                  <Show
                    when={selectedPath()}
                  >
                    {path => (
                      <>
                        <div class={d.viewerBar}>
                          <span class={d.viewerPath} title={path()}>{path()}</span>
                          <div class={d.gitMeta}>
                            <Show when={selectedEntry()?.size_bytes != null}>
                              <span>{formatSize(selectedEntry()?.size_bytes)}</span>
                            </Show>
                            <a href={downloadUrl(path())} download={selectedEntry()?.filename || path().split('/').pop()}>
                              ダウンロード
                            </a>
                          </div>
                        </div>
                        <div class={d.viewerBody}>
                          <Show when={fileContent()?.loading}>
                            <p class="muted" role="status" style={{ padding: '12px 16px' }}>読み込み中…</p>
                          </Show>
                          <Show when={!fileContent()?.loading && fileContent()?.unreadable}>
                            <div class={d.binaryNotice}>
                              <p class="muted">この形式のファイルは画面で表示できません。</p>
                              <a class="outline" href={downloadUrl(path())} download={selectedEntry()?.filename || path().split('/').pop()}>
                                ファイルをダウンロード
                              </a>
                            </div>
                          </Show>
                          <Show when={!fileContent()?.loading && fileContent()?.error}>
                            {err => <p role="alert" style={{ padding: '12px 16px' }}>{err()}</p>}
                          </Show>
                          <Show when={!fileContent()?.loading && fileContent()?.content !== undefined}>
                            <Show
                              when={isReadme(path())}
                              fallback={
                                <table class={d.codeTable}>
                                  <tbody>
                                    <For each={(fileContent()?.content ?? '').split('\n')}>
                                      {(line, index) => (
                                        <tr>
                                          <td class={d.codeLineNo}>{index() + 1}</td>
                                          <td class={d.codeLineText}>{line || ' '}</td>
                                        </tr>
                                      )}
                                    </For>
                                  </tbody>
                                </table>
                              }
                            >
                              <div class={d.readmeBody}>
                                <MessageBody text={fileContent()?.content ?? ''} />
                              </div>
                            </Show>
                          </Show>
                        </div>
                      </>
                    )}
                  </Show>
                </div>
              </div>
            </Show>
          </Show>
        </Show>
      </Show>

      <Show when={mode() === 'history'}>
        <Show
          when={!historyQuery.error()}
          fallback={
            <div class="read-error">
              <p role="alert">{historyQuery.error()}</p>
              <button type="button" class="outline" onClick={() => void historyQuery.reload()}>再試行</button>
            </div>
          }
        >
          <Show
            when={!historyQuery.busy() || historyList().length > 0}
            fallback={<p class="muted" role="status">変更履歴を読み込み中…</p>}
          >
            <Show
              when={historyList().length > 0}
              fallback={<p class="muted">変更履歴はまだありません。</p>}
            >
              <div class={d.historyList}>
                <For each={historyList()}>
                  {entry => {
                    const opened = () => expandedCommit() === entry.revision;
                    return (
                      <div class={d.historyItem}>
                        <button
                          type="button"
                          class={d.historyBtn}
                          aria-expanded={opened() ? 'true' : 'false'}
                          onClick={() => setExpandedCommit(prev => (prev === entry.revision ? '' : entry.revision))}
                        >
                          <span class={d.historyMsg} title={entry.message || undefined}>
                            {stripLeadingCommitUuid(entry.message) || '(メッセージなし)'}
                          </span>
                          <span class={d.historyMeta}>
                            <span>{entry.author}</span>
                            <span>{dateTime(entry.date)}</span>
                            <span class={d.historySha}>{entry.revision.slice(0, 7)}</span>
                          </span>
                        </button>
                        <Show when={opened()}>
                          <div class={d.diffPanel}>
                            <Show when={diffState()?.revision === entry.revision && diffState()?.loading}>
                              <p class="muted" role="status">差分を読み込み中…</p>
                            </Show>
                            <Show when={diffState()?.revision === entry.revision && !diffState()?.loading && diffState()?.error}>
                              {err => <p role="alert">{err()}</p>}
                            </Show>
                            <Show when={diffState()?.revision === entry.revision && !diffState()?.loading && !diffState()?.error}>
                              <Show
                                when={diffState()?.diff?.trim()}
                                fallback={<p class="muted">表示できる差分はありません。</p>}
                              >
                                {diff => (
                                  <pre class={d.diffPre}>
                                    <For each={diff().split('\n')}>
                                      {line => {
                                        const cls = line.startsWith('+') && !line.startsWith('+++')
                                          ? d.diffAdd
                                          : line.startsWith('-') && !line.startsWith('---')
                                            ? d.diffDel
                                            : line.startsWith('@@')
                                              ? d.diffHunk
                                              : undefined;
                                        return <span class={cls}>{line + '\n'}</span>;
                                      }}
                                    </For>
                                  </pre>
                                )}
                              </Show>
                            </Show>
                          </div>
                        </Show>
                      </div>
                    );
                  }}
                </For>
              </div>
            </Show>
          </Show>
        </Show>
      </Show>

      <Show when={showImport()}>
        <SourceImportDialog
          appId={props.appId}
          projectId={props.projectId}
          online={props.screen.online}
          onClose={() => setShowImport(false)}
          onApplied={handleApplied}
        />
      </Show>
    </section>
  );
}
