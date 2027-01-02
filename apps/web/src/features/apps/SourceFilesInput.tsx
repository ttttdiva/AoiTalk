import { createSignal, onSettled, Show } from 'solid-js';
import { api, ApiError, json, message, request } from '../../platform';
import { captureDrop, pickedFiles } from '../files/uploadSelection';
import styles from './register.module.css';

const appsBase = '/api/apps';

export interface SourceFileEntry {
  file: File;
  relative?: string;
}

export interface SourceImportFile {
  path: string;
  action: 'add' | 'modify' | 'unchanged';
  size_bytes?: number;
  incoming_sha256?: string;
  current_sha256?: string;
  protected?: boolean;
}

export interface SourceImportRejected {
  path: string;
  reason?: string;
}

export interface SourceImportSummary {
  added?: number;
  modified?: number;
  unchanged?: number;
  rejected?: number;
}

export interface SourceImportPreview {
  import_id?: string;
  base_revision?: string | null;
  expires_at?: string;
  files?: SourceImportFile[];
  rejected?: SourceImportRejected[];
  summary?: SourceImportSummary;
}

export interface SourcePreviewCounts {
  added: number;
  modified: number;
  unchanged: number;
  rejectedCount: number;
  changedLines: string[];
  rejectedLines: string[];
}

function sourceProjectQuery(projectId?: string) {
  return projectId ? '?project_id=' + encodeURIComponent(projectId) : '';
}

export async function previewSourceImport(
  appId: string,
  files: readonly SourceFileEntry[],
  projectId?: string,
): Promise<SourceImportPreview> {
  const form = new FormData();
  appendSourceFiles(form, files);
  const response = await request(
    appsBase + '/' + encodeURIComponent(appId) + '/source-imports/preview' + sourceProjectQuery(projectId),
    { method: 'POST', body: form },
  );
  const data = (await response.json()) as SourceImportPreview & { preview?: SourceImportPreview };
  const parsed = data.preview ?? data;
  if (!parsed.import_id) {
    throw new ApiError(502, '差分プレビュー結果を確認できませんでした。');
  }
  return parsed;
}

export async function applySourceImport(
  appId: string,
  preview: SourceImportPreview,
  projectId?: string,
): Promise<void> {
  const importId = preview.import_id;
  if (!importId) {
    throw new ApiError(502, '取り込みIDを確認できませんでした。');
  }
  await api(
    appsBase + '/' + encodeURIComponent(appId) + '/source-imports/' + encodeURIComponent(importId) + '/apply' + sourceProjectQuery(projectId),
    json('POST', {
      expected_revision: preview.base_revision ?? null,
      delete_paths: [],
    }),
  );
}

export function summarizeSourcePreview(preview: SourceImportPreview): SourcePreviewCounts {
  const files = Array.isArray(preview.files) ? preview.files : [];
  const rejected = Array.isArray(preview.rejected) ? preview.rejected : [];
  const addedFiles = files.filter(item => item.action === 'add');
  const modifiedFiles = files.filter(item => item.action === 'modify');
  const unchangedFiles = files.filter(item => item.action === 'unchanged');
  const added = preview.summary?.added ?? addedFiles.length;
  const modified = preview.summary?.modified ?? modifiedFiles.length;
  const unchanged = preview.summary?.unchanged ?? unchangedFiles.length;
  const rejectedCount = preview.summary?.rejected ?? rejected.length;
  const changedLines = [
    ...addedFiles.map(item => `+ ${item.path}`),
    ...modifiedFiles.map(item => `~ ${item.path}`),
  ];
  const rejectedLines = rejected.map(item => (item.reason ? `${item.path}: ${item.reason}` : item.path));
  return {
    added,
    modified,
    unchanged,
    rejectedCount,
    changedLines,
    rejectedLines,
  };
}

export function formatRejectedNotice(preview: SourceImportPreview): string {
  const { rejectedCount, rejectedLines } = summarizeSourcePreview(preview);
  if (rejectedCount <= 0) return '';
  const detail = rejectedLines.slice(0, 3).join(' ／ ');
  const more = rejectedLines.length > 3 ? ` ほか${rejectedLines.length - 3}件` : '';
  return detail
    ? `対象外のファイル ${rejectedCount}件 は取り込まれませんでした（${detail}${more}）。`
    : `対象外のファイル ${rejectedCount}件 は取り込まれませんでした。`;
}

function inferFileStem(name: string): string {
  const normalized = name.replaceAll('\\', '/').replace(/\/+$/, '');
  const baseName = normalized.split('/').pop() ?? normalized;
  if (!baseName) return '';
  const dot = baseName.lastIndexOf('.');
  if (dot > 0) return baseName.slice(0, dot);
  return baseName;
}

export function inferSourceUploadName(files: readonly SourceFileEntry[]): string {
  if (!files.length) return '';
  const first = files[0]!;
  if (first.relative && first.relative.includes('/')) {
    return first.relative.split('/')[0] ?? '';
  }
  return inferFileStem(first.file.name);
}

export function summarizeSourceUpload(files: readonly SourceFileEntry[]): string {
  if (!files.length) return '';
  const first = files[0]!;
  if (first.relative && first.relative.includes('/')) {
    const folder = first.relative.split('/')[0] ?? '';
    return `${folder}/（${files.length}件のファイル）`;
  }
  if (files.length === 1) return first.file.name;
  return `${first.file.name} ほか ${files.length - 1}件`;
}

export function appendSourceFiles(form: FormData, files: readonly SourceFileEntry[]) {
  for (const entry of files) {
    form.append('files', entry.file);
    form.append('relative_paths', entry.relative || entry.file.name);
  }
}

function normalizeReadError(reason: unknown): string {
  return message(reason).replace('「フォルダを送信」', '「フォルダを選ぶ」');
}

export function SourceFilesInput(props: {
  files: readonly SourceFileEntry[];
  disabled?: boolean;
  onChange: (files: SourceFileEntry[]) => void;
  onReadingChange?: (reading: boolean) => void;
}) {
  const [dragging, setDragging] = createSignal(false);
  const [reading, setReading] = createSignal(false);
  const [readError, setReadError] = createSignal('');

  let fileInput!: HTMLInputElement;
  let folderInput!: HTMLInputElement;
  let activeRead: AbortController | undefined;

  onSettled(() => () => {
    activeRead?.abort();
  });

  function setBusyReading(next: boolean) {
    setReading(next);
    props.onReadingChange?.(next);
  }

  function applyPicked(list: File[], isFolder: boolean) {
    if (props.disabled || reading()) return;
    activeRead?.abort();
    activeRead = undefined;
    setReadError('');
    try {
      const next = pickedFiles(list, isFolder).map(({ file, relative }) => (
        relative ? { file, relative } : { file }
      ));
      props.onChange(next);
    } catch (reason) {
      setReadError(normalizeReadError(reason));
    }
  }

  async function onDrop(e: DragEvent) {
    e.preventDefault();
    setDragging(false);
    if (props.disabled || reading() || !e.dataTransfer) return;

    const load = captureDrop(e.dataTransfer);
    if (!load) return;

    activeRead?.abort();
    const controller = new AbortController();
    activeRead = controller;
    setReadError('');
    setBusyReading(true);
    try {
      const loaded = await load(controller.signal);
      if (controller.signal.aborted) return;
      if (!loaded.length) {
        setReadError('送信できるファイルがありません。');
        return;
      }
      props.onChange(loaded.map(({ file, relative }) => (relative ? { file, relative } : { file })));
    } catch (reason) {
      if (controller.signal.aborted) return;
      setReadError(normalizeReadError(reason));
    } finally {
      if (activeRead === controller) {
        activeRead = undefined;
        setBusyReading(false);
      }
    }
  }

  const controlsDisabled = () => !!props.disabled || reading();

  return (
    <div
      class={styles.dropZone}
      role="group"
      aria-label="取り込むファイル"
      data-drag={dragging() ? 'yes' : 'no'}
      onDragOver={e => {
        e.preventDefault();
        if (!controlsDisabled()) setDragging(true);
      }}
      onDragLeave={e => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
      }}
      onDrop={e => void onDrop(e)}
    >
      <input
        ref={fileInput}
        type="file"
        multiple
        class={styles.hiddenInput}
        aria-label="ファイル・ZIPを選択"
        disabled={controlsDisabled()}
        onChange={e => {
          const list = Array.from(e.currentTarget.files ?? []);
          if (list.length) applyPicked(list, false);
          e.currentTarget.value = '';
        }}
      />
      <input
        ref={folderInput}
        type="file"
        multiple
        webkitdirectory=""
        class={styles.hiddenInput}
        aria-label="フォルダを選択"
        disabled={controlsDisabled()}
        onChange={e => {
          const list = Array.from(e.currentTarget.files ?? []);
          if (list.length) applyPicked(list, true);
          e.currentTarget.value = '';
        }}
      />

      <div class={styles.dropActions}>
        <button
          type="button"
          class="outline"
          disabled={controlsDisabled()}
          onClick={() => fileInput.click()}
        >
          ファイル・ZIPを選ぶ
        </button>
        <button
          type="button"
          class="outline"
          disabled={controlsDisabled()}
          onClick={() => folderInput.click()}
        >
          フォルダを選ぶ
        </button>
      </div>

      <Show when={reading()}>
        <p class={styles.readState} role="status">ファイルを読み込み中…</p>
      </Show>

      <Show when={readError()}>
        <p role="alert">{readError()}</p>
      </Show>

      <Show when={props.files.length > 0}>
        <div class={styles.fileSummary}>
          <span class={styles.fileSummaryName}>{summarizeSourceUpload(props.files)}</span>
          <button
            type="button"
            class="outline"
            disabled={controlsDisabled()}
            onClick={() => {
              setReadError('');
              props.onChange([]);
            }}
          >
            クリア
          </button>
        </div>
      </Show>
    </div>
  );
}
