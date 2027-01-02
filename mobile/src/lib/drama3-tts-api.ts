/**
 * Native client boundary for the Drama3 character voice settings.
 *
 * The Drama3 runtime is a server-side service.  Native code must only call the
 * authenticated AoiTalk API; it must never use the runtime's loopback URL.  A
 * picked file URI is used for one multipart upload and is never written into
 * ``voice_parameters`` or a preview request.
 */

import { createApiRequestId, fetchApiAtServerFingerprint, fetchApiBytesAtServerFingerprint, isApiHttpError } from "./api-client";
import type { components } from "../types/api-types.gen";

export const DRAMA3_TTS_ENGINE = "drama3_tts" as const;
export const DRAMA3_MODEL_IDS = [
  "drama3-small",
  "drama3-q4_k",
  "drama3-q5_k",
] as const;
export type Drama3ModelId = (typeof DRAMA3_MODEL_IDS)[number];

export const DRAMA3_DEFAULT_MODEL: Drama3ModelId = "drama3-small";
export const DRAMA3_REFERENCE_ASSET_KEY = "drama3_reference_assets" as const;

export type Drama3VoiceParameters = {
  /** Character-specific service/model selector. */
  drama3_model?: Drama3ModelId;
  /** `none` or a server-owned absolute `voice.gguf` path. */
  drama3_voice?: "none" | string;
  /** Inline emotion/control tag text (the runtime consumes it in input). */
  drama3_emotion?: string;
  drama3_seed?: number;
  drama3_temperature?: number;
  drama3_top_k?: number;
  drama3_top_p?: number;
  /** Server metadata/ids are returned by the asset API and are not device paths. */
  drama3_reference_assets?: unknown[];
  [key: string]: unknown;
};

export type Drama3Asset = {
  id: string;
  name: string;
  transcript: string;
  durationSeconds: number;
  sizeBytes?: number;
  /** Backend metadata (relative_path is display/download metadata only). */
  path?: string;
  relativePath?: string;
  raw: Record<string, unknown>;
};

/** OpenAPI-generated request contract; do not hand-maintain wire fields here. */
export type Drama3PreviewRequest = components["schemas"]["Drama3PreviewRequest"];

type Drama3AssetEnvelope = {
  assets?: unknown[];
  total_duration_seconds?: unknown;
  max_duration_seconds?: unknown;
};

const VOICE_ASSETS_PATH = (characterId: string) =>
  `/api/characters/manage/${encodeURIComponent(characterId)}/voice-assets`;

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function asNonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

function asFiniteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/**
 * A path returned by the server may be POSIX, Windows drive, or UNC absolute.
 * Device URIs and URLs are never valid server paths.
 */
export function isServerAbsolutePath(value: unknown): value is string {
  if (typeof value !== "string") return false;
  const path = value.trim();
  if (!path || /^(?:file|content|blob|data|https?):\/\//i.test(path)) return false;
  return path.startsWith("/") || /^\\\\/.test(path) || /^[A-Za-z]:[\\/]/.test(path);
}

export function isDeviceFileUri(value: unknown): value is string {
  return typeof value === "string" && /^(?:file|content|blob|data):/i.test(value.trim());
}

function requireModel(value: unknown): Drama3ModelId {
  return (DRAMA3_MODEL_IDS as readonly string[]).includes(value as string)
    ? (value as Drama3ModelId)
    : DRAMA3_DEFAULT_MODEL;
}

function requirePath(value: unknown, label: string): string {
  if (!isServerAbsolutePath(value)) {
    throw new Error(`${label} はサーバーの絶対パスで指定してください。端末のファイルパスは使えません。`);
  }
  return value.trim();
}

export function readDrama3Parameters(value: unknown): Drama3VoiceParameters {
  const parameters = asRecord(value);
  const rawModel = parameters.drama3_model;
  const rawVoice = parameters.drama3_voice;
  const rawEmotion = parameters.drama3_emotion;
  const result: Drama3VoiceParameters = {
    ...parameters,
    drama3_model: requireModel(rawModel),
    drama3_voice: rawVoice == null || String(rawVoice).trim() === "" ? "none" : String(rawVoice).trim(),
  };
  if (rawEmotion !== undefined) result.drama3_emotion = Array.isArray(rawEmotion)
    ? rawEmotion.map(String).join(", ").trim()
    : String(rawEmotion).trim();
  for (const key of ["drama3_seed", "drama3_temperature", "drama3_top_k", "drama3_top_p"] as const) {
    const raw = parameters[key];
    if (raw === undefined || raw === null || raw === "") continue;
    const number = typeof raw === "number" ? raw : Number(raw);
    if (!Number.isFinite(number)) throw new Error(`Drama3 ${key.replace("drama3_", "")} は数値で指定してください。`);
    result[key] = number;
  }
  return result;
}

export function validateDrama3VoiceParameters(value: unknown): Drama3VoiceParameters {
  const result = readDrama3Parameters(value);
  const voice = result.drama3_voice ?? "none";
  if (voice !== "none") {
    requirePath(voice, "Drama3 voice");
    if (!voice.toLowerCase().endsWith(".voice.gguf")) throw new Error("Drama3 voice は .voice.gguf の絶対パスで指定してください。");
  }
  if (result.drama3_temperature !== undefined && (!Number.isFinite(result.drama3_temperature) || result.drama3_temperature <= 0)) {
    throw new Error("Drama3 temperature は0より大きい数値で指定してください。");
  }
  if (result.drama3_top_k !== undefined && (!Number.isSafeInteger(result.drama3_top_k) || result.drama3_top_k < 1 || result.drama3_top_k > 4097)) {
    throw new Error("Drama3 top_k は1〜4097の整数で指定してください。");
  }
  if (result.drama3_top_p !== undefined && (!Number.isFinite(result.drama3_top_p) || result.drama3_top_p <= 0 || result.drama3_top_p > 1)) {
    throw new Error("Drama3 top_p は0より大きく1以下で指定してください。");
  }
  if (result.drama3_seed !== undefined && (!Number.isSafeInteger(result.drama3_seed) || result.drama3_seed < 0 || result.drama3_seed > 2 ** 53 - 1)) {
    throw new Error("Drama3 seed は0〜2^53-1の整数で指定してください。");
  }
  const assets = result.drama3_reference_assets;
  if (assets !== undefined) {
    if (!Array.isArray(assets) || assets.length > 32) throw new Error("Drama3の参照WAVは最大32件です。");
    for (const [index, asset] of assets.entries()) {
      const transcript = asRecord(asset).transcript;
      if (typeof transcript !== "string" || !transcript.trim()) {
        throw new Error(`参照音声 ${index + 1} には正確な文字起こしが必要です。`);
      }
    }
  }
  return result;
}

function normalizeAsset(value: unknown, index: number): Drama3Asset | null {
  const raw = asRecord(value);
  const id = asNonEmptyString(raw.id) ?? asNonEmptyString(raw.asset_id);
  if (!id) return null;
  const transcript = raw.transcript;
  if (typeof transcript !== "string" || !transcript.trim()) return null;
  return {
    id,
    name: asNonEmptyString(raw.display_name) ?? asNonEmptyString(raw.name) ?? `参照音声 ${index + 1}`,
    transcript,
    durationSeconds: asFiniteNumber(raw.duration_seconds) ?? asFiniteNumber(raw.duration) ?? 0,
    sizeBytes: asFiniteNumber(raw.size_bytes) ?? asFiniteNumber(raw.size) ?? undefined,
    path: isServerAbsolutePath(raw.path) ? raw.path.trim() : undefined,
    relativePath: asNonEmptyString(raw.relative_path) ?? undefined,
    raw,
  };
}

function errorMessage(error: unknown, fallback: string): string {
  if (isApiHttpError(error)) {
    try {
      const body = JSON.parse(error.responseBody) as Record<string, unknown>;
      const detail = body.detail;
      if (typeof detail === "string" && detail.trim()) return detail;
      const nested = asRecord(detail);
      if (typeof nested.message === "string" && nested.message.trim()) return nested.message;
    } catch {
      // Use the stable fallback for non-JSON error bodies.
    }
  }
  return error instanceof Error && error.message.trim() ? error.message : fallback;
}

export const drama3TtsApi = {
  async health(server: string, signal?: AbortSignal): Promise<Record<string, unknown>> {
    try {
      return await fetchApiAtServerFingerprint<Record<string, unknown>>(server, "/api/tts/drama3/health", { signal }, 12_000);
    } catch (error) {
      const wrapped = new Error(errorMessage(error, "Drama3サービスの状態を取得できません。"));
      if (isApiHttpError(error)) (wrapped as Error & { status?: number }).status = error.status;
      throw wrapped;
    }
  },

  async saveCharacterVoice(
    server: string,
    characterId: string,
    parameters: unknown,
    options: { enabled?: boolean; signal?: AbortSignal } = {},
  ): Promise<void> {
    const normalized = validateDrama3VoiceParameters(parameters);
    await fetchApiAtServerFingerprint(
      server,
      `/api/characters/manage/${encodeURIComponent(characterId)}`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          // Existing engines remain untouched unless the caller explicitly
          // enables Drama3.  The server still receives only character fields;
          // no local URI or runtime loopback setting is ever persisted.
          ...(options.enabled === false ? {} : { voice_engine: DRAMA3_TTS_ENGINE }),
          voice_parameters: normalized,
        }),
        signal: options.signal,
      },
      20_000,
    );
  },

  async listAssets(server: string, characterId: string, signal?: AbortSignal): Promise<{ assets: Drama3Asset[]; totalDurationSeconds: number; maxDurationSeconds: number }> {
    try {
      const payload = await fetchApiAtServerFingerprint<Drama3AssetEnvelope>(server, `${VOICE_ASSETS_PATH(characterId)}/drama3`, { signal }, 20_000);
      const assets = (payload.assets ?? []).map(normalizeAsset).filter((asset): asset is Drama3Asset => asset !== null);
      return {
        assets,
        totalDurationSeconds: asFiniteNumber(payload.total_duration_seconds) ?? assets.reduce((sum, asset) => sum + asset.durationSeconds, 0),
        maxDurationSeconds: asFiniteNumber(payload.max_duration_seconds) ?? 120,
      };
    } catch (error) {
      throw new Error(errorMessage(error, "Drama3参照音声の取得に失敗しました。"));
    }
  },

  async uploadReferenceWav(server: string, characterId: string, file: { uri: string; name: string; mimeType?: string | null }, transcript: string, signal?: AbortSignal): Promise<Drama3Asset> {
    if (!transcript.trim()) throw new Error("参照音声には正確な文字起こしを入力してください。");
    if (!isDeviceFileUri(file.uri)) throw new Error("端末から選択した音声ファイルだけをアップロードできます。");
    const form = new FormData();
    form.append("file", { uri: file.uri, name: file.name, type: file.mimeType || "audio/wav" } as unknown as Blob);
    form.append("transcript", transcript);
    form.append("display_name", file.name.replace(/\.wav$/i, ""));
    try {
      const payload = await fetchApiAtServerFingerprint<{ asset?: unknown }>(server, `${VOICE_ASSETS_PATH(characterId)}/drama3`, { method: "POST", body: form, signal }, 125_000);
      const asset = normalizeAsset(payload.asset, 0);
      if (!asset) throw new Error("サーバーから参照音声情報を取得できませんでした。");
      return asset;
    } catch (error) {
      throw new Error(errorMessage(error, "Drama3参照音声のアップロードに失敗しました。"));
    }
  },

  async deleteAsset(server: string, characterId: string, assetId: string, signal?: AbortSignal): Promise<void> {
    await fetchApiAtServerFingerprint(server, `${VOICE_ASSETS_PATH(characterId)}/drama3/${encodeURIComponent(assetId)}`, { method: "DELETE", signal }, 20_000);
  },

  async assetContent(server: string, characterId: string, assetId: string, signal?: AbortSignal): Promise<ArrayBuffer> {
    return fetchApiBytesAtServerFingerprint(
      server,
      `${VOICE_ASSETS_PATH(characterId)}/drama3/${encodeURIComponent(assetId)}/content`,
      { signal },
      30_000,
    );
  },

  async reorderAssets(server: string, characterId: string, assetIds: string[], signal?: AbortSignal): Promise<void> {
    await fetchApiAtServerFingerprint(server, `${VOICE_ASSETS_PATH(characterId)}/drama3/order`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ asset_ids: assetIds }),
      signal,
    }, 20_000);
  },

  async preview(server: string, characterId: string, parameters: unknown, text: string, assetIds?: string[], signal?: AbortSignal): Promise<ArrayBuffer> {
    const normalized = validateDrama3VoiceParameters(parameters);
    if (assetIds !== undefined && assetIds.length > 32) throw new Error("Drama3の参照WAVは最大32件です。");
    if (normalized.drama3_voice !== "none" && assetIds !== undefined && assetIds.length > 0) {
      throw new Error("Drama3ではvoice.ggufと参照WAVを同時に指定できません。");
    }
    const requestId = createApiRequestId("drama3-preview");
    const body: Drama3PreviewRequest = {
      text,
      model: normalized.drama3_model ?? DRAMA3_DEFAULT_MODEL,
      voice: normalized.drama3_voice === "none" ? "none" : requirePath(normalized.drama3_voice, "Drama3 voice"),
      response_format: "wav",
      request_id: requestId,
    };
    if (normalized.drama3_emotion?.trim()) body.emotion = normalized.drama3_emotion.trim();
    // Omitted means "use the character's saved references"; an explicit empty
    // array means "preview without references".  Preserve that distinction.
    if (assetIds !== undefined) body.reference_asset_ids = assetIds;
    if (normalized.drama3_seed !== undefined) body.seed = normalized.drama3_seed;
    if (normalized.drama3_temperature !== undefined) body.temperature = normalized.drama3_temperature;
    if (normalized.drama3_top_k !== undefined) body.top_k = normalized.drama3_top_k;
    if (normalized.drama3_top_p !== undefined) body.top_p = normalized.drama3_top_p;
    try {
      return await fetchApiBytesAtServerFingerprint(server, `${VOICE_ASSETS_PATH(characterId)}/drama3/preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal,
      }, 905_000);
    } catch (error) {
      if (signal?.aborted) {
        await drama3TtsApi.cancelPreview(server, characterId, requestId).catch(() => undefined);
      }
      throw new Error(errorMessage(error, "Drama3試聴の生成に失敗しました。"));
    }
  },

  async cancelPreview(server: string, characterId: string, requestId: string, signal?: AbortSignal): Promise<void> {
    await fetchApiAtServerFingerprint(server, `${VOICE_ASSETS_PATH(characterId)}/drama3/cancel/${encodeURIComponent(requestId)}`, { method: "POST", signal }, 20_000);
  },
};

/** Small byte encoder kept local so preview playback does not require Buffer. */
export function arrayBufferToBase64(value: ArrayBuffer): string {
  const bytes = new Uint8Array(value);
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  let output = "";
  for (let index = 0; index < bytes.length; index += 3) {
    const first = bytes[index];
    const second = bytes[index + 1];
    const third = bytes[index + 2];
    output += alphabet[first >> 2];
    output += alphabet[((first & 3) << 4) | ((second ?? 0) >> 4)];
    output += second === undefined ? "=" : alphabet[((second & 15) << 2) | ((third ?? 0) >> 6)];
    output += third === undefined ? "=" : alphabet[third & 63];
  }
  return output;
}

export { errorMessage as drama3ErrorMessage };
