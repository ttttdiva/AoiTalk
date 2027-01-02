import { createSignal, For, onSettled, Show } from 'solid-js';
import {
  CHIBI_MODEL_ASSETS,
  CHIBI_RUNTIME_VERSION,
  CHIBI_TOTAL_BYTES,
  CHIBI_VOICES,
  formatBytes,
  type ChibiBackendMode,
  type ChibiVoice,
} from '../local-tts/catalog';
import { LOCAL_TTS_THIRD_PARTY_NOTICES } from '../local-tts/licenses';
import { localTtsStore, type ChibiLocalTtsSettings } from '../local-tts/store';
import { useSettingChange } from './settingHistory';
import type { ScreenProps } from '../../platform';
import { Row, StatusBadge } from './Section';
import css from './page.module.css';
import styles from './settings.module.css';

export const LOCAL_TTS_VOICE_LABELS: Record<ChibiVoice, string> = {
  mio: '女性声（標準）',
  yamato: '男性声（標準）',
};

export function useLocalTtsChange() {
  const record = useSettingChange();
  return function update<K extends keyof ChibiLocalTtsSettings>(key: K, value: ChibiLocalTtsSettings[K], label: string, display: string) {
    const before = localTtsStore.settings()[key];
    if (before === value) return;
    localTtsStore.updateSettings({ [key]: value });
    record(label, display, async redo => {
      localTtsStore.updateSettings({ [key]: redo ? value : before });
      return true;
    });
  };
}

export default function LocalTtsSettings(props: { screen: ScreenProps }) {
  const update = useLocalTtsChange();
  const [testing, setTesting] = createSignal(false);
  const [notice, setNotice] = createSignal('');

  onSettled(() => {
    void localTtsStore.refreshStatus();
  });

  async function handleInstall() {
    setNotice('');
    await localTtsStore.install();
    if (localTtsStore.installed()) {
      setNotice('モデルをインストールしました（オフライン利用可）。');
    }
  }

  async function handleRemove() {
    if (!window.confirm('端末内に保存されたローカル読み上げモデル（約10MB）を削除しますか？')) return;
    setNotice('');
    await localTtsStore.remove();
    setNotice('ローカル読み上げモデルを削除しました。');
  }

  async function handleTestSpeak() {
    if (testing() || !localTtsStore.installed()) return;
    setNotice('');
    setTesting(true);
    try {
      localTtsStore.speak('こんにちは。ブラウザ内でローカル読み上げを実行しています。', 'settings-test');
      setNotice('ローカル音声を再生しています。');
    } finally {
      setTesting(false);
    }
  }

  const executionPathLabel = () => {
    const info = localTtsStore.runtimeInfo();
    if (info) {
      return info.build === 'relaxed'
        ? '高速モード（relaxed SIMD 稼働中）'
        : localTtsStore.settings().backendMode === 'simd'
          ? '標準互換モード（SIMD 固定）'
          : '標準互換モード（SIMD 稼働中）';
    }
    if (localTtsStore.settings().backendMode === 'simd') return '標準互換モード（SIMD 固定）';
    return localTtsStore.nativeRelaxed ? '自動（高速モード対応）' : '自動（標準互換モード）';
  };

  return (
    <div class={styles.form}>

      <h4>基本設定</h4>
      <div class={css.rows}>
        <Row label="導入状態">
          <span>{`モデル容量 約 ${formatBytes(CHIBI_TOTAL_BYTES)}`}</span>
          <StatusBadge tone={localTtsStore.installed() ? 'ok' : localTtsStore.installing() ? 'warn' : 'neutral'}>
            {localTtsStore.installing()
              ? 'ダウンロード中…'
              : localTtsStore.installed()
                ? '導入済み（オフライン利用可）'
                : '未導入'}
          </StatusBadge>
          <Show
            when={localTtsStore.installed()}
            fallback={
              <>
                <button
                  type="button"
                  class="primary"
                  disabled={localTtsStore.installing()}
                  onClick={() => void handleInstall()}
                >
                  {localTtsStore.installing()
                    ? 'インストール中…'
                    : `モデルを導入（約 ${formatBytes(CHIBI_TOTAL_BYTES)}）`}
                </button>
                <Show when={localTtsStore.installing()}>
                  <button type="button" class="outline" onClick={() => localTtsStore.cancelInstall()}>中断</button>
                </Show>
              </>
            }
          >
            <button type="button" class="outline" disabled={testing()} onClick={() => void handleTestSpeak()}>テスト再生</button>
            <Show when={localTtsStore.speaking()}>
              <button type="button" class="outline" onClick={() => localTtsStore.stop(true)}>停止</button>
            </Show>
          </Show>
        </Row>

        <Row label="声の種類">
          <select
            aria-label="ローカル読み上げの声"
            value={localTtsStore.settings().voice}
            onChange={e => {
              const voice = e.currentTarget.value as ChibiVoice;
              update('voice', voice, '声の種類', LOCAL_TTS_VOICE_LABELS[voice]);
            }}
          >
            <For each={CHIBI_VOICES}>
              {voice => <option value={voice}>{LOCAL_TTS_VOICE_LABELS[voice]}</option>}
            </For>
          </select>
        </Row>

        <Row label="話速">
          <input
            aria-label="話速"
            type="range"
            min="0.7"
            max="1.5"
            step="0.05"
            value={localTtsStore.settings().speed}
            onInput={e => update('speed', Number(e.currentTarget.value), '話速', e.currentTarget.value + '倍')}
          />
          <span class={css.unit}>{localTtsStore.settings().speed.toFixed(2)}x</span>
        </Row>
      </div>

      <Show when={localTtsStore.installing() && localTtsStore.progress()}>
        {p => (
          <div role="status" aria-live="polite">
            <progress max={p().totalBytes} value={p().loadedBytes} />
            <p class="muted">
              {p().stage === 'verifying'
                ? `検証中: ${p().currentFile}`
                : p().stage === 'saving'
                  ? '端末内へ保存中…'
                  : `取得中: ${p().currentFile} (${formatBytes(p().loadedBytes)} / ${formatBytes(p().totalBytes)})`}
            </p>
          </div>
        )}
      </Show>

      <Show when={localTtsStore.error()}><p role="alert">{localTtsStore.error()}</p></Show>
      <Show when={notice()}><p role="status">{notice()}</p></Show>

      <h4 data-setting="WASM 実行経路 速度計測 モデル削除 ランタイム">実行方式と端末内モデル</h4>
      <div class={css.rows}>
        <Row label="WASM 実行経路">
          <select
            aria-label="WASM 実行経路"
            value={localTtsStore.settings().backendMode}
            onChange={e => {
              const mode = e.currentTarget.value as ChibiBackendMode;
              update('backendMode', mode, 'WASM 実行経路', mode === 'simd' ? '標準互換固定' : '自動');
            }}
          >
            <option value="auto">自動</option>
            <option value="simd">標準互換固定</option>
          </select>
        </Row>
        <Row label="実行方式の状態">
          <span>{`内部ランタイム: chibi-runtime v${CHIBI_RUNTIME_VERSION}（対象ファイル ${CHIBI_MODEL_ASSETS.length} 件）`}</span>
          <span>{executionPathLabel()}</span>
        </Row>
        <Show when={localTtsStore.meta()}>
          {meta => (
            <Row label="保存日時">
              <span>{new Date(meta().installedAt).toLocaleString('ja-JP')}</span>
            </Row>
          )}
        </Show>
        <Row label="読み上げの速度計測">
          <button type="button" class="outline" onClick={() => props.screen.navigate('settings', 'local-tts-benchmark')}>
            計測ページを開く
          </button>
        </Row>
        <Show when={localTtsStore.installed()}>
          <Row label="端末内モデルの削除">
            <button type="button" class={css.dng} disabled={testing()} onClick={() => void handleRemove()}>
              端末内モデルを削除
            </button>
          </Row>
        </Show>
      </div>

      <h4 data-setting="ライセンス 帰属表記 Apache MIT">サードパーティライセンス・帰属表記</h4>
      <ul class={styles.checkList}>
        <For each={LOCAL_TTS_THIRD_PARTY_NOTICES}>
          {item => (
            <li>
              <strong>{item.name}</strong>（{item.license} / {item.copyright}）{' '}
              <a href={item.url} target="_blank" rel="noopener noreferrer">{item.url}</a>
            </li>
          )}
        </For>
      </ul>
    </div>
  );
}

export function LocalTtsBenchmark(props: { screen: ScreenProps }) {
  const [testing, setTesting] = createSignal(false);
  const [notice, setNotice] = createSignal('');
  const [failed, setFailed] = createSignal(false);
  const [checking, setChecking] = createSignal(true);
  onSettled(() => {
    void localTtsStore.refreshStatus().finally(() => setChecking(false));
  });

  async function handleBenchmark(mode: ChibiBackendMode) {
    if (testing() || !localTtsStore.installed()) return;
    setNotice('');
    setFailed(false);
    setTesting(true);
    try {
      const result = await localTtsStore.benchmark('こんにちは。今日はいい天気ですね。', mode);
      setNotice(`実測 (${result.build}): ${result.elapsedMs}ms / 音声 ${result.audioSec}s / RTFx ${result.rtfx}x`);
    } catch (reason) {
      setFailed(true);
      setNotice(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setTesting(false);
    }
  }

  return (
    <div class={css.rows} aria-busy={checking() || testing() ? 'true' : undefined}>
      <Show when={!checking()} fallback={<span role="status">端末内モデルを確認中…</span>}>
        <Show when={localTtsStore.installed()} fallback={
          <Row label="端末内モデル">
            <button type="button" class="outline" onClick={() => props.screen.navigate('settings', 'local-tts')}>読み上げ設定を開く</button>
          </Row>
        }>
          <Row label="速度計測">
            <button type="button" class="outline" disabled={testing()} onClick={() => void handleBenchmark('auto')}>速度計測（自動）</button>
            <button type="button" class="outline" disabled={testing()} onClick={() => void handleBenchmark('simd')}>速度計測（標準互換）</button>
          </Row>
          <Show when={localTtsStore.lastMetric()}>
            {metric => (
              <Row label="直近の合成速度">
                <span>{metric().elapsedMs}ms（音声 {metric().audioSec}s / RTFx {metric().rtfx}x）</span>
              </Row>
            )}
          </Show>
          <Show when={testing()}><p role="status">読み上げ速度を計測中…</p></Show>
          <Show when={notice()}><p role={failed() ? 'alert' : 'status'}>{notice()}</p></Show>
        </Show>
      </Show>
    </div>
  );
}
