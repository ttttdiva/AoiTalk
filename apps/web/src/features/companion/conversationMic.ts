import { createEffect, createSignal, onCleanup } from 'solid-js';
import { sessionSignal } from '../../platform';
import type { RoomTurn } from '../../shell/persona';
import { createVoice } from '../chat/personal/voice';
import { localTtsStore } from '../local-tts/store';

interface ConversationMicOptions {
  embedded: boolean;
  turn: () => RoomTurn | undefined;
  session: () => string | undefined;
  blocked: () => boolean;
  send: (text: string) => void;
}

/** The room survives the first send creating a thread. Each capture belongs
 * to one conversation, and is discarded if playback or another turn starts. */
export function createConversationMic(options: ConversationMicOptions) {
  const account = sessionSignal();
  const [enabled, setEnabled] = createSignal(false);
  let timer: number | undefined;
  let epoch = 0;
  const session = () => options.session() || '';
  function ready() {
    if (!enabled() || account.aborted || document.hidden || options.blocked() || localTtsStore.speaking()) return false;
    const turn = options.turn();
    return !options.embedded || !!turn?.sendVoice && !turn.busy && turn.session === session();
  }

  const input = createVoice(() => {
    const id = session(), project = options.turn()?.voiceProject;
    return {
      ...(id && id !== 'offline' ? { conversation_session_id: id } : {}),
      ...(project ? { project_id: project } : {}),
    };
  }, text => {
    if (!ready()) return;
    if (options.embedded) options.turn()?.sendVoice?.(text.trim());
    else options.send(text.trim());
  });

  function pause() {
    ++epoch;
    clearTimeout(timer);
    input.cancel();
  }
  function stop() {
    pause();
    setEnabled(false);
  }
  function toggle() {
    if (enabled()) stop();
    else if (!document.hidden && !account.aborted) {
      input.clearError();
      setEnabled(true);
    }
  }
  function schedule(token: number) {
    // Leave a little room for the last sound from the speaker to die away.
    timer = window.setTimeout(async () => {
      if (token !== epoch || !ready()) return;
      await input.record('conversation');
      if (token !== epoch) return;
      if (input.error()) stop();
      else if (ready()) schedule(token);
    }, 300);
  }
  createEffect(ready, active => {
    pause();
    if (active) schedule(epoch);
  });

  const visibility = () => { if (document.hidden) stop(); };
  document.addEventListener('visibilitychange', visibility);
  account.addEventListener('abort', stop, { once: true });
  onCleanup(() => {
    document.removeEventListener('visibilitychange', visibility);
    account.removeEventListener('abort', stop);
    ++epoch;
    clearTimeout(timer);
    input.dispose();
  });
  return { enabled, phase: input.phase, toggle, stop, error: input.error, clearError: input.clearError };
}
