import type { components } from '../characters/api-types.gen';
import { api, ApiError, request } from '../../platform';
import { manage, part, type Character } from '../characters/api';

export const engine = 'drama3_tts';
export const v2Model = 'drama3-v2-q4_k';
export const models = [
  ['drama3-small', 'Small'], ['drama3-q4_k', 'Q4_K'], ['drama3-q5_k', 'Q5_K'], ['drama3-v2-q4_k', 'v2'],
] as const;
export const irodoriModels = [
  ['v5-small', 'v5 Small'],
  ['v5-small-mf', 'v5 Small MF（高速）'],
  ['v4.1-small', 'v4.1 Small'],
  ['v4-large', 'v4 Large'],
  ['v4.1-anime', 'v4.1 Anime'],
  ['v3-voice-design', 'v3 VoiceDesign'],
] as const;
export const geminiTtsModels = [
  ['gemini-3.8-flash-lite-tts', 'Gemini 3.8 Flash-Lite TTS'],
  ['gemini-3.8-flash-tts', 'Gemini 3.8 Flash TTS'],
] as const;
export const voiceEngines = [
  ['drama3_tts', 'Drama3'],
  ['irodori_tts', '声デザイン（Irodori）'],
  ['voicevox', 'VOICEVOX'],
  ['aivisspeech', 'AivisSpeech'],
  ['gemini_tts', 'Gemini TTS'],
  ['miotts', 'MioTTS'],
  ['voiceroid', 'VOICEROID'],
  ['aivoice', 'A.I.VOICE'],
  ['cevio', 'CeVIO'],
  ['nijivoice', 'にじボイス'],
  ['', '未設定'],
] as const;
export const numeric = [
  ['seed', 'シード', '0～9,007,199,254,740,991'],
  ['temperature', 'Temperature', '0 より大きい数値'],
  ['top_k', 'Top K', '1～4,097 の整数'],
  ['top_p', 'Top P', '0 より大きく 1 以下'],
] as const;
type Preview = components['schemas']['Drama3PreviewRequest'];
type VoiceNumber = typeof numeric[number][0];
export type Draft = Record<VoiceNumber, string> & {model:string; fixed:boolean; file:string; emotion:string};
export type VoiceCharacter = Character & {
  voice_parameters?: Record<string, unknown> | null;
  shared_profile_snapshot?: {owner_user_id?:string} | null;
};
export type VoiceView = {
  character: VoiceCharacter;
  editable: boolean;
  readonlyReason: string;
};
export interface Reference { id:string; display_name?:string; transcript:string; duration_seconds:number }
export type References = { assets:Reference[]; total_duration_seconds:number; max_duration_seconds:number };
export const unavailable = () => new ApiError(502, '音声設定の応答を確認できません。再取得してください。');
const record = (value: unknown) => !!value && typeof value === 'object' && !Array.isArray(value);
const text = (value: unknown): value is string => typeof value === 'string' && !!value.trim();

export function normalizeVoiceEngine(raw?: string | null): string {
  const value = (raw ?? '').trim();
  if (!value || value === 'none') return '';
  if (value === 'aivis_speech') return 'aivisspeech';
  return value;
}

export function voiceEngineLabel(raw?: string | null): string {
  const normalized = normalizeVoiceEngine(raw);
  if (!normalized) return '未設定';
  if (normalized === 'local_tts') return 'この端末での読み上げ';
  return voiceEngines.find(([id]) => id === normalized)?.[1] ?? normalized;
}

export function modelOptionsForEngine(raw?: string | null): readonly (readonly [string, string])[] {
  const normalized = normalizeVoiceEngine(raw);
  if (normalized === 'drama3_tts') return models;
  if (normalized === 'irodori_tts') return irodoriModels;
  if (normalized === 'gemini_tts') return geminiTtsModels;
  return [];
}

export function currentModelForCharacter(row: VoiceCharacter, engineOverride?: string): string {
  const normalized = normalizeVoiceEngine(engineOverride ?? row.voice_engine);
  const params = row.voice_parameters ?? {};
  if (normalized === 'drama3_tts') {
    const val = typeof params.drama3_model === 'string' ? params.drama3_model.trim() : '';
    return val || models[0][0];
  }
  if (normalized === 'irodori_tts') {
    const val = typeof params.irodori_model === 'string' ? params.irodori_model.trim() : '';
    return val || irodoriModels[0][0];
  }
  if (normalized === 'gemini_tts') {
    const val = typeof params.gemini_model === 'string'
      ? params.gemini_model.trim()
      : typeof params.model === 'string'
        ? params.model.trim()
        : '';
    return val || geminiTtsModels[0][0];
  }
  return '';
}

export function modelLabelForEngine(rawEngine?: string | null, modelId?: string | null): string {
  const options = modelOptionsForEngine(rawEngine);
  if (!options.length) return '';
  const id = (modelId ?? '').trim();
  if (!id) return options[0]?.[1] ?? '';
  return options.find(([key]) => key === id)?.[1] ?? id;
}

export function isAbortError(reason: unknown): boolean {
  return Boolean(reason && typeof reason === 'object' && 'name' in reason && (reason as { name?: unknown }).name === 'AbortError');
}

export function isServerUnreachable(reason: unknown): boolean {
  if (isAbortError(reason)) return false;
  return reason instanceof ApiError && (reason.status === 0 || reason.code === 'connection_error');
}

export function sharedReadonlyReason(row: VoiceCharacter, user: string): string {
  const owner = row.shared_profile_snapshot?.owner_user_id;
  if ((owner && owner !== user) || row.shared_link?.managed_by_other_user === true ||
      (row.shared_character_id && !owner && row.shared_link?.managed_by_other_user !== false)) {
    return '共有プロフィールの所有者を確認できないため、音声設定は変更できません。';
  }
  return '';
}

export async function verifyPersonal(user:string, signal:AbortSignal) {
  const data = await api<{profile:string; user?:{id:string}; features?:{tts_output?:boolean}}>(
    '/api/capabilities', { signal },
  );
  if (!user || data?.user?.id !== user || data?.profile !== 'personal' || data.features?.tts_output !== true)
    throw new ApiError(403, '音声設定を開けません。ログイン中のアカウントを確認してください。');
}

export function verifyCharacterReadable(
  data: { success:boolean; character:VoiceCharacter }, id:string, user:string,
): VoiceView {
  const row = data?.character;
  if (data?.success !== true || !user || !id || row?.id !== id || !text(row.name) ||
      (row.voice_parameters != null && !record(row.voice_parameters))) throw unavailable();
  const readonlyReason = sharedReadonlyReason(row, user);
  return { character: row, editable: !readonlyReason, readonlyReason };
}

export function verifyCharacter(
  data: { success:boolean; character:VoiceCharacter }, id:string, user:string,
): VoiceCharacter {
  const view = verifyCharacterReadable(data, id, user);
  if (!view.editable) throw new ApiError(403, view.readonlyReason);
  return view.character;
}

export const voicePath = (id:string) => manage + '/' + part(id);
export const assetPath = (id:string) => voicePath(id) + '/voice-assets/drama3';
export async function readVoice(id:string, user:string, signal:AbortSignal) {
  await verifyPersonal(user, signal);
  return verifyCharacter(await api(voicePath(id), {signal}), id, user);
}

export async function readVoiceView(id:string, user:string, signal:AbortSignal): Promise<VoiceView> {
  await verifyPersonal(user, signal);
  return verifyCharacterReadable(await api(voicePath(id), {signal}), id, user);
}

/** Switch only voice_engine so all saved parameters for other engines stay intact. */
export function engineSwitchBody(nextEngine: string) {
  return { voice_engine: normalizeVoiceEngine(nextEngine) };
}

/** Update the model for the active engine while preserving all other engines' saved parameters. */
export function modelUpdateBody(latest: VoiceCharacter, targetEngine: string, modelId: string) {
  const normalized = normalizeVoiceEngine(targetEngine);
  const parameters: Record<string, unknown> = { ...latest.voice_parameters };
  // Never echo server-owned reference asset metadata on a generic character PUT.
  delete parameters.drama3_reference_assets;
  if (normalized === 'drama3_tts') {
    parameters.drama3_model = modelId;
  } else if (normalized === 'irodori_tts') {
    parameters.irodori_model = modelId;
  } else if (normalized === 'gemini_tts') {
    parameters.gemini_model = modelId;
  }
  return { voice_engine: normalized, voice_parameters: parameters };
}

export function readDraft(row: VoiceCharacter): Draft {
  const parameters = row.voice_parameters ?? {};
  const value = (key:string) => String(parameters['drama3_' + key] ?? '');
  const voice = value('voice').trim();
  const fixed = !!voice && voice.toLowerCase() !== 'none';
  return {model:value('model') || models[0][0], fixed, file:fixed ? voice : '', emotion:value('emotion'),
    seed:value('seed'), temperature:value('temperature'), top_k:value('top_k'), top_p:value('top_p')};
}

export function errorFor(entry:Draft): string {
  if (!models.some(([id]) => id === entry.model)) return '使用するモデルを選択してください。';
  const path = entry.file.trim();
  if (entry.fixed && (!/^(?:\/(?!\/)|[a-z]:[\\/]|\\\\[^\\/]+\\[^\\/]+\\)/iu.test(path) ||
      !path.toLowerCase().endsWith('.voice.gguf') || path.length > 1000 ||
      path.split(/[\\/]/u).includes('..') || /\p{Cc}/u.test(path)))
    return 'サーバーにある .voice.gguf ファイルの絶対パスを入力してください。';
  if (entry.emotion.length > 1000) return '感情タグは 1,000 文字以内で入力してください。';
  for (const [key, label, range] of numeric) {
    const raw = entry[key].trim();
    if (!raw) continue;
    const n = Number(raw);
    const valid = key === 'seed' || key === 'top_k'
      ? /^\d+$/u.test(raw) && Number.isSafeInteger(n) && (key === 'seed' ? n >= 0 : n >= 1 && n <= 4097)
      : /^(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/iu.test(raw) && Number.isFinite(n) && n > 0 && (key !== 'top_p' || n <= 1);
    if (!valid) return label + ' は ' + range + 'で指定してください。';
  }
  return '';
}

function values(entry:Draft) {
  const invalid = errorFor(entry);
  if (invalid) throw new ApiError(422, invalid);
  const generated: Partial<Record<VoiceNumber, number>> = {};
  for (const [key] of numeric) if (entry[key].trim()) generated[key] = Number(entry[key]);
  return {
    model:entry.model, voice:entry.fixed ? entry.file.trim() : 'none',
    ...(entry.emotion.trim() && { emotion:entry.emotion }), ...generated,
  };
}

export function voiceBody(latest: VoiceCharacter, entry:Draft) {
  const parameters = {...latest.voice_parameters};
  // The server reprojects its own asset list from the locked row. Do not
  // echo transcripts, paths or IDs in a generic character update.
  for (const key of ['model','voice','emotion','reference_assets', ...numeric.map(([key]) => key)])
    delete parameters['drama3_' + key];
  for (const [key,value] of Object.entries(values(entry))) parameters['drama3_' + key] = value;
  return {voice_engine:engine, voice_parameters:parameters};
}

export function previewBody(entry:Draft, prompt:string, requestId:string, list:Reference[]): Preview {
  const ids = entry.fixed ? [] : list.map(item => item.id);
  if (!text(prompt) || prompt.length > 20000 || !text(requestId) || requestId.length > 128 ||
      ids.length > 32 || new Set(ids).size !== ids.length || !ids.every(text)) throw unavailable();
  return { ...values(entry), text:prompt, request_id:requestId, response_format:'wav', reference_asset_ids:ids };
}

export function validateList(data:References & {success:boolean}): References {
  if (data?.success !== true || !Array.isArray(data.assets) || data.assets.length > 32 ||
      !Number.isFinite(data.total_duration_seconds) || data.total_duration_seconds < 0 ||
      !Number.isFinite(data.max_duration_seconds) || data.max_duration_seconds <= 0) throw unavailable();
  const assets = data.assets.map((item, i) => {
    if (!text(item?.id) || !text(item.transcript) || !Number.isFinite(item.duration_seconds) ||
        item.duration_seconds < 0) throw unavailable();
    part(item.id);
    return {id:item.id, display_name:text(item.display_name) ? item.display_name : '参照音声 ' + (i + 1),
      transcript:item.transcript, duration_seconds:item.duration_seconds};
  });
  if (new Set(assets.map(asset => asset.id)).size !== assets.length) throw unavailable();
  return {assets, total_duration_seconds:data.total_duration_seconds, max_duration_seconds:data.max_duration_seconds};
}

export async function referenceForm(file:File, transcript:string, consent:boolean) {
  if (!consent || !text(transcript)) throw new ApiError(422, '録音の利用権限と文字起こしを確認してください。');
  if (!/\.wav$/iu.test(file.name) || file.size < 12 || file.size > 100 * 1024 * 1024)
    throw new ApiError(422, '100 MB 以内の WAV ファイルを選択してください。');
  const bytes = new Uint8Array(await file.slice(0, 12).arrayBuffer());
  if (String.fromCharCode(...bytes.slice(0, 4)) !== 'RIFF' || String.fromCharCode(...bytes.slice(8)) !== 'WAVE')
    throw new ApiError(422, 'WAV ファイルの形式を確認してください。');
  const form = new FormData();
  const name = file.name.split(/[\\/]/u).at(-1)?.slice(0,-4).trim().slice(0,200) || '参照音声';
  form.set('file', file, name + '.wav');
  form.set('display_name', name);
  form.set('transcript', transcript);
  return form;
}

/** Never persist the sample in the browser cache or use a runtime address directly. */
export async function sample(path:string, init:RequestInit, signal:AbortSignal) {
  const response = await request(path, { ...init, signal, timeoutMs: init.method === 'POST' ? 905000 : 30000 });
  const maximum = 64 * 1024 * 1024;
  if (!response.body || Number(response.headers.get('content-length')) > maximum)
    throw new ApiError(413, '音声のサイズを確認してください。');
  const data = response.body.getReader();
  const chunks: ArrayBuffer[] = [];
  let size = 0;
  try {
    while (true) {
      signal.throwIfAborted();
      const next = await data.read();
      if (next.done) break;
      size += next.value.length;
      if (size > maximum) throw new ApiError(413, '試聴する文章を短くしてください。');
      chunks.push(next.value.slice().buffer);
    }
  } finally { await data.cancel().catch(() => undefined); }
  const wav = new Blob(chunks, { type:'audio/wav' });
  const header = new Uint8Array(await wav.slice(0,12).arrayBuffer());
  if (String.fromCharCode(...header.slice(0,4)) !== 'RIFF' || String.fromCharCode(...header.slice(8,12)) !== 'WAVE')
    throw unavailable();
  return wav;
}
