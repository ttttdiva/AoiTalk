"use client";

import {
  ArrowDown,
  ArrowUp,
  AudioLines,
  CircleAlert,
  FileAudio,
  Loader2,
  Play,
  Square,
  Trash2,
  UploadCloud,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
} from "react";
import { AppSelect } from "@/components/ui/app-select";
import { Button } from "@/components/ui/button";
import { HelpPopover } from "@/components/ui/help-popover";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { describeSettingsSaveError } from "@/components/settings/settings-connection";

const API_PREFIX = "/api/python-proxy";
const MAX_REFERENCE_SECONDS = 120;
const MAX_REFERENCE_CLIPS = 32;
const ALLOWED_AUDIO_MIME_TYPES = new Set([
  "audio/wav",
  "audio/wave",
  "audio/x-wav",
  "audio/vnd.wave",
]);

export const DRAMA3_TTS_ENGINE = "drama3_tts" as const;
export const DRAMA3_DEFAULT_MODEL = "drama3-small" as const;
export const DRAMA3_MODEL_OPTIONS = [
  { value: "drama3-small", label: "Drama3 Small（IQ3 XXS）" },
  { value: "drama3-q4_k", label: "Drama3 Q4_K" },
  { value: "drama3-q5_k", label: "Drama3 Q5_K" },
] as const;
export type Drama3Model = (typeof DRAMA3_MODEL_OPTIONS)[number]["value"];
export type Drama3VoiceParameters = Record<string, unknown>;

interface Drama3ReferenceAsset {
  id: string;
  name: string;
  durationSeconds: number;
  sizeBytes?: number;
  transcript: string;
  metadata: Record<string, unknown>;
}

interface PendingReferenceFile {
  id: string;
  file: File;
  transcript: string;
}

interface ApiError extends Error {
  status?: number;
}

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value : undefined;
}

function asNumber(value: unknown): number | undefined {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim()) {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return undefined;
}

function messageFromErrorBody(body: string): string {
  try {
    const parsed = asRecord(JSON.parse(body));
    const detail = parsed.detail;
    return (
      asString(detail) ||
      asString(asRecord(detail).message) ||
      asString(parsed.message) ||
      body
    );
  } catch {
    return body;
  }
}

async function requestJson<T = unknown>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const headers = new Headers(init?.headers);
  if (
    init?.body !== undefined &&
    !(init.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${API_PREFIX}${path}`, {
    ...init,
    credentials: "include",
    headers,
  });
  if (!response.ok) {
    const error: ApiError = new Error(`API Error: ${response.status}`);
    error.status = response.status;
    try {
      const detail = (await response.text()).trim();
      if (detail) error.message = messageFromErrorBody(detail);
    } catch {
      // Keep the status-based message when the body is not readable.
    }
    throw error;
  }
  if (response.status === 204) return undefined as T;
  const text = await response.text();
  return text ? (JSON.parse(text) as T) : (undefined as T);
}

async function requestBlob(path: string, init?: RequestInit): Promise<Blob> {
  const headers = new Headers(init?.headers);
  if (
    init?.body !== undefined &&
    !(init.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${API_PREFIX}${path}`, {
    ...init,
    credentials: "include",
    headers,
  });
  if (!response.ok) {
    const error: ApiError = new Error(`API Error: ${response.status}`);
    error.status = response.status;
    try {
      const detail = (await response.text()).trim();
      if (detail) error.message = messageFromErrorBody(detail);
    } catch {
      // Keep the status-based message when the body is not readable.
    }
    throw error;
  }
  return response.blob();
}

function assetPath(characterId: string, suffix = ""): string {
  const base = `/characters/manage/${encodeURIComponent(characterId)}/voice-assets/drama3`;
  return suffix ? `${base}/${suffix}` : base;
}

function normalizeModel(value: unknown): Drama3Model {
  return DRAMA3_MODEL_OPTIONS.some((option) => option.value === value)
    ? (value as Drama3Model)
    : DRAMA3_DEFAULT_MODEL;
}

function parameterValue(parameters: Drama3VoiceParameters, key: string): unknown {
  return parameters[key];
}

function parameterString(parameters: Drama3VoiceParameters, key: string): string {
  const value = parameterValue(parameters, key);
  return typeof value === "string" ? value : value == null ? "" : String(value);
}

function parameterNumber(parameters: Drama3VoiceParameters, key: string): number | undefined {
  return asNumber(parameterValue(parameters, key));
}

function normalizeAsset(value: unknown, index: number): Drama3ReferenceAsset | null {
  const raw = asRecord(value);
  const id = asString(raw.id) || asString(raw.asset_id) || asString(raw.voice_asset_id);
  const transcript = typeof raw.transcript === "string" ? raw.transcript : "";
  if (!id || !transcript.trim()) return null;
  return {
    id,
    name:
      asString(raw.display_name) ||
      asString(raw.filename) ||
      asString(raw.name) ||
      `参照音声 ${index + 1}`,
    durationSeconds:
      asNumber(raw.duration_seconds) || asNumber(raw.duration) || asNumber(raw.length_seconds) || 0,
    sizeBytes: asNumber(raw.size_bytes) || asNumber(raw.file_size) || asNumber(raw.size),
    transcript,
    metadata: raw,
  };
}

function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return "0:00";
  const wholeSeconds = Math.max(0, Math.round(seconds));
  return `${Math.floor(wholeSeconds / 60)}:${String(wholeSeconds % 60).padStart(2, "0")}`;
}

function formatBytes(bytes?: number): string {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function newRequestId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `drama3-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function isDrama3VoicePath(value: string): boolean {
  const path = value.trim();
  return /^(?:[A-Za-z]:[\\/]|\\\\|\/)/.test(path) && path.toLowerCase().endsWith(".voice.gguf");
}

export interface Drama3VoiceSettingsProps {
  /** The persisted character id. Empty means this is a new, unsaved character. */
  characterId: string;
  voiceParameters: Drama3VoiceParameters;
  onChange: (value: Drama3VoiceParameters) => void;
}

export function Drama3VoiceSettings({
  characterId,
  voiceParameters,
  onChange,
}: Drama3VoiceSettingsProps) {
  const initialVoice = parameterString(voiceParameters, "drama3_voice");
  const [assets, setAssets] = useState<Drama3ReferenceAsset[]>([]);
  const [totalDuration, setTotalDuration] = useState(0);
  const [maxDuration, setMaxDuration] = useState(MAX_REFERENCE_SECONDS);
  const [assetsLoading, setAssetsLoading] = useState(false);
  const [pendingFiles, setPendingFiles] = useState<PendingReferenceFile[]>([]);
  const [uploading, setUploading] = useState(false);
  const [ordering, setOrdering] = useState(false);
  const [deletingAssetId, setDeletingAssetId] = useState<string | null>(null);
  const [playbackAssetId, setPlaybackAssetId] = useState<string | null>(null);
  const [playbackLoadingId, setPlaybackLoadingId] = useState<string | null>(null);
  const [previewText, setPreviewText] = useState("こんにちは、これはDrama3-Japaneseの試聴です。");
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [voiceMode, setVoiceMode] = useState<"none" | "custom">(
    initialVoice.trim() && initialVoice.trim().toLowerCase() !== "none" ? "custom" : "none",
  );
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const playbackAudioRef = useRef<HTMLAudioElement | null>(null);
  const playbackUrlRef = useRef<string | null>(null);
  const previewUrlRef = useRef<string | null>(null);
  const previewRequestRef = useRef<{
    controller: AbortController;
    requestId: string;
  } | null>(null);

  const hasCharacter = Boolean(characterId.trim());
  const model = normalizeModel(parameterValue(voiceParameters, "drama3_model"));
  const voice = parameterString(voiceParameters, "drama3_voice");
  const emotion = parameterString(voiceParameters, "drama3_emotion");
  const seed = parameterNumber(voiceParameters, "drama3_seed");
  const temperature = parameterNumber(voiceParameters, "drama3_temperature");
  const topK = parameterNumber(voiceParameters, "drama3_top_k");
  const topP = parameterNumber(voiceParameters, "drama3_top_p");
  const referenceAssetRecords = useMemo(
    () =>
      Array.isArray(voiceParameters.drama3_reference_assets)
        ? voiceParameters.drama3_reference_assets
        : [],
    [voiceParameters.drama3_reference_assets],
  );
  const referenceAssetIds = useMemo(
    () =>
      referenceAssetRecords
        .map((record) => {
          if (typeof record === "string") return record;
          return asString(asRecord(record).id) || asString(asRecord(record).asset_id);
        })
        .filter((id): id is string => Boolean(id)),
    [referenceAssetRecords],
  );

  const setVoiceParameter = useCallback(
    (key: string, value: unknown) => {
      const next = { ...voiceParameters };
      if (value === undefined || (value === "" && key !== "drama3_voice")) delete next[key];
      else next[key] = value;
      onChange(next);
    },
    [onChange, voiceParameters],
  );

  const setNumericParameter = useCallback(
    (
      key: string,
      raw: string,
      options: { integer?: boolean; min?: number; max?: number; label: string },
    ) => {
      if (raw === "") {
        setVoiceParameter(key, undefined);
        setError(null);
        return;
      }
      const value = Number(raw);
      const valid =
        Number.isFinite(value) &&
        (!options.integer || Number.isSafeInteger(value)) &&
        (options.min === undefined || value >= options.min) &&
        (options.max === undefined || value <= options.max);
      if (!valid) {
        const range = [options.min, options.max].filter((item) => item !== undefined);
        setError(
          range.length === 2
            ? `${options.label}は${range[0]}〜${range[1]}の範囲で指定してください`
            : `${options.label}の値が不正です`,
        );
        return;
      }
      setError(null);
      setVoiceParameter(key, value);
    },
    [setVoiceParameter],
  );

  const loadAssets = useCallback(async () => {
    if (!hasCharacter) return;
    setAssetsLoading(true);
    try {
      const payload = await requestJson<{
        assets?: unknown[];
        total_duration_seconds?: unknown;
        max_duration_seconds?: unknown;
      }>(assetPath(characterId));
      const normalized = (payload.assets || [])
        .map((asset, index) => normalizeAsset(asset, index))
        .filter((asset): asset is Drama3ReferenceAsset => asset !== null);
      setAssets(normalized);
      setTotalDuration(
        asNumber(payload.total_duration_seconds) ??
          normalized.reduce((sum, asset) => sum + asset.durationSeconds, 0),
      );
      setMaxDuration(Math.max(1, asNumber(payload.max_duration_seconds) || MAX_REFERENCE_SECONDS));
      setError(null);
    } catch (loadError) {
      setError(describeSettingsSaveError(loadError, "Drama3参照音声の取得に失敗しました"));
    } finally {
      setAssetsLoading(false);
    }
  }, [
    characterId,
    hasCharacter,
    setAssets,
    setAssetsLoading,
    setError,
    setMaxDuration,
    setTotalDuration,
  ]);

  // Loading is an external request whose completion updates local state.
  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    if (hasCharacter) void loadAssets();
  }, [characterId, hasCharacter, loadAssets]);
  /* eslint-enable react-hooks/set-state-in-effect */

  useEffect(() => {
    if (!hasCharacter) return;
    const ids = assets.map((asset) => asset.id);
    const recordsAreMetadata = referenceAssetRecords.every(
      (record) => typeof record === "object" && record !== null,
    );
    if (
      ids.length !== referenceAssetIds.length ||
      ids.some((id, index) => id !== referenceAssetIds[index]) ||
      !recordsAreMetadata
    ) {
      const metadata = assets.map((asset) => ({ ...asset.metadata, id: asset.id, transcript: asset.transcript }));
      const preserveIds =
        referenceAssetRecords.length > 0 &&
        referenceAssetRecords.every((record) => typeof record === "string");
      onChange({
        ...voiceParameters,
        drama3_reference_assets: preserveIds ? ids : metadata,
      });
    }
  }, [assets, hasCharacter, onChange, referenceAssetIds, referenceAssetRecords, voiceParameters]);

  const stopPlayback = useCallback(() => {
    const audio = playbackAudioRef.current;
    if (audio) {
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
    }
    if (playbackUrlRef.current) {
      URL.revokeObjectURL(playbackUrlRef.current);
      playbackUrlRef.current = null;
    }
    setPlaybackAssetId(null);
    setPlaybackLoadingId(null);
  }, [setPlaybackAssetId, setPlaybackLoadingId]);

  useEffect(() => {
    const playbackAudio = playbackAudioRef.current;
    return () => {
      previewRequestRef.current?.controller.abort();
      if (playbackUrlRef.current) URL.revokeObjectURL(playbackUrlRef.current);
      if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current);
      playbackAudio?.pause();
    };
  }, []);

  const handleAssetPlayback = useCallback(
    async (asset: Drama3ReferenceAsset) => {
      if (!hasCharacter) return;
      if (playbackAssetId === asset.id) {
        stopPlayback();
        return;
      }
      stopPlayback();
      setPlaybackLoadingId(asset.id);
      try {
        const blob = await requestBlob(
          assetPath(characterId, `${encodeURIComponent(asset.id)}/content`),
        );
        const url = URL.createObjectURL(blob);
        playbackUrlRef.current = url;
        const audio = playbackAudioRef.current;
        if (!audio) {
          stopPlayback();
          return;
        }
        audio.src = url;
        audio.onended = stopPlayback;
        audio.onerror = stopPlayback;
        await audio.play();
        setPlaybackAssetId(asset.id);
      } catch (playbackError) {
        setError(describeSettingsSaveError(playbackError, "参照音声を再生できませんでした"));
      } finally {
        setPlaybackLoadingId(null);
      }
    },
    [
      characterId,
      hasCharacter,
      playbackAssetId,
      setError,
      setPlaybackAssetId,
      setPlaybackLoadingId,
      stopPlayback,
    ],
  );

  const addFiles = useCallback((files: File[]) => {
    const audioFiles = files.filter((file) => {
      const extensionAllowed = /\.wav$/i.test(file.name);
      return extensionAllowed || ALLOWED_AUDIO_MIME_TYPES.has(file.type.toLowerCase());
    });
    if (audioFiles.length === 0) {
      setError("Drama3の参照音声はWAVファイルを選択してください");
      return;
    }
    if (assets.length + pendingFiles.length + audioFiles.length > MAX_REFERENCE_CLIPS) {
      setError(`Drama3の参照音声は${MAX_REFERENCE_CLIPS}本以内にしてください`);
      return;
    }
    setError(null);
    setNotice(null);
    setPendingFiles((current) => [
      ...current,
      ...audioFiles.map((file) => ({ id: newRequestId(), file, transcript: "" })),
    ]);
  }, [assets.length, pendingFiles.length, setError, setNotice, setPendingFiles]);

  const handleFileInput = useCallback(
    (event: ChangeEvent<HTMLInputElement>) => {
      const files = Array.from(event.target.files || []);
      event.target.value = "";
      if (files.length) addFiles(files);
    },
    [addFiles],
  );

  const uploadFiles = useCallback(async () => {
    if (!hasCharacter) {
      setNotice("参照音声を登録するには、先にキャラクターを保存してください。");
      return;
    }
    if (pendingFiles.some((item) => !item.transcript.trim())) {
      setError("すべての参照音声に正確な文字起こしを入力してください");
      return;
    }
    if (!pendingFiles.length) return;
    setUploading(true);
    setError(null);
    setNotice(null);
    let uploadedCount = 0;
    const failures: string[] = [];
    for (const pending of pendingFiles) {
      try {
        const formData = new FormData();
        formData.append("file", pending.file);
        // Keep intentional punctuation/spacing byte-for-byte. trim() is only
        // used above to reject an empty transcript.
        formData.append("transcript", pending.transcript);
        formData.append("display_name", pending.file.name.replace(/\.wav$/i, ""));
        await requestJson(assetPath(characterId), { method: "POST", body: formData });
        uploadedCount += 1;
      } catch (uploadError) {
        failures.push(
          `${pending.file.name}: ${describeSettingsSaveError(uploadError, "追加できませんでした")}`,
        );
      }
    }
    setPendingFiles([]);
    try {
      await loadAssets();
      if (failures.length === 0) setNotice(`${uploadedCount}件の参照音声を追加しました`);
      else if (uploadedCount > 0) {
        setNotice(`${uploadedCount}件の参照音声を追加しました。`);
        setError(failures.join("\n"));
      } else setError(failures.join("\n"));
    } finally {
      setUploading(false);
    }
  }, [characterId, hasCharacter, loadAssets, pendingFiles]);

  const deleteAsset = useCallback(
    async (asset: Drama3ReferenceAsset) => {
      if (!hasCharacter || !window.confirm(`参照音声「${asset.name}」を削除しますか？`)) return;
      setDeletingAssetId(asset.id);
      try {
        await requestJson(assetPath(characterId, encodeURIComponent(asset.id)), { method: "DELETE" });
        await loadAssets();
      } catch (deleteError) {
        setError(describeSettingsSaveError(deleteError, "参照音声の削除に失敗しました"));
      } finally {
        setDeletingAssetId(null);
      }
    },
    [characterId, hasCharacter, loadAssets, setDeletingAssetId, setError],
  );

  const moveAsset = useCallback(
    async (index: number, offset: number) => {
      const targetIndex = index + offset;
      if (!hasCharacter || targetIndex < 0 || targetIndex >= assets.length || ordering) return;
      const reordered = [...assets];
      const [moved] = reordered.splice(index, 1);
      reordered.splice(targetIndex, 0, moved);
      setAssets(reordered);
      setOrdering(true);
      try {
        await requestJson(assetPath(characterId, "order"), {
          method: "PATCH",
          body: JSON.stringify({ asset_ids: reordered.map((asset) => asset.id) }),
        });
      } catch (orderError) {
        setError(describeSettingsSaveError(orderError, "参照音声の順序変更に失敗しました"));
        await loadAssets();
      } finally {
        setOrdering(false);
      }
    },
    [assets, characterId, hasCharacter, loadAssets, ordering, setAssets, setError, setOrdering],
  );

  const cancelPreview = useCallback(() => {
    const pending = previewRequestRef.current;
    if (!pending) return;
    pending.controller.abort();
    void requestJson(
      assetPath(characterId, `cancel/${encodeURIComponent(pending.requestId)}`),
      { method: "POST" },
    ).catch(() => undefined);
    previewRequestRef.current = null;
    setPreviewLoading(false);
    setNotice("Drama3試聴の生成を中止しました");
  }, [characterId, setNotice, setPreviewLoading]);

  const generatePreview = useCallback(async () => {
    if (!hasCharacter) {
      setNotice("試聴するには、先にキャラクターを保存してください。");
      return;
    }
    const text = previewText.trim();
    if (!text) {
      setError("試聴テキストを入力してください");
      return;
    }
    const requestId = newRequestId();
    const controller = new AbortController();
    const customVoice = voice.trim() && voice.trim().toLowerCase() !== "none";
    if (customVoice && !isDrama3VoicePath(voice)) {
      setError("Drama専用*.voice.gguf（サーバー絶対パス）を指定してください");
      return;
    }
    previewRequestRef.current = { controller, requestId };
    setPreviewLoading(true);
    setError(null);
    setNotice(null);
    const previewBody: Record<string, unknown> = {
      text,
      model,
      voice: voice.trim() || "none",
      // Drama3 rejects mixing a server voice cache with reference WAVs. Keep
      // the saved metadata intact, but deliberately select only one source.
      reference_asset_ids: customVoice ? [] : assets.map((asset) => asset.id),
      response_format: "wav",
      request_id: requestId,
    };
    if (emotion.trim()) previewBody.emotion = emotion;
    if (seed !== undefined) previewBody.seed = seed;
    if (temperature !== undefined) previewBody.temperature = temperature;
    if (topK !== undefined) previewBody.top_k = topK;
    if (topP !== undefined) previewBody.top_p = topP;
    try {
      const blob = await requestBlob(assetPath(characterId, "preview"), {
        method: "POST",
        body: JSON.stringify(previewBody),
        signal: controller.signal,
      });
      if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current);
      const url = URL.createObjectURL(blob);
      previewUrlRef.current = url;
      setPreviewUrl(url);
    } catch (previewError) {
      if ((previewError as DOMException)?.name !== "AbortError") {
        setError(describeSettingsSaveError(previewError, "Drama3試聴の生成に失敗しました"));
      }
    } finally {
      if (previewRequestRef.current?.requestId === requestId) previewRequestRef.current = null;
      setPreviewLoading(false);
    }
  }, [
    assets,
    characterId,
    emotion,
    hasCharacter,
    model,
    previewText,
    seed,
    setError,
    setNotice,
    setPreviewLoading,
    setPreviewUrl,
    temperature,
    topK,
    topP,
    voice,
  ]);

  const remainingSeconds = Math.max(0, maxDuration - totalDuration);
  const progressPercent = Math.min(100, (totalDuration / maxDuration) * 100);

  return (
    <div className="space-y-3 rounded-md border border-primary/20 bg-primary/5 p-3">
      <div className="flex items-start gap-2">
        <AudioLines className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
        <div>
          <p className="inline-flex items-center gap-1 text-xs font-medium">
            Drama3-Japanese 設定
            <HelpPopover label="Drama3-Japanese設定">
              層化 imatrix GGUFを使う日本語音声です。ブラウザから外部サービスへ直接接続せず、AoiTalk API経由で生成します。
            </HelpPopover>
          </p>
          <p className="text-[10px] text-muted-foreground">44.1 kHz / mono / PCM WAV</p>
        </div>
      </div>

      {!hasCharacter && (
        <div className="flex items-start gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 p-2 text-[11px] text-amber-700 dark:text-amber-300">
          <CircleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
          <span>参照音声の追加・試聴は、キャラクターを一度保存してから利用できます。</span>
        </div>
      )}

      <div className="space-y-2 rounded-md border bg-background/50 p-2.5">
        <div className="space-y-1">
          <div className="inline-flex items-center gap-1">
            <Label htmlFor="drama3-model" className="text-xs">Drama3モデル</Label>
            <HelpPopover label="Drama3モデル">キャラクターごとに使用するGGUFモデルを選択します。モデル本体は共有Drama3サービスが管理します。</HelpPopover>
          </div>
          <AppSelect
            id="drama3-model"
            aria-label="Drama3モデル"
            value={model}
            onChange={(event) => setVoiceParameter("drama3_model", event.target.value)}
            className="h-8 text-xs"
          >
            {DRAMA3_MODEL_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </AppSelect>
        </div>

        <div className="space-y-1">
          <div className="inline-flex items-center gap-1">
            <Label htmlFor="drama3-voice" className="text-xs">Drama専用*.voice.gguf（サーバー絶対パス）</Label>
            <HelpPopover label="Drama専用voice.gguf">noneまたは、共有Drama3サービスが管理するDrama専用*.voice.ggufのサーバー絶対パスを指定します。端末のローカルパスやWAVは指定できません。</HelpPopover>
          </div>
          <div className="flex gap-1.5">
            <AppSelect
              aria-label="Drama3 voiceモード"
              value={voiceMode}
              onChange={(event) => {
                const nextMode = event.target.value as "none" | "custom";
                setVoiceMode(nextMode);
                if (nextMode === "none") setVoiceParameter("drama3_voice", "none");
                else if (!voice.trim() || voice.trim().toLowerCase() === "none") setVoiceParameter("drama3_voice", "");
              }}
              className="h-8 w-28 shrink-0 text-xs"
            >
              <option value="none">none（自動）</option>
              <option value="custom">voice.gguf</option>
            </AppSelect>
            <Input
              id="drama3-voice"
              aria-label="Drama3 Drama専用voice.ggufサーバー絶対パス"
              value={voiceMode === "none" ? "" : voice}
              onChange={(event) => setVoiceParameter("drama3_voice", event.target.value)}
              placeholder={voiceMode === "none" ? "none（voice fileなし）" : "C:\\path\\to\\voice.voice.gguf"}
              disabled={voiceMode === "none"}
              className="text-xs"
            />
          </div>
        </div>

        <div className="space-y-1">
          <Label htmlFor="drama3-emotion" className="text-xs">感情・制御タグ</Label>
          <Textarea
            id="drama3-emotion"
            aria-label="Drama3感情タグ"
            value={emotion}
            onChange={(event) => setVoiceParameter("drama3_emotion", event.target.value)}
            placeholder="[happy] 明るく親しみやすく"
            className="min-h-16 text-xs"
          />
        </div>

        <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
          <label className="space-y-1 text-[10px] text-muted-foreground">
            <span>seed</span>
            <Input aria-label="Drama3 seed" type="number" min="0" max={Number.MAX_SAFE_INTEGER} step="1" value={seed ?? ""} onChange={(event) => setNumericParameter("drama3_seed", event.target.value, { integer: true, min: 0, max: Number.MAX_SAFE_INTEGER, label: "seed" })} className="h-8 text-xs" />
          </label>
          <label className="space-y-1 text-[10px] text-muted-foreground">
            <span>temperature</span>
            <Input aria-label="Drama3 temperature" type="number" min="0.000001" step="0.1" value={temperature ?? ""} onChange={(event) => setNumericParameter("drama3_temperature", event.target.value, { min: Number.MIN_VALUE, label: "temperature" })} className="h-8 text-xs" />
          </label>
          <label className="space-y-1 text-[10px] text-muted-foreground">
            <span>top_k</span>
            <Input aria-label="Drama3 top_k" type="number" min="1" max="4097" step="1" value={topK ?? ""} onChange={(event) => setNumericParameter("drama3_top_k", event.target.value, { integer: true, min: 1, max: 4097, label: "top_k" })} className="h-8 text-xs" />
          </label>
          <label className="space-y-1 text-[10px] text-muted-foreground">
            <span>top_p</span>
            <Input aria-label="Drama3 top_p" type="number" min="0.000001" max="1" step="0.01" value={topP ?? ""} onChange={(event) => setNumericParameter("drama3_top_p", event.target.value, { min: Number.MIN_VALUE, max: 1, label: "top_p" })} className="h-8 text-xs" />
          </label>
        </div>
      </div>

      <div className="space-y-2 rounded-md border bg-background/50 p-2.5">
        <div className="flex items-center justify-between gap-2">
          <div>
            <p className="inline-flex items-center gap-1 text-xs font-medium">
              参照WAVと正確な文字起こし
              <HelpPopover label="Drama3参照音声">同じ話者のWAVを必要な本数だけ登録できます（上限32本）。文字起こしは自動補完せず、入力した句読点・空白をそのまま保存します。</HelpPopover>
            </p>
            <p className="text-[10px] text-muted-foreground">合計 {formatDuration(totalDuration)} / 上限 {formatDuration(maxDuration)} / 最大 {MAX_REFERENCE_CLIPS}本（WAV / mono PCMに正規化）</p>
          </div>
          <div className="text-right text-[11px] tabular-nums text-muted-foreground">残り {formatDuration(remainingSeconds)}</div>
        </div>
        <div className="h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden="true">
          <div className={`h-full rounded-full transition-all ${progressPercent >= 100 ? "bg-destructive" : "bg-primary"}`} style={{ width: `${progressPercent}%` }} />
        </div>
        <div className="flex items-center gap-2">
          <Button type="button" variant="outline" size="sm" onClick={() => fileInputRef.current?.click()} disabled={!hasCharacter || uploading || remainingSeconds <= 0 || assets.length >= MAX_REFERENCE_CLIPS}>
            <UploadCloud className="size-3" /> WAVを追加
          </Button>
          <input ref={fileInputRef} type="file" accept=".wav,audio/wav" multiple className="sr-only" disabled={!hasCharacter || uploading || remainingSeconds <= 0 || assets.length >= MAX_REFERENCE_CLIPS} onChange={handleFileInput} />
        </div>
        {pendingFiles.length > 0 && (
          <div className="space-y-2 rounded border border-dashed p-2" aria-label="アップロード待ちのDrama3参照音声">
            {pendingFiles.map((pending) => (
              <div key={pending.id} className="flex items-start gap-2">
                <FileAudio className="mt-1 size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="truncate text-[11px]" title={pending.file.name}>{pending.file.name}</p>
                  <Textarea
                    aria-label={`${pending.file.name}の正確な文字起こし`}
                    value={pending.transcript}
                    onChange={(event) => setPendingFiles((current) => current.map((item) => item.id === pending.id ? { ...item, transcript: event.target.value } : item))}
                    placeholder="音声の内容を正確に入力（句読点・空白も保持）"
                    className="min-h-14 text-xs"
                  />
                </div>
                <Button type="button" variant="ghost" size="icon-xs" aria-label={`${pending.file.name}を取り消す`} onClick={() => setPendingFiles((current) => current.filter((item) => item.id !== pending.id))}>
                  <Trash2 className="size-3" />
                </Button>
              </div>
            ))}
            <Button type="button" size="sm" onClick={() => void uploadFiles()} disabled={uploading || pendingFiles.some((item) => !item.transcript.trim())}>
              {uploading && <Loader2 className="size-3 animate-spin" />}
              {uploading ? "追加中..." : "文字起こしを保存して追加"}
            </Button>
          </div>
        )}
        {voiceMode === "custom" && voice.trim() && isDrama3VoicePath(voice) && (
          <p className="text-[10px] text-muted-foreground">voice.ggufを使用中のため、保存済み参照WAVはこのキャラクターの合成では自動送信しません。登録原本と文字起こしは保持されます。</p>
        )}
        {assetsLoading ? (
          <div className="flex items-center gap-1.5 py-1 text-[11px] text-muted-foreground"><Loader2 className="size-3 animate-spin" />参照音声を読み込み中...</div>
        ) : assets.length === 0 ? (
          <p className="py-1 text-[11px] text-muted-foreground">参照音声はまだ登録されていません（Drama専用*.voice.gguf / noneのみでも利用できます）。</p>
        ) : (
          <ul className="space-y-1" aria-label="登録済みDrama3参照音声一覧">
            {assets.map((asset, index) => (
              <li key={asset.id} className="rounded-md border px-2 py-1.5">
                <div className="flex items-center gap-1.5">
                  <FileAudio className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate text-[11px]" title={asset.name}>{asset.name}</span>
                  <span className="shrink-0 text-[10px] tabular-nums text-muted-foreground">{formatDuration(asset.durationSeconds)}{formatBytes(asset.sizeBytes) ? ` / ${formatBytes(asset.sizeBytes)}` : ""}</span>
                  <Button type="button" variant="ghost" size="icon-xs" aria-label={playbackAssetId === asset.id ? `${asset.name}の再生を停止` : `${asset.name}を再生`} disabled={playbackLoadingId !== null && playbackLoadingId !== asset.id} onClick={() => void handleAssetPlayback(asset)}>
                    {playbackLoadingId === asset.id ? <Loader2 className="size-3 animate-spin" /> : playbackAssetId === asset.id ? <Square className="size-3" /> : <Play className="size-3" />}
                  </Button>
                  <Button type="button" variant="ghost" size="icon-xs" aria-label={`${asset.name}を上へ移動`} disabled={index === 0 || ordering} onClick={() => void moveAsset(index, -1)}><ArrowUp className="size-3" /></Button>
                  <Button type="button" variant="ghost" size="icon-xs" aria-label={`${asset.name}を下へ移動`} disabled={index === assets.length - 1 || ordering} onClick={() => void moveAsset(index, 1)}><ArrowDown className="size-3" /></Button>
                  <Button type="button" variant="ghost" size="icon-xs" className="text-destructive hover:text-destructive" aria-label={`${asset.name}を削除`} disabled={deletingAssetId === asset.id} onClick={() => void deleteAsset(asset)}>{deletingAssetId === asset.id ? <Loader2 className="size-3 animate-spin" /> : <Trash2 className="size-3" />}</Button>
                </div>
                <p className="mt-1 whitespace-pre-wrap break-words border-l-2 border-muted pl-2 text-[10px] text-muted-foreground">{asset.transcript}</p>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="space-y-2 rounded-md border bg-background/50 p-2.5">
        <div>
          <p className="inline-flex items-center gap-1 text-xs font-medium">
            試聴
            <HelpPopover label="Drama3試聴">現在のキャラクター設定・参照音声・感情タグで、AoiTalk API経由の音声を生成します。</HelpPopover>
          </p>
        </div>
        <Input aria-label="Drama3試聴テキスト" value={previewText} onChange={(event) => setPreviewText(event.target.value)} placeholder="試聴する文章を入力" disabled={!hasCharacter || previewLoading} />
        <div className="flex items-center gap-2">
          {previewLoading ? (
            <Button type="button" variant="destructive" size="sm" onClick={cancelPreview}>
              <Square className="size-3" /> 生成を中止
            </Button>
          ) : (
            <Button type="button" size="sm" onClick={() => void generatePreview()} disabled={!hasCharacter}>
              <Play className="size-3" /> 生成して試聴
            </Button>
          )}
          {previewUrl && <audio controls preload="none" src={previewUrl} className="h-8 min-w-0 flex-1" aria-label="Drama3試聴結果" />}
        </div>
      </div>

      {error && <p role="alert" className="flex items-start gap-1.5 whitespace-pre-wrap text-[11px] text-destructive"><CircleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />{error}</p>}
      {notice && <p role="status" className="text-[11px] text-muted-foreground">{notice}</p>}
      <audio ref={playbackAudioRef} className="hidden" aria-hidden="true" />
    </div>
  );
}
