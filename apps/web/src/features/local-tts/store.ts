/**
 * Shared reactive SolidJS store for WebUI local TTS (chibi-runtime@0.6.0).
 * Keeps Settings tab and Chat UI synchronized without polling.
 */
import { createSignal } from 'solid-js';
import {
  CHIBI_RUNTIME_VERSION,
  clampSpeed,
  detectRelaxedSimd,
  normalizeBackendMode,
  normalizeVoice,
  type ChibiBackendMode,
  type ChibiLocalTtsSettings,
  type ChibiVoice,
} from './catalog';
import { LocalTtsEngine, type ChibiRuntimeInfo, type ChibiSynthesisMetric } from './engine';
import {
  getInstalledChibiMeta,
  installChibiModels,
  readLocalTtsSettings,
  removeChibiModels,
  writeLocalTtsSettings,
  type InstallProgress,
  type InstalledModelMeta,
} from './storage';

const [checked, setChecked] = createSignal(false);
const [meta, setMeta] = createSignal<InstalledModelMeta | null>(null);
const [installing, setInstalling] = createSignal(false);
const [progress, setProgress] = createSignal<InstallProgress | null>(null);
const [error, setError] = createSignal('');
const [settings, setSettings] = createSignal<ChibiLocalTtsSettings>(readLocalTtsSettings());
const [speaking, setSpeaking] = createSignal(false);
const [speakingMessageId, setSpeakingMessageId] = createSignal('');
const [runtimeInfo, setRuntimeInfo] = createSignal<ChibiRuntimeInfo | null>(null);
const [lastMetric, setLastMetric] = createSignal<ChibiSynthesisMetric | null>(null);

const nativeRelaxed = detectRelaxedSimd();
let installAbort: AbortController | null = null;

const engine = new LocalTtsEngine({
  onStateChange: state => {
    setSpeaking(state.speaking);
    setSpeakingMessageId(state.messageId);
  },
  onRuntimeInfo: info => setRuntimeInfo(info),
  onMetric: metric => setLastMetric(metric),
  onError: msg => setError(msg),
});

let initialCheckStarted = false;

export async function refreshLocalTtsStatus(): Promise<boolean> {
  const installedMeta = await getInstalledChibiMeta();
  setMeta(installedMeta);
  setChecked(true);
  return installedMeta !== null;
}

export function ensureLocalTtsStatusChecked(): void {
  if (initialCheckStarted) return;
  initialCheckStarted = true;
  void refreshLocalTtsStatus();
}

export async function installLocalTts(): Promise<void> {
  if (installing()) return;
  setError('');
  setInstalling(true);
  setProgress(null);
  installAbort = new AbortController();
  try {
    const installedMeta = await installChibiModels({
      signal: installAbort.signal,
      onProgress: next => setProgress(next),
    });
    setMeta(installedMeta);
    setChecked(true);
    setProgress(null);
  } catch (reason) {
    if (reason instanceof DOMException && reason.name === 'AbortError') {
      setError('インストールを中断しました。');
    } else {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  } finally {
    installAbort = null;
    setInstalling(false);
  }
}

export function cancelLocalTtsInstall(): void {
  installAbort?.abort();
}

export async function removeLocalTts(): Promise<void> {
  engine.stop(true);
  setError('');
  await removeChibiModels();
  setMeta(null);
  setRuntimeInfo(null);
  setLastMetric(null);
  setChecked(true);
}

export function updateLocalTtsSettings(patch: Partial<ChibiLocalTtsSettings>): void {
  const prev = settings();
  const next: ChibiLocalTtsSettings = {
    autoRead: patch.autoRead !== undefined ? Boolean(patch.autoRead) : prev.autoRead,
    voice: patch.voice !== undefined ? normalizeVoice(patch.voice) : prev.voice,
    speed: patch.speed !== undefined ? clampSpeed(patch.speed) : prev.speed,
    backendMode: patch.backendMode !== undefined ? normalizeBackendMode(patch.backendMode) : prev.backendMode,
  };
  setSettings(next);
  writeLocalTtsSettings(next);
  if (prev.backendMode !== next.backendMode) {
    engine.stop(true);
    setRuntimeInfo(null);
  }
}

export function speakLocalTts(text: string, messageId = ''): void {
  if (!meta()) return;
  setError('');
  const current = settings();
  engine.speakText(text, {
    messageId,
    voice: current.voice,
    speed: current.speed,
    backendMode: current.backendMode,
  });
}

export function stopLocalTts(hard = false): void {
  engine.stop(hard);
}

export function feedLocalTtsStream(runId: string, cumulativeMarkdown: string): void {
  const current = settings();
  if (!meta() || !current.autoRead) return;
  engine.feedStream(runId, cumulativeMarkdown, {
    voice: current.voice,
    speed: current.speed,
    backendMode: current.backendMode,
  });
}

export function finishLocalTtsStream(runId: string, cumulativeMarkdown: string): void {
  const current = settings();
  if (!meta() || !current.autoRead) return;
  engine.finishStream(runId, cumulativeMarkdown, {
    voice: current.voice,
    speed: current.speed,
    backendMode: current.backendMode,
  });
}

export async function runLocalTtsBenchmark(
  sampleText = 'こんにちは。ローカル音声合成のテストです。',
  backendMode?: ChibiBackendMode,
): Promise<ChibiSynthesisMetric & { info: ChibiRuntimeInfo }> {
  const current = settings();
  setError('');
  const result = await engine.benchmark(sampleText, {
    voice: current.voice,
    speed: current.speed,
    backendMode: backendMode ?? current.backendMode,
  });
  setLastMetric(result);
  return result;
}

export const localTtsStore = {
  version: CHIBI_RUNTIME_VERSION,
  nativeRelaxed,
  checked,
  installed: () => meta() !== null,
  meta,
  installing,
  progress,
  error,
  settings,
  speaking,
  speakingMessageId,
  runtimeInfo,
  lastMetric,
  ensureStatusChecked: ensureLocalTtsStatusChecked,
  refreshStatus: refreshLocalTtsStatus,
  install: installLocalTts,
  cancelInstall: cancelLocalTtsInstall,
  remove: removeLocalTts,
  updateSettings: updateLocalTtsSettings,
  speak: speakLocalTts,
  stop: stopLocalTts,
  feedStream: feedLocalTtsStream,
  finishStream: finishLocalTtsStream,
  benchmark: runLocalTtsBenchmark,
};

export type { ChibiVoice, ChibiBackendMode, ChibiLocalTtsSettings };
