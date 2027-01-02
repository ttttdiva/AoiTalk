import type { components } from './api-types.gen';
import { api, ApiError, json, request } from '../../platform';
import type { PlaybackSettings, RuntimeOptions } from '../../../../../resources/seethrough-rig/runtime/index.js';
import { manage, part } from './api';

export type { ConversationState, PlaybackSettings, RigRuntime, RuntimeCapabilities } from '../../../../../resources/seethrough-rig/runtime/index.js';
export type Build = components['schemas']['BuildView'];
export type Preferences = components['schemas']['PlaybackSettingsView'];
export type Mode = Preferences['mode'];
export type Host = Awaited<ReturnType<typeof loadRig>>;
type Manifest = NonNullable<RuntimeOptions['manifest']> & {
  schema_version: number;
  model_format: string;
  model_format_version: number;
  model: string;
  settings?: string | null;
  preview: string;
  files: { path: string; sha256: string; size: number }[];
};

export function rigPath(character: string) {
  return `${manage}/${part(character)}/rig`;
}

export function playable(build?: Build) {
  return build?.model_format === 'seethrough-rig' && build.status === 'ready' && build.package_available !== false;
}

export function buildName(build: Build) {
  const label = build.display_name?.trim();
  return label && !/^[a-f0-9-]{36}$/i.test(label) ? `${label} · v${build.revision}` : `版${build.revision}`;
}

export function failure(reason: unknown) {
  if (reason instanceof ApiError) {
    if (reason.status === 401 || reason.status === 403) return 'アバターの利用権限を確認してください。';
    if (reason.status === 404 || reason.status === 410) return 'モデルが見つかりません。パッケージを取り込み直してください。';
    if (reason.status === 409) return '保存済みのモデルか設定が変わりました。再読み込みしてください。';
    if (reason.status === 413) return '保存容量またはファイルサイズの上限を超えています。';
    if (reason.status === 429) return '登録履歴または処理待ちの上限に達しました。';
    if (reason.status === 0) return 'サーバーに接続できません。接続を確認してください。';
  }
  return 'このモデルを再生できません。モデルの形式とブラウザーの描画設定を確認してください。';
}

function validate(value: boolean): asserts value {
  if (!value) throw new ApiError(409, 'モデルと登録情報が一致しません。');
}

async function verify(data: ArrayBuffer, digest: string, signal: AbortSignal) {
  // The server checks the immutable package too. Never mix files across revisions.
  validate(/^[a-f0-9]{64}$/.test(digest));
  const hash = await crypto.subtle.digest('SHA-256', data);
  signal.throwIfAborted();
  validate(Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('') === digest);
}

function checkManifest(value: unknown): Manifest {
  const m = value as Manifest;
  validate(m?.schema_version === 1 && m.model_format === 'seethrough-rig' && m.model_format_version === 1 &&
    m.runtime?.abi === 1 && m.model === 'model.json' && m.preview === 'preview.png' &&
    (m.settings == null || m.settings === 'settings.json') && !!m.profile &&
    Array.isArray(m.files) && m.files.length > 1 && m.files.length < 64);
  const names = new Set<string>();
  let total = 0;
  for (const file of m.files) {
    validate(typeof file.path === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(file.path) &&
      !file.path.includes('..') && !names.has(file.path.toLowerCase()) && /^[a-f0-9]{64}$/.test(file.sha256) &&
      Number.isSafeInteger(file.size) && file.size > 0);
    names.add(file.path.toLowerCase());
    total += file.size;
  }
  validate(total <= 128 * 1024 ** 2 && names.has(m.model) && names.has(m.preview) &&
    (!m.settings || names.has(m.settings)));
  return m;
}

export function settingsPath(character: string, build: string, mode: Mode) {
  return `${rigPath(character)}/builds/${part(build)}/playback-settings?mode=${mode}`;
}

function checkSettings(data: Preferences, character: string, build: string, mode: Mode) {
  validate(data.character_id === character && data.build_id === build && data.mode === mode &&
    data.schema_version === 1 && Number.isSafeInteger(data.revision) && data.revision >= 0 &&
    (mode === 'conversation-v1' || !data.editable));
}

export async function saveSettings(previous: Preferences, settings: PlaybackSettings | null, signal: AbortSignal) {
  const { character_id, build_id, mode, manifest_sha256, revision } = previous;
  validate(previous.editable && mode === 'conversation-v1');
  const data = await api<Preferences>(settingsPath(character_id, build_id, mode), {
    ...json(settings ? 'PATCH' : 'DELETE', {
      expected_revision: revision, manifest_sha256, ...(settings && { settings }),
    }), signal,
  });
  checkSettings(data, character_id, build_id, mode);
  validate(data.manifest_sha256 === manifest_sha256 && data.revision > revision);
  return data;
}

// Verified package assets are immutable per build+digest, so keep the bytes
// in memory: remounting an avatar must not refetch and re-hash the whole
// package. The manifest and playback settings are still read fresh on every
// load, and nothing renders from cache without that authorized read first.
const assetCache = new Map<string, ArrayBuffer>();
let assetCacheBytes = 0;
const ASSET_CACHE_LIMIT = 192 * 1024 ** 2;

export async function verifiedAsset(key: string, size: number, digest: string, signal: AbortSignal,
  read: () => Promise<ArrayBuffer>) {
  const hit = assetCache.get(key);
  if (hit) {
    assetCache.delete(key);
    assetCache.set(key, hit);
    return hit.slice(0);
  }
  const body = await read();
  validate(body.byteLength === size);
  await verify(body, digest, signal);
  if (body.byteLength <= ASSET_CACHE_LIMIT) {
    assetCache.set(key, body);
    assetCacheBytes += body.byteLength;
    while (assetCacheBytes > ASSET_CACHE_LIMIT) {
      const oldest = assetCache.keys().next().value as string;
      assetCacheBytes -= assetCache.get(oldest)!.byteLength;
      assetCache.delete(oldest);
    }
  }
  return body.slice(0);
}

/** The immutable 87 runtime owns all simulation and WebGL. The host supplies
 * authenticated, no-store reads bound to one server-issued asset inventory. */
export async function loadRig(canvas: HTMLCanvasElement, character: string, build: string,
  mode: Mode, signal: AbortSignal) {
  const base = `${rigPath(character)}/assets/${part(build)}/`;
  const [library, snapshot, bytes] = await Promise.all([
    import('../../../../../resources/seethrough-rig/runtime/index.js'),
    api<Preferences>(settingsPath(character, build, mode), { signal }),
    request(base + 'manifest.json', { signal }).then(response => response.arrayBuffer()),
  ]);
  signal.throwIfAborted();
  checkSettings(snapshot, character, build, mode);
  await verify(bytes, snapshot.manifest_sha256, signal);
  const manifest = checkManifest(JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes)));
  const inventory = new Map(manifest.files.map(item => [base + item.path, item]));
  const asset = async (path: string) => {
    const expected = inventory.get(path);
    if (!expected) throw new ApiError(409, 'モデルの参照先が不正です。');
    return verifiedAsset(`${character}/${build}/${expected.path}/${expected.sha256}`,
      expected.size, expected.sha256, signal,
      async () => (await request(path, { signal })).arrayBuffer());
  };
  const runtime = await library.RigRuntime.create(canvas, base + manifest.model, {
    manifest, signal,
    profile: { ...manifest.profile, id: mode, ...(mode === 'comparison-v1' && { wind: 0, windBlow: 0 }) },
    pixelRatio: Math.min(2, window.devicePixelRatio || 1),
    ...(manifest.settings && { settingsUrl: base + manifest.settings }),
    ...(snapshot.editable && { playbackSettings: library.validatePlaybackSettings(snapshot.effective) }),
    fetch: async input => {
      validate(typeof input === 'string' && [base + manifest.model, base + manifest.settings].includes(input));
      return new Response(await asset(String(input)), { headers: { 'Content-Type': 'application/json' } });
    },
    loadImage: async url => {
      const blob = new Blob([await asset(url)], { type: 'image/png' });
      const temporary = URL.createObjectURL(blob);
      try {
        const image = new Image();
        image.src = temporary;
        await image.decode();
        signal.throwIfAborted();
        return image;
      } finally {
        URL.revokeObjectURL(temporary);
      }
    },
  });
  try {
    signal.throwIfAborted();
    validate(!snapshot.editable || runtime.capabilities.coreRef === 'canonical');
    runtime.resize();
    runtime.step(0);
    return { library, runtime, snapshot };
  } catch (error) {
    runtime.dispose();
    throw error;
  }
}
