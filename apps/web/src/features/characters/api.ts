import type { components } from './api-types.gen';
import { ApiError, apiUrl, request } from '../../platform';

type Schemas = components['schemas'];
export type Shared = Schemas['SharedCharacterProfileModel'];
export type Version = Schemas['SharedCharacterRevisionModel'];
export type SharedSummary = Schemas['SharedCharacterListItemModel'];
export type Rig = Schemas['RigView'];

export type ImageGenTrigger = 'scene_change' | 'emotion_change' | 'every_n';

export interface ComfyUIConfig {
  workflow_path?: string;
  checkpoint?: string;
  lora?: string;
  lora_strength?: number;
  width?: number;
  height?: number;
  steps?: number;
  cfg?: number;
  sampler?: string;
  scheduler?: string;
  seed?: number;
  [key: string]: unknown;
}

export interface Character {
  id: string;
  name: string;
  slug: string;
  is_enabled: boolean;
  character_type: 'assistant' | 'roleplay';
  description?: string;
  personality_summary?: string;
  example_messages?: string;
  first_message?: string;
  alternate_greetings?: string[];
  recognition_aliases?: string[];
  system_prompt?: string;
  scenario?: string;
  model?: string;
  voice_engine?: string;
  voice_name?: string;
  voice_id?: string;
  speaker_id?: string;
  auto_image_gen?: boolean;
  image_gen_trigger?: ImageGenTrigger;
  image_gen_interval?: number;
  appearance_tags?: string;
  negative_tags?: string;
  comfyui_config?: ComfyUIConfig;
  shared_character_id?: string | null;
  shared_link?: Link | null;
  shared_profile_snapshot?: { profile?: Shared; revision?: number } | null;
  /** Opaque same-origin URLs resolved for the caller; absent when nothing is registered. */
  avatar_url?: string;
  portrait_url?: string;
}

/** Only same-origin API images are shown; anything else falls back to text. */
export function imageUrl(url: string | undefined): string | undefined {
  if (!url?.startsWith('/api/characters/')) return undefined;
  try { return apiUrl(url); } catch { return undefined; }
}
export interface Link {
  shared_id: string;
  revision: number;
  managed_by_other_user?: boolean | null;
  withdrawn?: boolean | null;
  has_update?: boolean | null;
  head_revision_id?: string | null;
  head_revision?: number | null;
  differences?: Record<string, { current: unknown; head: unknown }>;
}

export const manage = '/api/characters/manage';
export const shared = '/api/shared-characters';

export function part(key: string) {
  if (!key || key === '.' || key === '..' || /[\\/]/u.test(key)) throw new ApiError(400, 'キャラクターの指定が不正です。');
  return encodeURIComponent(key);
}

/** This client only lives for the authenticated view. Check the actual owner at
 * both ends of the contract, including responses to a registration or withdrawal. */
export function createSharedApi(actor: string, signal: AbortSignal) {
  async function checked<T extends { contract_version: string }>(url: string, init?: RequestInit, detach = false): Promise<T> {
    const res = await request(shared + url, detach ? { ...init } : { ...init, signal });
    if (!actor || res.headers.get('X-Shared-Character-Owner-Id') !== actor) {
      throw new ApiError(403, '共有プロフィールの所有者が一致しません。');
    }
    const data = await res.json() as T;
    if (!detach) signal.throwIfAborted();
    if (data.contract_version !== 'shared-characters/v1') throw new ApiError(409, '共有プロフィールの形式を確認してください。');
    return data;
  }

  let identity: Promise<void> | undefined;
  async function scoped<T extends { contract_version: string }>(url: string, init?: RequestInit, detach = false) {
    identity ??= checked<Schemas['ContextResponse']>('/context', undefined, detach).then(info => {
      if (info.owner_user_id !== actor) throw new ApiError(403, '共有プロフィールの本人確認に失敗しました。');
    });
    await identity;
    return checked<T>(url, init, detach);
  }
  return {
    async list() {
      return (await scoped<Schemas['ListResponse']>('/profiles?include_withdrawn=true')).shared_characters;
    },
    async revision(id: string, sharedId: string) {
      const data = await scoped<Schemas['RevisionResponse']>(`/revisions/${part(id)}`);
      const row = data.revision;
      if (row.shared_id !== sharedId || row.profile.shared_id !== sharedId || row.revision_id !== id) {
        throw new ApiError(409, '取得した版が選択したプロフィールに対応していません。');
      }
      return row;
    },
    async register(init: RequestInit) {
      return (await scoped<Schemas['RevisionResponse']>('/profiles', init, true)).revision;
    },
    async withdraw(id: string) {
      const data = await scoped<Schemas['WithdrawResponse']>(`/profiles/${part(id)}/withdraw`, { method: 'POST' }, true);
      if (data.shared_id !== id || !data.withdrawn) throw new ApiError(409, '撤回結果を確認できませんでした。');
    },
  };
}
