import { createMemo, createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';
import { api, apiUrl, message, type ScreenProps } from '../../platform';
import { Read, dateTime } from '../../shell/Read';
import type { components } from '../../openapi';
import {
  clearKey, endpoint, pending, reconcile, submit, terminal, validateRun,
  type Artifact, type Declaration, type Run, type Scope,
} from './action';
import { RuntimeNode, type Control } from './RuntimeNode';
import styles from './apps.module.css';

const status: Record<Run['status'],string> = {
  unknown:'未確認', queued:'待機中', dispatching:'割り当て中', accepted:'受付済み',
  starting:'起動中', running:'実行中', stopping:'停止中', succeeded:'成功',
  failed:'失敗', cancelled:'キャンセル済み', blocked:'保留',
};

export function formatAvailabilityReason(reason?: string | null): { message: string; detail?: string } {
  const raw = reason?.trim() ?? '';
  if (!raw) return { message: '今は実行できません。' };
  if (/offline|オフライン|未接続|切断|unreachable|not connected|つながって/i.test(raw)) {
    return { message: '実行先のPCにつながっていません。' };
  }
  if (/runner権限|実行権限|許可されていません|ownerが.*一致しません/i.test(raw)) {
    return { message: 'このアプリを実行する権限がありません。' };
  }
  if (/Action execution (target|transport)|実行Target|\bTarget\b/i.test(raw)) {
    return { message: '実行先のPCが利用できません。' };
  }
  return { message: '今は実行できません。', detail: raw };
}

export default function Runtime(props: {screen:ScreenProps;appId:string;canRun:boolean}) {
  const scope = createMemo(() => ({
    app: props.appId, user: props.screen.user?.id ?? '', project: props.screen.route.sub || '',
  }));
  return (
    <Read<Declaration> path={endpoint(scope(),'/runtime')}>
      {declaration => (
        <Show when={declaration.app_id === scope().app && scope().user} fallback={<p role="alert">アプリの対象が一致しません。</p>}>
          <Actions scope={scope()} declaration={declaration} enabled={props.canRun && props.screen.online}
            screen={props.screen} />
        </Show>
      )}
    </Read>
  );
}

function Actions(props:{scope:Scope; declaration:Declaration; enabled:boolean; screen:ScreenProps}) {
  const [runs, setRuns] = createSignal(() => props.declaration.latest_runs
    .filter(r => r.app_id === props.scope.app && (r.project_id ?? '') === props.scope.project));
  const [held, setHeld] = createSignal<string[]>([]);
  const [unresolved, setUnresolved] = createSignal<{action:string;key:string}[]>([]);
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [selected, setSelected] = createSignal('');
  const [inspector, setInspector] = createSignal<'result'|'logs'|'files'>('result');
  const current = createMemo(() => runs().find(r => r.id === selected()) ?? runs()[0]);
  const controller = new AbortController();
  const signal = controller.signal;
  let active = false;

  function syncKeys() {
    setHeld((props.declaration.actions ?? []).filter(action => pending(props.scope,action.action_id)).map(a => a.action_id));
  }
  onSettled(() => {
    syncKeys();
    window.addEventListener('storage',syncKeys,{signal});
    const off = props.screen.registerGuard(() => !active);
    return () => { off(); controller.abort(); };
  });

  function observe(run:Run) {
    setRuns(list => [run,...list.filter(existing => existing.id !== run.id)]);
    setSelected(run.id);
    setInspector('result');
  }

  async function attempt(action: () => Promise<void>) {
    if (active || signal.aborted || !props.screen.online) return;
    active = true;
    setBusy(true);
    setError('');
    try { await action(); }
    catch (reason) { if (!signal.aborted) setError(message(reason)); }
    finally {
      active = false;
      if (!signal.aborted) { syncKeys(); setBusy(false); }
    }
  }

  async function refresh() {
    const scope = props.scope;
    const unmatched = [];
    setUnresolved([]);
    const items = await api<{runs:Run[]}>(endpoint(scope,'/runs',{limit:'30'}),{signal});
    const recent = items.runs.map(run => validateRun(scope,run));
    for (const action of props.declaration.actions ?? []) {
      const key = pending(scope,action.action_id);
      if (!key || recent.some(run => run.idempotency_key === key)) continue;
      const linked = await reconcile(scope,action.action_id,key,signal);
      if (linked) recent.push(linked);
      else unmatched.push({action:action.action_id,key});
    }
    if (!signal.aborted) { setRuns(recent); setUnresolved(unmatched); }
  }

  const hasActions = () => (props.declaration.actions?.length ?? 0) > 0;

  const controls: Control = {
    reason(id) {
      const action = props.declaration.actions?.find(a => a.action_id === id);
      if (!action?.available) {
        return action?.unavailable_reason
          ? formatAvailabilityReason(action.unavailable_reason).message
          : 'この操作は利用できません。';
      }
      if (!props.screen.online) return 'オフライン中は実行できません。';
      if (!props.enabled) return '実行権限がありません。';
      if (!props.declaration.availability.available) {
        return formatAvailabilityReason(props.declaration.availability.reason).message;
      }
      if (held().includes(action.action_id) || runs().some(run => run.action_id === id && !terminal(run))) {
        return '前回の実行を確認中です。';
      }
      return '';
    },
    start(id,input) {
      const action = props.declaration.actions?.find(a => a.action_id === id);
      if (!action || controls.reason(id) || active) return;
      const scope = props.scope;
      void attempt(async () => {
        setUnresolved([]);
        try {
          const run = await submit(scope,action,input,signal);
          if (!signal.aborted) observe(run);
        } catch (error) {
          const key = pending(scope,action.action_id);
          if (!key || signal.aborted) throw error;
          const run = await reconcile(scope,action.action_id,key,signal);
          if (signal.aborted) return;
          if (run) observe(run);
          else setUnresolved([{action:action.action_id,key}]);
        }
      });
    },
    title(id) { return props.declaration.actions?.find(a => a.action_id === id)?.label || '実行'; },
    busy,
    current,
    inspect(mode) {
      setInspector(mode);
      onSettled(() => document.getElementById('run-inspector')?.scrollIntoView({block:'start'}));
    },
  };

  async function stop(run:Run) {
    if (!props.enabled || terminal(run) || !window.confirm('選択した実行を停止しますか？')) return;
    const result = await api<{run:Run}>(endpoint(props.scope,'/runs/'+encodeURIComponent(run.id)+'/stop'),{method:'POST',signal});
    if (!signal.aborted) observe(validateRun(props.scope,result.run,run.action_id,run.idempotency_key));
  }

  return (
    <>
      <div class={styles.row}>
        <h3>配布版 {props.declaration.release.version}</h3>
        <span>{props.declaration.target?.display_name || props.declaration.target?.target_key}</span>
      </div>
      <Show
        when={hasActions()}
        fallback={<p class="muted">この版は、AoiTalkの画面からは実行できません。</p>}
      >
        <Show when={!props.declaration.availability.available}>
          {(() => {
            const info = () => formatAvailabilityReason(props.declaration.availability.reason);
            return (
              <p role="alert">
                {info().message}
                <Show when={info().detail}>
                  {detail => <small class={styles.alertDetail}>（{detail()}）</small>}
                </Show>
              </p>
            );
          })()}
        </Show>
        <Show when={props.declaration.ui?.root} fallback={<p class="muted">この配布版に操作画面はありません。</p>}>
          {node => <RuntimeNode node={node()} control={controls} />}
        </Show>
      </Show>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <For each={unresolved()}>
        {entry => <Show when={held().includes(entry.action)}>
          <p role="alert">「{controls.title(entry.action)}」の受付を確認できません。</p>
          <button class="outline" disabled={busy() || !props.enabled} onClick={() => {
            if (!window.confirm('重複の可能性があります。実行履歴を確認したうえで、再実行を可能にしますか？')) return;
            clearKey(props.scope,entry.action,entry.key);
            setUnresolved(list => list.filter(row => row !== entry));
            syncKeys();
          }}>再実行の保護を解除</button>
        </Show>}
      </For>
      <div class={styles.row}>
        <h3>実行履歴</h3>
        <button class="outline" disabled={busy() || !props.screen.online} onClick={() => {void attempt(refresh);}}>
          {busy() ? '処理中…' : '履歴を更新'}
        </button>
      </div>
      <For each={runs()} fallback={<p class="muted">実行履歴はありません。</p>}>
        {row => (
          <button class={styles.run} aria-current={current()?.id === row.id ? 'true' : undefined}
            onClick={() => { setSelected(row.id); setInspector('result'); }}>
            <strong>{controls.title(row.action_id)}</strong>
            <span>{status[row.status]}</span><span>{dateTime(row.created_at)}</span>
          </button>
        )}
      </For>
      <Show keyed when={current()}>
        {row => (
          <>
            <div id="run-inspector" class={styles.tabs}>
              <For each={['result','logs','files'] as const}>{mode => (
                <button aria-pressed={inspector() === mode ? 'true' : 'false'} onClick={() => setInspector(mode)}>
                  {{result:'結果',logs:'ログ',files:'出力ファイル'}[mode]}
                </button>
              )}</For>
              <Show when={!terminal(row) && row.status !== 'stopping' && props.enabled}>
                <button disabled={busy()} onClick={() => { void attempt(() => stop(row)); }}>停止</button>
              </Show>
            </div>
            <Switch>
              <Match when={inspector() === 'result'}>
                <pre>{row.result == null && !row.error ? status[row.status] : JSON.stringify(row.error ?? row.result,null,2)}</pre>
              </Match>
              <Match when={inspector() === 'logs'}>
                <Read<components['schemas']['AppRunLogsResponse']>
                  path={endpoint(props.scope,'/runs/'+encodeURIComponent(row.id)+'/logs')}>
                  {data => <pre>{data.run_id === row.id && (typeof data.logs === 'string' ? data.logs :
                    data.logs.data ?? data.logs.entries?.map(entry => entry.line).join('\n')) || 'ログはありません。'}</pre>}
                </Read>
              </Match>
              <Match when={inspector() === 'files'}>
                <Read<Artifact[]> path={endpoint(props.scope,'/runs/'+encodeURIComponent(row.id)+'/files')}>
                  {files => (
                    <For each={files.filter(file => file.run_id === row.id)} fallback={<p>出力ファイルはありません。</p>}>
                      {file => <a download={file.filename} href={download(props.scope,row.id,file.artifact_id)}>
                        {file.filename}（{file.size_bytes.toLocaleString('ja-JP')} B）
                      </a>}
                    </For>
                  )}
                </Read>
              </Match>
            </Switch>
          </>
        )}
      </Show>
    </>
  );
}

function download(scope:Scope,run:string,file:string) {
  return apiUrl(endpoint(scope,'/runs/'+encodeURIComponent(run)+'/files/'+encodeURIComponent(file)+'/download'));
}
