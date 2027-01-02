import { createSignal, onSettled, Show } from 'solid-js';
import { api, ApiError, message, type WorkspaceUser } from '../platform';
import { Dialog } from './Tools';

const health = (signal: AbortSignal) => api<{boot_id:string;status:string}>('/api/health',
  {cache:'no-store', signal:AbortSignal.any([signal,AbortSignal.timeout(5000)])});

/** False only on a definite answer: an unanswered check never holds a forced restart, the server authorizes the POST. */
export async function restartAllowed(actor:string, signal: AbortSignal) {
  const options = {cache:'no-store' as const, signal:AbortSignal.any([signal,AbortSignal.timeout(5000)])};
  try {
    const session = await api<{authenticated:boolean;user?:WorkspaceUser}>('/api/v2/session',options);
    return session.authenticated && session.user?.id === actor && session.user.role === 'admin';
  } catch {
    signal.throwIfAborted();
    return true;
  }
}

export default function Restart(props:{actor:string;close:()=>void}) {
  const [status, setStatus] = createSignal('現在のサービスを確認しています…');
  const [busy, setBusy] = createSignal(true);
  const controller = new AbortController();
  const signal = controller.signal;
  let timer: number | undefined;
  async function start() {
    if (!await restartAllowed(props.actor,signal)) {
      props.close();
      return;
    }
    // A hung or degraded server is restarted too; its boot_id is only used to recognize the new boot.
    let previous = await health(signal).then(value => value.boot_id || undefined, () => undefined);
    if (signal.aborted) return;
    setStatus('強制再起動を要求しています…');
    try {
      const result = await api<{success:boolean}>('/api/admin/restart',
        {method:'POST',signal:AbortSignal.any([signal,AbortSignal.timeout(15000)])});
      if (!result.success) throw new ApiError(409,'再起動を開始できませんでした。');
    } catch (reason) {
      if (signal.aborted) return;
      // 409: a restart is already running, so follow it.
      if (reason instanceof ApiError && reason.status >= 400 && reason.status < 500 && reason.status !== 409) throw reason;
      // An interrupted response is not proof of failure. Never repeat the POST.
    }
    let interrupted = false;
    const until = Date.now() + 300000;
    setStatus('サービスの起動完了を確認しています…');
    async function poll() {
      if (signal.aborted) return;
      try {
        const current = await health(signal);
        // Without an earlier boot_id, an outage or a later change shows the new boot.
        if (current.status === 'ok' && current.boot_id && current.boot_id !== previous && (previous || interrupted)) {
          setStatus('再起動が完了しました。');
          setBusy(false);
          location.reload();
          return;
        }
        previous ??= current.boot_id;
      } catch { interrupted = true; /* A temporary outage is expected while changing processes. */ }
      if (signal.aborted) return;
      if (Date.now() < until) timer = window.setTimeout(() => void poll(),2000);
      else { setStatus('5分以内に復帰を確認できませんでした。処理状況を確認してください。'); setBusy(false); }
    }
    await poll();
  }
  onSettled(() => {
    void start().catch(reason => {
      if (!signal.aborted) { setStatus(message(reason)); setBusy(false); }
    });
    return () => { controller.abort(); clearTimeout(timer); };
  });
  return <Dialog name="管理サーバーの再起動" close={props.close}>
    <p role="status">{status()}</p>
    <Show when={!busy()}><button onClick={() => props.close()}>状態画面を閉じる</button></Show>
  </Dialog>;
}
