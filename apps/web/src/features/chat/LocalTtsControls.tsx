import { For, onSettled, Show } from 'solid-js';
import { CHIBI_VOICES, type ChibiVoice } from '../local-tts/catalog';
import { localTtsStore } from '../local-tts/store';

const SPEED_OPTIONS = [0.8, 0.9, 1.0, 1.15, 1.3, 1.5] as const;

/**
 * Compact header controls for local chibi-tts playback.
 * Renders nothing while the model is not installed so chat stays uncluttered.
 */
export function LocalTtsHeaderControls() {
  onSettled(() => {
    localTtsStore.ensureStatusChecked();
  });

  return (
    <Show when={localTtsStore.installed()}>
      <div
        role="group"
        aria-label="ローカル読み上げ"
        style={{ display: 'inline-flex', 'align-items': 'center', gap: '6px' }}
      >
        <button
          type="button"
          class="outline"
          role="switch"
          aria-checked={localTtsStore.settings().autoRead ? 'true' : 'false'}
          title="チャット応答をローカル音声で自動読み上げ"
          onClick={() => localTtsStore.updateSettings({ autoRead: !localTtsStore.settings().autoRead })}
        >
          {localTtsStore.settings().autoRead ? '自動読み上げ ON' : '自動読み上げ OFF'}
        </button>
        <select
          aria-label="ローカル読み上げの声"
          title="読み上げの声"
          value={localTtsStore.settings().voice}
          onChange={e => localTtsStore.updateSettings({ voice: e.currentTarget.value as ChibiVoice })}
        >
          <For each={CHIBI_VOICES}>
            {voice => <option value={voice}>{voice}</option>}
          </For>
        </select>
        <select
          aria-label="ローカル読み上げの話速"
          title="読み上げの話速"
          value={String(localTtsStore.settings().speed)}
          onChange={e => localTtsStore.updateSettings({ speed: Number(e.currentTarget.value) })}
        >
          <For each={SPEED_OPTIONS}>
            {spd => <option value={String(spd)}>{spd.toFixed(2)}x</option>}
          </For>
        </select>
        <Show when={localTtsStore.speaking()}>
          <button
            type="button"
            class="outline"
            aria-label="ローカル読み上げを停止"
            onClick={() => localTtsStore.stop(true)}
          >
            読み上げ停止
          </button>
        </Show>
      </div>
    </Show>
  );
}

/**
 * Per-message play/stop button for assistant messages.
 * Hidden completely when the local TTS model is not installed.
 */
export function LocalTtsMessageButton(props: { messageId: string; text: string }) {
  const isPlaying = () => localTtsStore.speaking() && localTtsStore.speakingMessageId() === props.messageId;
  return (
    <Show when={localTtsStore.installed() && props.text.trim().length > 0}>
      <button
        type="button"
        class="icon"
        title={isPlaying() ? 'ローカル読み上げを停止' : 'ローカルで読み上げ (chibi-tts)'}
        aria-label={isPlaying() ? 'ローカル読み上げを停止' : 'ローカルで読み上げ'}
        onClick={() => {
          if (isPlaying()) localTtsStore.stop(true);
          else localTtsStore.speak(props.text, props.messageId);
        }}
      >
        <svg
          width="17"
          height="17"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          {isPlaying() ? (
            <rect x="6" y="6" width="12" height="12" rx="2" />
          ) : (
            <path d="M3 8h4l5-4v16l-5-4H3zM16 8a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14" />
          )}
        </svg>
      </button>
    </Show>
  );
}
