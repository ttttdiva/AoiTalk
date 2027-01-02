import { createSignal, onSettled, Show } from 'solid-js';
import { api, ApiError, message, type ScreenProps } from '../../platform';
import { ServiceState } from '../settings/Section';
import { isServerUnreachable, models, unavailable, verifyPersonal } from './DramaVoice';
import pageCss from '../settings/page.module.css';

export function DramaService(props: { screen: ScreenProps; user: string; actionLabel?: string | undefined }) {
  const lifetime = new AbortController();
  const [busy, setBusy] = createSignal(false);
  const [state, setState] = createSignal<'idle' | 'ok' | 'down' | 'server_down'>('idle');
  const [error, setError] = createSignal('');
  const [summary, setSummary] = createSignal('');

  onSettled(() => () => lifetime.abort());

  async function inspect() {
    if (busy() || !props.screen.online) return;
    setBusy(true);
    setError('');
    setSummary('');
    const signal = lifetime.signal;
    try {
      await verifyPersonal(props.user, signal);
      const settings = { signal, timeoutMs: 8000 };
      const status = await api<{ status?: string; healthy?: boolean }>('/api/tts/drama3/health', settings);
      if (!status || status.healthy === false || ['failed', 'error', 'unavailable'].includes(status.status ?? '')) {
        throw new ApiError(503, 'Drama3 の音声サービスが停止中または応答していません。');
      }
      const list = await api<{ data: { id: string }[] }>('/api/tts/drama3/models', settings);
      if (!Array.isArray(list?.data)) throw unavailable();
      const labels = models.filter(([id]) => list.data.some(model => model.id === id)).map(([, name]) => name);
      setState('ok');
      setSummary(labels.length ? '利用できるモデル　' + labels.join('、') : '対応モデルが見つかりません。');
    } catch (reason) {
      if (!signal.aborted) {
        if (isServerUnreachable(reason)) {
          setState('server_down');
          setError('AoiTalk サーバーに接続できません。');
        } else {
          setState('down');
          setError(message(reason));
        }
      }
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  const statusText = () => {
    if (busy()) return '確認中…';
    if (!props.screen.online || state() === 'server_down') return 'AoiTalk サーバー未接続';
    if (state() === 'ok') return '稼働中';
    if (state() === 'down') return '停止中';
    return '未確認';
  };

  const tone = () => {
    if (busy()) return 'neutral' as const;
    if (!props.screen.online || state() === 'server_down') return 'error' as const;
    if (state() === 'ok') return 'ok' as const;
    if (state() === 'down') return 'warn' as const;
    return 'neutral' as const;
  };

  return (
    <div class={pageCss.rows} aria-label="Drama3 の音声サービスの状態">
      <ServiceState
        name="Drama3 の音声サービス"
        status={statusText()}
        tone={tone()}
        error={error()}
        actionLabel={busy() ? '確認中…' : (props.actionLabel ?? '接続とモデルを確認')}
        onAction={() => void inspect()}
        actionDisabled={busy() || !props.screen.online}
        setting="Drama3 の音声サービス"
      />
      <Show when={summary() && props.screen.online}><p role="status">{summary()}</p></Show>
    </div>
  );
}
