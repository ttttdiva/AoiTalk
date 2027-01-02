import { createEffect, createMemo, createSignal, For, Match, Show, Switch } from 'solid-js';
import { Icon } from '../../Icon';
import { api, ApiError, message } from '../../platform';
import styles from './register.module.css';

interface ProjectFileEntry {
  name: string;
  path: string;
}

interface ProjectFileListing {
  current_path?: string;
  parent_path?: string | null;
  can_go_up?: boolean;
  directories?: ProjectFileEntry[];
  files?: ProjectFileEntry[];
}

type LoadState =
  | { kind: 'loading' }
  | { kind: 'error'; error: string }
  | { kind: 'ready'; directories: ProjectFileEntry[]; files: ProjectFileEntry[] };

function cleanPath(value: string) {
  return value.replaceAll('\\', '/').replace(/^\/+|\/+$/g, '');
}

export function ProjectSourcePicker(props: {
  projectId: string;
  selectedPath: string;
  disabled?: boolean;
  onSelect: (path: string, isDirectory: boolean) => void;
  onClear?: () => void;
}) {
  const [currentPath, setCurrentPath] = createSignal('');
  const [revision, setRevision] = createSignal(0);
  const [state, setState] = createSignal<LoadState>({ kind: 'loading' });

  const projectId = createMemo(() => props.projectId);

  // Reset folder path when project changes.
  createEffect(projectId, () => {
    setCurrentPath('');
  });

  const listKey = createMemo(() => `${projectId()}\0${currentPath()}\0${revision()}`);

  createEffect(
    listKey,
    () => {
      const targetProjectId = projectId();
      const path = currentPath();
      if (!targetProjectId) {
        setState({ kind: 'ready', directories: [], files: [] });
        return;
      }
      const controller = new AbortController();
      setState({ kind: 'loading' });
      const params = new URLSearchParams();
      if (path) params.set('path', path);
      params.set('details', '0');
      const url = `/api/projects/${encodeURIComponent(targetProjectId)}/files?${params.toString()}`;
      api<ProjectFileListing>(url, { signal: controller.signal })
        .then(data => {
          if (controller.signal.aborted) return;
          if (!Array.isArray(data.directories) || !Array.isArray(data.files)) {
            throw new ApiError(502, 'フォルダの内容を読み取れませんでした。');
          }
          setState({
            kind: 'ready',
            directories: data.directories.map(d => ({ name: d.name, path: cleanPath(d.path || (path ? `${path}/${d.name}` : d.name)) })),
            files: data.files.map(f => ({ name: f.name, path: cleanPath(f.path || (path ? `${path}/${f.name}` : f.name)) })),
          });
        })
        .catch(reason => {
          if (controller.signal.aborted) return;
          setState({ kind: 'error', error: message(reason) });
        });
      return () => controller.abort();
    },
  );

  const segments = createMemo(() => {
    const raw = cleanPath(currentPath());
    if (!raw) return [] as { name: string; path: string }[];
    const parts = raw.split('/');
    return parts.map((name, index) => ({
      name,
      path: parts.slice(0, index + 1).join('/'),
    }));
  });

  const visibleSegments = createMemo(() => {
    const segs = segments();
    if (segs.length <= 2) {
      return { collapsed: [] as { name: string; path: string }[], shown: segs };
    }
    return {
      collapsed: segs.slice(0, -1),
      shown: [segs[segs.length - 1]!],
    };
  });

  function goUp() {
    const segs = segments();
    if (!segs.length) return;
    setCurrentPath(segs.length > 1 ? segs[segs.length - 2]!.path : '');
  }

  return (
    <div class={styles.picker} aria-label="プロジェクト内のファイル一覧">
      <div class={styles.pickerBar}>
        <button
          type="button"
          class={`outline ${styles.pickerActionBtn}`}
          disabled={props.disabled || !currentPath()}
          onClick={goUp}
          aria-label="上のフォルダへ"
        >
          <Icon name="back" />上へ
        </button>
        <nav class={styles.breadcrumbs} aria-label="フォルダの階層">
          <button
            type="button"
            class={`${styles.crumbBtn} ${styles.crumbRoot}`}
            disabled={props.disabled || !currentPath()}
            onClick={() => setCurrentPath('')}
            title="ルート"
          >
            ルート
          </button>
          <Show when={visibleSegments().collapsed.length > 0}>
            <span class={styles.crumbSep} aria-hidden="true">/</span>
            <span
              class={styles.crumbEllipsis}
              title={visibleSegments().collapsed.map(s => s.name).join(' / ')}
            >
              …
            </span>
          </Show>
          <For each={visibleSegments().shown}>
            {seg => (
              <>
                <span class={styles.crumbSep} aria-hidden="true">/</span>
                <button
                  type="button"
                  class={styles.crumbBtn}
                  disabled={props.disabled || seg.path === currentPath()}
                  onClick={() => setCurrentPath(seg.path)}
                  title={seg.path}
                >
                  <span class={styles.crumbLabel}>{seg.name}</span>
                </button>
              </>
            )}
          </For>
        </nav>
        <Show when={currentPath()}>
          <button
            type="button"
            class={`outline ${styles.pickerActionBtn}`}
            disabled={props.disabled}
            onClick={() => props.onSelect(currentPath(), true)}
          >
            このフォルダを登録
          </button>
        </Show>
      </div>

      <div class={styles.pickerList} role="listbox" aria-label="フォルダとファイル">
        <Switch>
          <Match when={state().kind === 'loading'}>
            <p role="status" class={styles.pickerEmpty}>読み込み中…</p>
          </Match>
          <Match when={state().kind === 'error'}>
            <div class={styles.pickerError}>
              <p role="alert">{(state() as { kind: 'error'; error: string }).error}</p>
              <button
                type="button"
                class="outline"
                disabled={props.disabled}
                onClick={() => setRevision(v => v + 1)}
              >
                再試行
              </button>
            </div>
          </Match>
          <Match when={state().kind === 'ready'}>
            {(() => {
              const ready = () => state() as { kind: 'ready'; directories: ProjectFileEntry[]; files: ProjectFileEntry[] };
              const empty = () => ready().directories.length === 0 && ready().files.length === 0;
              return (
                <Show
                  when={!empty()}
                  fallback={<p class={styles.pickerEmpty}>このフォルダにはファイルがありません。</p>}
                >
                  <For each={ready().directories}>
                    {dir => (
                      <button
                        type="button"
                        role="option"
                        aria-selected={props.selectedPath === dir.path ? 'true' : 'false'}
                        class={styles.pickerRow}
                        disabled={props.disabled}
                        title={dir.name}
                        onClick={() => setCurrentPath(dir.path)}
                      >
                        <Icon name="projects" />
                        <span class={styles.pickerRowName} title={dir.name}>{dir.name}</span>
                        <span class={styles.pickerRowKind}>フォルダ</span>
                      </button>
                    )}
                  </For>
                  <For each={ready().files}>
                    {file => (
                      <button
                        type="button"
                        role="option"
                        aria-selected={props.selectedPath === file.path ? 'true' : 'false'}
                        class={styles.pickerRow}
                        disabled={props.disabled}
                        title={file.name}
                        onClick={() => props.onSelect(file.path, false)}
                      >
                        <Icon name="docs" />
                        <span class={styles.pickerRowName} title={file.name}>{file.name}</span>
                        <Show when={props.selectedPath === file.path}>
                          <Icon name="check" />
                        </Show>
                      </button>
                    )}
                  </For>
                </Show>
              );
            })()}
          </Match>
        </Switch>
      </div>

      <Show when={props.selectedPath}>
        <div class={styles.pickerSelected}>
          <span class={styles.pickerSelectedPath} title={props.selectedPath}>
            選択中: {props.selectedPath}
          </span>
          <Show when={props.onClear}>
            <button
              type="button"
              class={`icon ${styles.pickerClearBtn}`}
              aria-label="選択を解除"
              title="選択を解除"
              disabled={props.disabled}
              onClick={() => props.onClear?.()}
            >
              <Icon name="close" />
            </button>
          </Show>
        </div>
      </Show>
    </div>
  );
}
