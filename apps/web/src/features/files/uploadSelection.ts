import { ApiError } from '../../platform';
import { join, segment } from './locations';
import type { Upload } from './mutations';

type Handle = FileSystemDirectoryHandle | FileSystemFileHandle;
type DropItem = DataTransferItem & { getAsFileSystemHandle?: () => Promise<Handle | null> };
type UploadNode = FileSystemEntry | Handle;

function unreadable(): never {
  throw new ApiError(400, 'ファイルまたはフォルダの内容を取得できません。');
}

function selected(file: File, relative = file.webkitRelativePath): Upload {
  if (['inode/directory', 'application/x-directory'].includes(file.type)) unreadable();
  if (!relative) return { file };
  const parts = relative.split('/').map(segment);
  if (parts.at(-1) !== file.name) unreadable();
  return { file, relative };
}

export function pickedFiles(files: File[], folder: boolean) {
  if (!files.length) throw new ApiError(400, 'フォルダ内に送信できるファイルがありません。');
  return files.map(file => {
    if (folder && !file.webkitRelativePath?.includes('/')) unreadable();
    return selected(file);
  });
}

async function* children(node: UploadNode): AsyncGenerator<UploadNode> {
  if ('kind' in node) {
    if (node.kind !== 'directory') unreadable();
    yield* node.values();
    return;
  }
  if (!node.isDirectory) unreadable();
  const reader = (node as FileSystemDirectoryEntry).createReader();
  // A reader may return many batches. Only an empty batch marks the end.
  while (true) {
    const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
    if (!batch.length) return;
    yield* batch;
  }
}

async function collect(node: UploadNode, parent: string, files: Upload[], signal: AbortSignal) {
  signal.throwIfAborted();
  const path = join(parent, segment(node.name));
  if ('kind' in node && node.kind === 'file') {
    files.push(selected(await node.getFile(), parent ? path : undefined));
  } else if ('isFile' in node && node.isFile) {
    const file = await new Promise<File>((resolve, reject) => (node as FileSystemFileEntry).file(resolve, reject));
    files.push(selected(file, parent ? path : undefined));
  } else {
    for await (const child of children(node)) await collect(child, path, files, signal);
  }
}

// DataTransfer is protected once the drop handler returns. Capture every root
// synchronously and never substitute the FileList placeholder for a failed tree.
export function captureDrop(data: DataTransfer) {
  const items = Array.from(data.items ?? []).filter(item => item.kind === 'file');
  const files = Array.from(data.files ?? []);
  if (!items.length && !files.length && !data.types?.includes('Files')) return;
  const roots = items.map((item: DropItem) => {
    try {
      const entry = item.webkitGetAsEntry?.();
      if (entry) return entry;
      if (item.getAsFileSystemHandle) return item.getAsFileSystemHandle().catch(() => null);
      return item.getAsFile();
    } catch {
      return null;
    }
  });
  return async (signal: AbortSignal): Promise<Upload[]> => {
    if (!roots.length) return pickedFiles(files, false);
    const uploads: Upload[] = [];
    try {
      for (const root of roots) {
        const node = await root;
        if (!node) unreadable();
        const before = uploads.length;
        if (node instanceof File) uploads.push(selected(node));
        else await collect(node, '', uploads, signal);
        if (uploads.length === before) throw new ApiError(400, '「' + node.name + '」内に送信できるファイルがありません。');
      }
    } catch (reason) {
      if (reason instanceof ApiError || signal.aborted) throw reason;
      unreadable();
    }
    return uploads;
  };
}
