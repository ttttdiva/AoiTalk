/**
 * Persistent offline storage (IndexedDB) and verified downloader for chibi-runtime@0.6.0 models.
 */
import {
  CHIBI_MODEL_ASSETS,
  CHIBI_RUNTIME_VERSION,
  CHIBI_TOTAL_BYTES,
  DEFAULT_LOCAL_TTS_SETTINGS,
  clampSpeed,
  normalizeBackendMode,
  normalizeVoice,
  verifyModelAsset,
  type ChibiLocalTtsSettings,
  type ChibiModelAsset,
  type ChibiModelAssetId,
} from './catalog';

const DB_NAME = 'aoitalk-chibi-tts-v020';
const DB_VERSION = 1;
const FILE_STORE = 'files';
const META_STORE = 'meta';
const META_KEY = 'installed';
const SETTINGS_KEY = 'aoitalk-local-tts-settings:v1';

export interface InstalledModelMeta {
  version: string;
  installedAt: string;
  totalBytes: number;
  files: Record<ChibiModelAssetId, { filename: string; size: number; sha256: string }>;
}

export interface LoadedModelBundle {
  tts: Uint8Array;
  yomi: Uint8Array;
  words: Uint8Array;
  meta: InstalledModelMeta;
}

export interface InstallProgress {
  loadedBytes: number;
  totalBytes: number;
  fraction: number;
  currentFile: string;
  stage: 'downloading' | 'verifying' | 'saving';
}

export interface ModelStorageAdapter {
  getFile(id: ChibiModelAssetId): Promise<Uint8Array | null>;
  putFile(id: ChibiModelAssetId, bytes: Uint8Array): Promise<void>;
  getMeta(): Promise<InstalledModelMeta | null>;
  putMeta(meta: InstalledModelMeta): Promise<void>;
  clear(): Promise<void>;
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') {
      reject(new Error('このブラウザ環境では IndexedDB を利用できません。'));
      return;
    }
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(FILE_STORE)) db.createObjectStore(FILE_STORE);
      if (!db.objectStoreNames.contains(META_STORE)) db.createObjectStore(META_STORE);
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error('IndexedDB を開けませんでした。'));
  });
}

async function idbTransaction<T>(
  storeName: string,
  mode: IDBTransactionMode,
  fn: (store: IDBObjectStore) => IDBRequest<T>,
): Promise<T> {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, mode);
    const store = tx.objectStore(storeName);
    const req = fn(store);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error('IndexedDB 操作に失敗しました。'));
    tx.oncomplete = () => db.close();
    tx.onerror = () => db.close();
    tx.onabort = () => db.close();
  });
}

export function createIndexedDbStorage(): ModelStorageAdapter {
  return {
    async getFile(id) {
      const result = await idbTransaction<ArrayBuffer | Uint8Array | undefined>(
        FILE_STORE,
        'readonly',
        store => store.get(id),
      );
      if (!result) return null;
      return result instanceof Uint8Array ? result : new Uint8Array(result);
    },
    async putFile(id, bytes) {
      const copy = new Uint8Array(bytes.byteLength);
      copy.set(bytes);
      await idbTransaction(FILE_STORE, 'readwrite', store => store.put(copy.buffer, id));
    },
    async getMeta() {
      const result = await idbTransaction<InstalledModelMeta | undefined>(
        META_STORE,
        'readonly',
        store => store.get(META_KEY),
      );
      return result ?? null;
    },
    async putMeta(meta) {
      await idbTransaction(META_STORE, 'readwrite', store => store.put(meta, META_KEY));
    },
    async clear() {
      const db = await openDb();
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction([FILE_STORE, META_STORE], 'readwrite');
        tx.objectStore(FILE_STORE).clear();
        tx.objectStore(META_STORE).clear();
        tx.oncomplete = () => {
          db.close();
          resolve();
        };
        tx.onerror = () => {
          db.close();
          reject(tx.error ?? new Error('モデルデータの削除に失敗しました。'));
        };
      });
    },
  };
}

const defaultStorage = createIndexedDbStorage();

async function downloadAssetBytes(
  asset: ChibiModelAsset,
  baseLoaded: number,
  onProgress: ((progress: InstallProgress) => void) | undefined,
  signal: AbortSignal | undefined,
  fetchImpl: typeof fetch,
): Promise<Uint8Array> {
  const requestInit: RequestInit = { mode: 'cors', credentials: 'omit' };
  if (signal) requestInit.signal = signal;
  const response = await fetchImpl(asset.url, requestInit);
  if (!response.ok) {
    throw new Error(`${asset.filename} の取得に失敗しました (${response.status} ${response.statusText})`);
  }

  if (!response.body) {
    const buffer = await response.arrayBuffer();
    const bytes = new Uint8Array(buffer);
    onProgress?.({
      loadedBytes: Math.min(CHIBI_TOTAL_BYTES, baseLoaded + bytes.byteLength),
      totalBytes: CHIBI_TOTAL_BYTES,
      fraction: Math.min(1, (baseLoaded + bytes.byteLength) / CHIBI_TOTAL_BYTES),
      currentFile: asset.filename,
      stage: 'downloading',
    });
    return bytes;
  }

  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let received = 0;

  for (;;) {
    if (signal?.aborted) {
      await reader.cancel().catch(() => {});
      throw new DOMException('インストールを中断しました。', 'AbortError');
    }
    const { done, value } = await reader.read();
    if (done) break;
    received += value.byteLength;
    if (received > asset.size) {
      await reader.cancel().catch(() => {});
      throw new Error(`${asset.filename}: 想定サイズ (${asset.size}B) を超過しました。`);
    }
    chunks.push(value);
    const loadedBytes = Math.min(CHIBI_TOTAL_BYTES, baseLoaded + received);
    onProgress?.({
      loadedBytes,
      totalBytes: CHIBI_TOTAL_BYTES,
      fraction: loadedBytes / CHIBI_TOTAL_BYTES,
      currentFile: asset.filename,
      stage: 'downloading',
    });
  }

  const bytes = new Uint8Array(received);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return bytes;
}

export async function installChibiModels(options: {
  onProgress?: (progress: InstallProgress) => void;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
  storage?: ModelStorageAdapter;
} = {}): Promise<InstalledModelMeta> {
  const storage = options.storage ?? defaultStorage;
  const fetchImpl = options.fetchImpl ?? fetch;
  const downloaded = new Map<ChibiModelAssetId, Uint8Array>();
  let completedBytes = 0;

  try {
    for (const asset of CHIBI_MODEL_ASSETS) {
      options.onProgress?.({
        loadedBytes: completedBytes,
        totalBytes: CHIBI_TOTAL_BYTES,
        fraction: completedBytes / CHIBI_TOTAL_BYTES,
        currentFile: asset.filename,
        stage: 'downloading',
      });

      const bytes = await downloadAssetBytes(
        asset,
        completedBytes,
        options.onProgress,
        options.signal,
        fetchImpl,
      );

      options.onProgress?.({
        loadedBytes: completedBytes + asset.size,
        totalBytes: CHIBI_TOTAL_BYTES,
        fraction: (completedBytes + asset.size) / CHIBI_TOTAL_BYTES,
        currentFile: asset.filename,
        stage: 'verifying',
      });

      const verified = await verifyModelAsset(asset, bytes);
      if (!verified.ok) {
        throw new Error(verified.reason);
      }
      downloaded.set(asset.id, bytes);
      completedBytes += asset.size;
    }

    options.onProgress?.({
      loadedBytes: CHIBI_TOTAL_BYTES,
      totalBytes: CHIBI_TOTAL_BYTES,
      fraction: 1,
      currentFile: '保存中',
      stage: 'saving',
    });

    for (const asset of CHIBI_MODEL_ASSETS) {
      await storage.putFile(asset.id, downloaded.get(asset.id)!);
    }

    const meta: InstalledModelMeta = {
      version: CHIBI_RUNTIME_VERSION,
      installedAt: new Date().toISOString(),
      totalBytes: CHIBI_TOTAL_BYTES,
      files: {
        tts: {
          filename: CHIBI_MODEL_ASSETS[0]!.filename,
          size: CHIBI_MODEL_ASSETS[0]!.size,
          sha256: CHIBI_MODEL_ASSETS[0]!.sha256,
        },
        yomi: {
          filename: CHIBI_MODEL_ASSETS[1]!.filename,
          size: CHIBI_MODEL_ASSETS[1]!.size,
          sha256: CHIBI_MODEL_ASSETS[1]!.sha256,
        },
        words: {
          filename: CHIBI_MODEL_ASSETS[2]!.filename,
          size: CHIBI_MODEL_ASSETS[2]!.size,
          sha256: CHIBI_MODEL_ASSETS[2]!.sha256,
        },
      },
    };
    await storage.putMeta(meta);
    return meta;
  } catch (error) {
    await storage.clear().catch(() => {});
    throw error;
  }
}

export async function getInstalledChibiMeta(
  storage: ModelStorageAdapter = defaultStorage,
): Promise<InstalledModelMeta | null> {
  try {
    const meta = await storage.getMeta();
    if (!meta || meta.version !== CHIBI_RUNTIME_VERSION) return null;
    for (const asset of CHIBI_MODEL_ASSETS) {
      const entry = meta.files?.[asset.id];
      if (!entry || entry.size !== asset.size || entry.sha256 !== asset.sha256) return null;
    }
    return meta;
  } catch {
    return null;
  }
}

export async function loadInstalledChibiModels(
  storage: ModelStorageAdapter = defaultStorage,
): Promise<LoadedModelBundle | null> {
  const meta = await getInstalledChibiMeta(storage);
  if (!meta) return null;
  const [tts, yomi, words] = await Promise.all([
    storage.getFile('tts'),
    storage.getFile('yomi'),
    storage.getFile('words'),
  ]);
  if (!tts || !yomi || !words) return null;
  if (
    tts.byteLength !== CHIBI_MODEL_ASSETS[0]!.size ||
    yomi.byteLength !== CHIBI_MODEL_ASSETS[1]!.size ||
    words.byteLength !== CHIBI_MODEL_ASSETS[2]!.size
  ) {
    return null;
  }
  return { tts, yomi, words, meta };
}

export async function removeChibiModels(
  storage: ModelStorageAdapter = defaultStorage,
): Promise<void> {
  await storage.clear();
}

export function readLocalTtsSettings(): ChibiLocalTtsSettings {
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (!raw) return { ...DEFAULT_LOCAL_TTS_SETTINGS };
    const parsed = JSON.parse(raw) as Partial<ChibiLocalTtsSettings>;
    return {
      autoRead: parsed.autoRead === true,
      voice: normalizeVoice(parsed.voice),
      speed: clampSpeed(Number(parsed.speed)),
      backendMode: normalizeBackendMode(parsed.backendMode),
    };
  } catch {
    return { ...DEFAULT_LOCAL_TTS_SETTINGS };
  }
}

export function writeLocalTtsSettings(settings: ChibiLocalTtsSettings): void {
  try {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
  } catch {
    /* Private browsing or disabled storage. */
  }
}
