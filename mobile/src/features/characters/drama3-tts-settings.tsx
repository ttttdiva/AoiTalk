import React, { useCallback, useEffect, useRef, useState } from "react";
import { Alert, StyleSheet, TextInput as NativeTextInput, View } from "react-native";
import * as DocumentPicker from "expo-document-picker";
import { Button, Chip, Surface, Text } from "react-native-paper";
import { useFocusEffect } from "expo-router";
import type { ManagedCharacter } from "../../types/api";
import { getConfiguredApiServerFingerprint } from "../../lib/api-client";
import {
  DRAMA3_DEFAULT_MODEL,
  DRAMA3_MODEL_IDS,
  arrayBufferToBase64,
  drama3TtsApi,
  readDrama3Parameters,
  validateDrama3VoiceParameters,
  type Drama3Asset,
  type Drama3VoiceParameters,
} from "../../lib/drama3-tts-api";
import { useNetworkStore } from "../../stores/network";

type Props = {
  character: ManagedCharacter;
  isAuthenticated: boolean;
  onSaved?: () => void;
};

type PickedReference = { uri: string; name: string; mimeType?: string | null };

const MODEL_LABELS: Record<string, string> = {
  "drama3-small": "Drama3 Small",
  "drama3-q4_k": "Drama3 Q4_K",
  "drama3-q5_k": "Drama3 Q5_K",
};

function numberText(value: unknown): string {
  return typeof value === "number" && Number.isFinite(value) ? String(value) : "";
}

function asDraft(value: unknown): Drama3VoiceParameters {
  try { return readDrama3Parameters(value); }
  catch { return { drama3_model: DRAMA3_DEFAULT_MODEL, drama3_voice: "none" }; }
}

function describeError(error: unknown, fallback: string): string {
  return error instanceof Error && error.message.trim() ? error.message : fallback;
}

// Keep expo-av out of the settings import graph until the user starts a preview.
function voiceAudio(): typeof import("../conversation/voice-audio") {
  return require("../conversation/voice-audio");
}

/** Native Drama3 settings; all writes/previews are direct online API calls. */
export function NativeDrama3TtsSettings({ character, isAuthenticated, onSaved }: Props) {
  const connected = useNetworkStore((state) => state.connected);
  const [enabled, setEnabled] = useState(character.voice_engine === "drama3_tts");
  const [parameters, setParameters] = useState<Drama3VoiceParameters>(() => asDraft(character.voice_parameters));
  const [assets, setAssets] = useState<Drama3Asset[]>([]);
  const [maxDuration, setMaxDuration] = useState(120);
  const [totalDuration, setTotalDuration] = useState(0);
  const [pendingFile, setPendingFile] = useState<PickedReference | null>(null);
  const [pendingTranscript, setPendingTranscript] = useState("");
  const [previewText, setPreviewText] = useState("こんにちは。これはDrama3の試聴です。");
  const [busy, setBusy] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [playingAssetId, setPlayingAssetId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const lifetime = useRef<AbortController | null>(null);
  const previewAbort = useRef<AbortController | null>(null);
  const assetPlaybackAbort = useRef<AbortController | null>(null);
  const online = isAuthenticated && connected !== false;
  const hasCharacter = Boolean(character.id.trim());

  useEffect(() => {
    setParameters(asDraft(character.voice_parameters));
    setEnabled(character.voice_engine === "drama3_tts");
  }, [character.id, character.updated_at, character.voice_engine, character.voice_parameters]);

  const loadAssets = useCallback(async (signal?: AbortSignal) => {
    if (!online || !hasCharacter) return;
    try {
      const server = await getConfiguredApiServerFingerprint();
      const result = await drama3TtsApi.listAssets(server, character.id, signal);
      if (signal?.aborted) return;
      setAssets(result.assets);
      setTotalDuration(result.totalDurationSeconds);
      setMaxDuration(result.maxDurationSeconds);
      // Keep the character draft aligned with the server-owned asset metadata.
      // This prevents a later settings PUT from replacing the asset list with
      // the stale pre-upload character snapshot.
      setParameters((current) => ({
        ...current,
        drama3_reference_assets: result.assets.map((asset) => ({ ...asset.raw, id: asset.id, transcript: asset.transcript })),
      }));
      setError(null);
    } catch (cause) {
      if (!signal?.aborted) setError(describeError(cause, "Drama3参照音声を取得できません。"));
    }
  }, [character.id, hasCharacter, online]);

  useFocusEffect(useCallback(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    setError(null);
    setNotice(null);
    if (enabled) void loadAssets(controller.signal);
    return () => {
      controller.abort();
      previewAbort.current?.abort();
      assetPlaybackAbort.current?.abort();
      if (lifetime.current === controller) lifetime.current = null;
    };
  }, [enabled, loadAssets]));

  const patch = useCallback((key: string, value: unknown) => {
    setParameters((current) => ({ ...current, [key]: value }));
  }, []);

  const save = useCallback(async (selectDrama3 = enabled) => {
    if (!online) {
      setError("Drama3設定の保存にはAoiTalkサーバーへの接続が必要です。オフライン中は保存できません。");
      return false;
    }
    let validated: Drama3VoiceParameters;
    try { validated = validateDrama3VoiceParameters(parameters); }
    catch (cause) {
      setError(describeError(cause, "Drama3設定を確認してください。"));
      return false;
    }
    setBusy(true);
    setError(null);
    try {
      const server = await getConfiguredApiServerFingerprint();
      if (selectDrama3 && !enabled) {
        // Enterprise servers reject this capability with 403.  A transient
        // 503 (runtime not installed/ready) is allowed so the character
        // setting can still be prepared; only the server capability boundary
        // prevents engine selection.
        try { await drama3TtsApi.health(server); }
        catch (cause) {
          if ((cause as { status?: unknown }).status === 403) throw cause;
        }
      }
      await drama3TtsApi.saveCharacterVoice(server, character.id, validated, { enabled: selectDrama3 });
      setParameters(validated);
      setEnabled(selectDrama3);
      setNotice("Drama3設定を保存しました。");
      onSaved?.();
      if (selectDrama3) void loadAssets();
      return true;
    } catch (cause) {
      setError(describeError(cause, "Drama3設定を保存できませんでした。"));
      return false;
    } finally { setBusy(false); }
  }, [character.id, enabled, loadAssets, onSaved, online, parameters]);

  const chooseReference = useCallback(async () => {
    if (!online || !enabled || busy) return;
    if (assets.length >= 32) {
      setError("Drama3の参照WAVは最大32件です。");
      return;
    }
    setError(null);
    try {
      const result = await DocumentPicker.getDocumentAsync({
        type: ["audio/wav", "audio/x-wav", "audio/wave"],
        copyToCacheDirectory: false,
        multiple: false,
      });
      if (result.canceled || !result.assets[0]) return;
      const picked = result.assets[0];
      setPendingFile({ uri: picked.uri, name: picked.name || "reference.wav", mimeType: picked.mimeType });
      setPendingTranscript("");
      setNotice("参照音声の正確な文字起こしを入力して追加してください。自動補完は行いません。");
    } catch (cause) { setError(describeError(cause, "参照WAVを選択できませんでした。")); }
  }, [assets.length, busy, enabled, online]);

  const uploadReference = useCallback(async () => {
    if (!pendingFile || !pendingTranscript.trim() || !online) {
      setError("参照WAVと正確な文字起こしを入力してください。");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const server = await getConfiguredApiServerFingerprint();
      await drama3TtsApi.uploadReferenceWav(server, character.id, pendingFile, pendingTranscript, lifetime.current?.signal);
      setPendingFile(null);
      setPendingTranscript("");
      setNotice("参照WAVを追加しました。文字起こしは入力した原文のまま保存されています。");
      await loadAssets(lifetime.current?.signal);
      onSaved?.();
    } catch (cause) { setError(describeError(cause, "参照WAVを追加できませんでした。")); }
    finally { setBusy(false); }
  }, [character.id, loadAssets, onSaved, online, pendingFile, pendingTranscript]);

  const removeReference = useCallback(async (asset: Drama3Asset) => {
    if (!online || busy) return;
    Alert.alert("参照音声を削除", `「${asset.name}」を削除しますか？`, [
      { text: "キャンセル", style: "cancel" },
      { text: "削除", style: "destructive", onPress: () => {
        void (async () => {
          setBusy(true);
          setError(null);
          try {
            const server = await getConfiguredApiServerFingerprint();
            await drama3TtsApi.deleteAsset(server, character.id, asset.id, lifetime.current?.signal);
            await loadAssets(lifetime.current?.signal);
            setNotice("参照WAVを削除しました。");
            onSaved?.();
          } catch (cause) { setError(describeError(cause, "参照WAVを削除できませんでした。")); }
          finally { setBusy(false); }
        })();
      } },
    ]);
  }, [busy, character.id, loadAssets, onSaved, online]);

  const playReference = useCallback(async (asset: Drama3Asset) => {
    if (!online || busy) return;
    if (playingAssetId === asset.id) {
      assetPlaybackAbort.current?.abort();
      assetPlaybackAbort.current = null;
      setPlayingAssetId(null);
      return;
    }
    assetPlaybackAbort.current?.abort();
    const controller = new AbortController();
    assetPlaybackAbort.current = controller;
    setPlayingAssetId(asset.id);
    setError(null);
    try {
      const server = await getConfiguredApiServerFingerprint();
      const bytes = await drama3TtsApi.assetContent(server, character.id, asset.id, controller.signal);
      if (!controller.signal.aborted) await voiceAudio().playVoiceBase64(arrayBufferToBase64(bytes), controller.signal, character.name);
    } catch (cause) {
      if (!controller.signal.aborted) setError(describeError(cause, "参照WAVを再生できませんでした。"));
    } finally {
      if (assetPlaybackAbort.current === controller) {
        assetPlaybackAbort.current = null;
        setPlayingAssetId(null);
      }
    }
  }, [busy, character.id, character.name, online, playingAssetId]);

  const selectedModel = parameters.drama3_model ?? DRAMA3_DEFAULT_MODEL;
  const voice = typeof parameters.drama3_voice === "string" ? parameters.drama3_voice : "none";

  const preview = useCallback(async () => {
    if (previewAbort.current) {
      previewAbort.current.abort();
      previewAbort.current = null;
      setPreviewing(false);
      return;
    }
    if (!online || !enabled) {
      setError("Drama3試聴には、Drama3を選択してサーバーへ接続してください。");
      return;
    }
    if (!previewText.trim()) {
      setError("試聴テキストを入力してください。");
      return;
    }
    const controller = new AbortController();
    previewAbort.current = controller;
    setPreviewing(true);
    setError(null);
    try {
      const server = await getConfiguredApiServerFingerprint();
      // Drama3 has mutually exclusive conditioning sources: a selected
      // server-side voice.gguf disables reference WAVs for this preview, while
      // `none` uses the saved character references.  The saved asset metadata
      // is retained even when a voice file is selected.
      const referenceIds = voice === "none" ? assets.map((asset) => asset.id) : [];
      const bytes = await drama3TtsApi.preview(server, character.id, parameters, previewText, referenceIds, controller.signal);
      if (!controller.signal.aborted) await voiceAudio().playVoiceBase64(arrayBufferToBase64(bytes), controller.signal, character.name);
    } catch (cause) {
      if (!controller.signal.aborted) setError(describeError(cause, "Drama3試聴の生成に失敗しました。"));
    } finally {
      if (previewAbort.current === controller) {
        previewAbort.current = null;
        setPreviewing(false);
      }
    }
  }, [assets, character.id, character.name, enabled, online, parameters, previewText, voice]);

  return (
    <Surface elevation={0} style={styles.card}>
      <View style={styles.headingRow}>
        <View style={styles.headingText}>
          <Text style={styles.title}>Drama3 TTS</Text>
          <Text style={styles.helper}>
            キャラクターごとにモデル・voice.gguf・参照WAV・生成条件を保存します。音声本体はサーバー側で管理します。
          </Text>
        </View>
        <Chip compact icon={enabled ? "check" : "minus"}>{enabled ? "選択中" : "未選択"}</Chip>
      </View>

      {!isAuthenticated ? <Text style={styles.offline}>ログインするとDrama3の設定を保存できます。</Text> : null}
      {connected === false ? <Text style={styles.offline}>オフライン中は参照音声の変更・設定保存・試聴を利用できません。</Text> : null}
      {!enabled ? <Button mode="outlined" disabled={!online || busy} loading={busy} onPress={() => void save(true)}>Drama3 TTSを選択</Button> : null}

      <View style={[styles.controls, !enabled && styles.disabled]} pointerEvents={enabled ? "auto" : "none"}>
        <Text style={styles.label}>キャラクター別モデル</Text>
        <View style={styles.modelButtons}>
          {DRAMA3_MODEL_IDS.map((model) => (
            <Button key={model} compact mode={selectedModel === model ? "contained" : "outlined"} onPress={() => patch("drama3_model", model)}>{MODEL_LABELS[model]}</Button>
          ))}
        </View>

        <NativeTextInput
          placeholder="voice.gguf（none またはサーバー絶対パス）"
          value={voice}
          onChangeText={(value) => patch("drama3_voice", value.trim() || "none")}
          autoCapitalize="none" style={styles.input} editable={!busy}
        />
        <Text style={styles.caption}>WAVや端末の file:// / content:// URI は指定できません。</Text>
        <Text style={styles.caption}>voice.ggufを指定すると通常合成・試聴では参照WAVを使いません。noneでは保存済み参照WAVを使います（原本は削除しません）。</Text>

        <NativeTextInput
          placeholder="感情タグ（inline）: 例 [happy] 明るく親しみやすく"
          value={typeof parameters.drama3_emotion === "string" ? parameters.drama3_emotion : ""}
          onChangeText={(value) => patch("drama3_emotion", value)}
          style={styles.input} editable={!busy}
        />

        <View style={styles.numberGrid}>
          {([ ["drama3_seed", "seed"], ["drama3_temperature", "temperature"], ["drama3_top_k", "top_k"], ["drama3_top_p", "top_p"] ] as const).map(([key, label]) => (
            <NativeTextInput
              key={key} placeholder={label} value={numberText(parameters[key])}
              keyboardType={key === "drama3_seed" || key === "drama3_top_k" ? "number-pad" : "decimal-pad"}
              style={styles.numberInput} editable={!busy}
              onChangeText={(value) => {
                const normalized = value.trim();
                if (!normalized) {
                  setParameters((current) => { const next = { ...current }; delete next[key]; return next; });
                  return;
                }
                const number = Number(normalized);
                if (Number.isFinite(number)) patch(key, number);
              }}
            />
          ))}
        </View>
        <Text style={styles.caption}>temperature: 0より大きい値 / top_k: 1〜4097 / top_p: 0より大きく1以下。範囲外は保存時に拒否します。</Text>

        <View style={styles.divider} />
        <View style={styles.assetHeading}>
          <View style={styles.headingText}>
            <Text style={styles.label}>参照WAV（文字起こし必須）</Text>
            <Text style={styles.caption}>{Math.round(totalDuration)}秒 / 最大{Math.round(maxDuration)}秒</Text>
          </View>
          <Button compact disabled={!online || busy} onPress={() => void chooseReference()}>WAVを選択</Button>
        </View>

        {pendingFile ? (
          <Surface style={styles.pending} elevation={0}>
            <Text style={styles.pendingName}>{pendingFile.name}</Text>
            <NativeTextInput placeholder="正確な文字起こし（必須）" value={pendingTranscript} onChangeText={setPendingTranscript} multiline style={styles.input} editable={!busy} />
            <View style={styles.inlineButtons}>
              <Button compact disabled={busy} onPress={() => { setPendingFile(null); setPendingTranscript(""); }}>取消</Button>
              <Button compact mode="contained" loading={busy} disabled={busy || !pendingTranscript.trim()} onPress={() => void uploadReference()}>追加</Button>
            </View>
          </Surface>
        ) : null}
        {assets.length === 0 ? <Text style={styles.caption}>登録済みの参照WAVはありません。</Text> : assets.map((asset) => (
          <View key={asset.id} style={styles.assetRow}>
            <View style={styles.headingText}>
              <Text style={styles.assetName}>{asset.name}</Text>
              <Text style={styles.caption} numberOfLines={2}>文字起こし: {asset.transcript}</Text>
            </View>
            <View style={styles.inlineButtons}>
              <Button compact disabled={busy || !online} onPress={() => void playReference(asset)}>{playingAssetId === asset.id ? "停止" : "再生"}</Button>
              <Button compact disabled={busy || !online} onPress={() => void removeReference(asset)}>削除</Button>
            </View>
          </View>
        ))}

        <Button mode="contained" loading={busy} disabled={busy || !online} onPress={() => void save(true)}>Drama3設定を保存</Button>
        <NativeTextInput placeholder="試聴テキスト" value={previewText} onChangeText={setPreviewText} multiline maxLength={1000} style={styles.input} editable={!previewing} />
        <Button mode="outlined" loading={previewing} disabled={!online || busy} onPress={() => void preview()}>{previewing ? "試聴を中止" : "生成して試聴"}</Button>
      </View>
      {error ? <Text accessibilityLiveRegion="polite" style={styles.error}>{error}</Text> : null}
      {notice ? <Text accessibilityLiveRegion="polite" style={styles.notice}>{notice}</Text> : null}
    </Surface>
  );
}

const styles = StyleSheet.create({
  card: { backgroundColor: "#1e1e2e", borderRadius: 12, padding: 14, marginHorizontal: 16, marginTop: 16, gap: 8 },
  headingRow: { flexDirection: "row", alignItems: "flex-start", gap: 8 },
  headingText: { flex: 1 },
  title: { color: "#bd9aff", fontSize: 14, fontWeight: "700" },
  helper: { color: "#a6adc8", fontSize: 12, lineHeight: 18, marginTop: 3 },
  label: { color: "#cdd6f4", fontSize: 13, fontWeight: "600" },
  radioLabel: { color: "#cdd6f4", fontSize: 13 },
  modelButtons: { flexDirection: "row", flexWrap: "wrap", gap: 6 },
  controls: { gap: 8 },
  disabled: { opacity: 0.55 },
  input: { backgroundColor: "#11111b" },
  numberGrid: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  numberInput: { flexGrow: 1, flexBasis: "45%", minWidth: 120, backgroundColor: "#11111b" },
  caption: { color: "#8f8aa8", fontSize: 11, lineHeight: 16 },
  offline: { color: "#f9e2af", fontSize: 12, lineHeight: 18 },
  divider: { backgroundColor: "#343149", marginVertical: 4 },
  assetHeading: { flexDirection: "row", alignItems: "center", gap: 8 },
  assetRow: { flexDirection: "row", alignItems: "center", gap: 8, borderBottomWidth: 1, borderBottomColor: "#343149", paddingVertical: 6 },
  assetName: { color: "#cdd6f4", fontSize: 12, fontWeight: "600" },
  pending: { backgroundColor: "#11111b", borderRadius: 8, padding: 8, gap: 6 },
  pendingName: { color: "#cdd6f4", fontSize: 12 },
  inlineButtons: { flexDirection: "row", justifyContent: "flex-end", gap: 8 },
  error: { color: "#f38ba8", fontSize: 12, lineHeight: 17 },
  notice: { color: "#a6e3a1", fontSize: 12, lineHeight: 17 },
});
