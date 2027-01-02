import { createSignal, onCleanup } from 'solid-js';
import { api, json, message } from '../platform';
import { modelLabel, type DisabledBy } from './modelAvailability';

export type LocalModel = {
  disabled_by?: DisabledBy;
  id: string;
  label?: string;
  server?: string | null;
  server_label?: string | null;
  runtime_state?: string;
  runtime_error?: string | null;
};

export const localProvider = 'openai_compatible_local';

export function providerName(id: string, label?: string) {
  return id === localProvider ? 'ローカルLLM' : label || id;
}

export function modelName(provider: string, model: LocalModel) {
  const name = model.label || model.id;
  return modelLabel(provider === localProvider && model.server_label ? `${name} (${model.server_label})` : name, model.disabled_by);
}

export function byEngine<T extends LocalModel>(provider: string, models: T[]) {
  const groups = new Map<string, T[]>();
  for (const model of models) {
    const engine = provider === localProvider ? model.server_label || '' : '';
    if (!groups.has(engine)) groups.set(engine, []);
    groups.get(engine)!.push(model);
  }
  return [...groups.entries()];
}

const states: Record<string, string> = {
  stopped: '停止中', starting: '起動中…', ready: '利用可能', failed: '起動失敗', not_installed: '未インストール',
};

export function runtimeLabel(item: LocalModel) {
  if (item.server !== 'basalt' || !item.runtime_state) return '';
  return item.runtime_error || states[item.runtime_state] || '';
}

// Only call select from a user action. Restoring a saved route must stay passive.
export function createLocalStartup() {
  const [status, setStatus] = createSignal('');
  const [retryable, setRetryable] = createSignal(false);
  let pending: AbortController | undefined;
  let timer: number | undefined;
  function stopPolling() {
    pending?.abort();
    window.clearTimeout(timer);
  }
  onCleanup(stopPolling);
  function cancel() {
    stopPolling();
    setStatus('');
    setRetryable(false);
  }

  function select(provider: string, model?: LocalModel, sessionId?: string) {
    cancel();
    if (provider !== localProvider || model?.server !== 'basalt' || model.disabled_by || model.runtime_state === 'not_installed') return;
    const id = model.id;
    pending = new AbortController();
    const { signal } = pending;
    setStatus('Basalt を起動中…');
    async function check(start: boolean) {
      try {
        const result = await api<{runtime_state: string; runtime_error?: string}>('/api/llm/session-settings', {
          ...json('PUT', {session_id: sessionId, [start ? 'start_local_model' : 'local_model_status']: id}), signal,
        });
        if (signal.aborted) return;
        if (result.runtime_state === 'starting') {
          timer = window.setTimeout(() => void check(false), 1500);
        } else {
          setRetryable(result.runtime_state !== 'ready');
          setStatus(result.runtime_state === 'ready' ? '' :
            result.runtime_error || states[result.runtime_state] || result.runtime_state);
        }
      } catch (reason) {
        if (signal.aborted) return;
        setRetryable(true);
        setStatus(message(reason));
      }
    }
    void check(true);
  }
  return { status, select, cancel, retryable };
}
