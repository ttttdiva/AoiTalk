import { showModal } from '../../shell/layers';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createSignal, untrack, For, onSettled, Show, type Component } from 'solid-js';
import { api, ApiError, message, sessionSignal, type ScreenProps } from '../../platform';
import { clipHistory, clipProgress, issueTicket, pendingTicket, reconcile, rememberTicket, stage, statuses, submitClip,
  type ClipInput, type Job, type Ticket } from './clip';
import { formatTime, label, type Doc } from './model';
import { Glyph, type OpenPage } from './navigation';
import s from './docs.module.css';
import css from './clip.module.css';

interface Intake {
  labels: { tab: string };
  probeIntake: (signal: AbortSignal) => Promise<{ needs_review?: number } | null>;
  sendIntake: (source: string, files: File[], signal: AbortSignal) => Promise<unknown[]>;
  IntakeResults: Component<{ records: unknown[]; leave: () => boolean }>;
  IntakeLedger: Component<{ online: boolean; leave: () => boolean; onCounts?: (counts: { needs_review?: number }) => void }>;
}

// Some distributions do not ship this module. The dialog then saves to Docs only.
const intake = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined :
  Object.values(import.meta.glob<Intake>('../personal/clip-intake/PersonalIntakeSection.tsx', { eager: true }))[0];
const Ledger = intake?.IntakeLedger;
const Results = intake?.IntakeResults;
export { Results as IntakeResults };

export function ClipPanel(props: {
  actor: string;
  screen: ScreenProps;
  target: Doc | null;
  close: () => void | boolean;
  open: OpenPage;
}) {
  const [source, setSource] = createSignal('');
  const [files, setFiles] = createSignal<File[]>([]);
  const [detailed, setDetailed] = createSignal(false);
  const [high, setHigh] = createSignal(false);
  const [skipImages, setSkipImages] = createSignal(false);
  const [research, setResearch] = createSignal(false);
  const [chosen, setChosen] = createSignal<'intake' | 'node' | 'auto' | null>(null);
  const [routing, setRouting] = createSignal<'off' | 'checking' | 'on' | 'error'>('off');
  const [review, setReview] = createSignal(0);
  const [unresolved, setUnresolved] = createSignal<Ticket | null>(null);
  const [notice, setNotice] = createSignal('');
  const [error, setError] = createSignal('');
  const [jobs, setJobs] = createSignal<Job[]>([]);
  const [view, setView] = createSignal<'new' | 'history' | 'ledger'>('new');
  const [loaded, setLoaded] = createSignal(false);
  const [busy, setBusy] = createSignal(false);
  let panel!: HTMLDialogElement;
  let picker!: HTMLInputElement;
  let lock = false;
  const lifetime = new AbortController();
  const signal = AbortSignal.any([lifetime.signal, sessionSignal()]);
  const dirty = () => !!source() || files().length > 0;
  const routable = () => routing() === 'on' || routing() === 'error';
  const destination = () => {
    if (routable()) return 'intake';
    const choice = chosen();
    if (choice === 'auto' || (choice === 'node' && props.target)) return choice;
    return props.target ? 'node' : 'auto';
  };
  let probing: Promise<boolean> | undefined;

  // The server decides whether automatic routing exists for this user; "not offered" leaves the dialog as it was.
  const eligible = () => !!intake && props.screen.capabilities?.profile === 'personal';
  function probe(allowed: boolean): Promise<boolean> {
    if (!intake || !allowed) return Promise.resolve(false);
    if (probing) return probing;
    setRouting('checking');
    probing = intake.probeIntake(signal).then((counts) => {
      if (signal.aborted) return false;
      setRouting(counts ? 'on' : 'off');
      setReview(counts?.needs_review ?? 0);
      return !!counts;
    }, (reason: unknown) => {
      probing = undefined;
      if (!signal.aborted) setRouting('error');
      throw reason;
    });
    return probing;
  }
  function allowClose() {
    if (lock || (dirty() && !window.confirm('この画面の入力を破棄しますか？ 受付確認用の操作IDは残ります。'))) return false;
    return true;
  }
  const routed = () => props.screen.route.section==='clip';
  function close() {
    if (!routed() && !allowClose()) return false;
    return props.close() !== false;
  }

  onSettled(() => {
    showModal(panel);
    try {
      const previous = pendingTicket(props.actor);
      if (previous) { setUnresolved(previous); setView('history'); }
    } catch { setError('照合情報を取得できません。'); }
    probe(eligible()).catch(() => { /* Shown beside the destination, with a way to try again. */ });
    const unregister = props.screen.registerGuard(untrack(routed) ? allowClose : close);
    function beforeUnload(event: BeforeUnloadEvent) {
      if (lock || dirty()) event.preventDefault();
    }
    window.addEventListener('beforeunload', beforeUnload);
    return () => {
      lifetime.abort();
      unregister();
      window.removeEventListener('beforeunload', beforeUnload);
      panel.close();
    };
  });

  async function run(work: () => Promise<void>) {
    if (lock || signal.aborted || !props.screen.online) return;
    lock = true;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await work();
    } catch (reason) {
      if (!signal.aborted) {
        const missing = reason instanceof ApiError && reason.status === 404;
        setError(missing ? '受付が見つからないか、現在は権限がありません。' : message(reason));
      }
    } finally {
      lock = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  function track(job: Job) {
    setJobs((previous) => [job, ...previous.filter((item) => item.id !== job.id)]);
    setLoaded(true);
    setView('history');
  }

  function clearInput() {
    setSource('');
    setFiles([]);
    if (picker) picker.value = '';
  }

  function acknowledge(actor: string, job: Job) {
    rememberTicket(actor, null);
    setUnresolved(null);
    setSource('');
    setFiles([]);
    setResearch(false);
    if (picker) picker.value = '';
    track(job);
    setNotice('取り込みの受付を確認しました。');
  }

  function addFiles(next: File[]) {
    if (files().length + next.length > 32) { setError('ファイルは合わせて32件までです。'); return; }
    setFiles((old) => [...old, ...next]);
    setError('');
  }

  function submit() {
    if (unresolved()) { setView('history'); return; }
    const raw = source();
    const attachments = files();
    const actor = props.actor;
    const choice = chosen();
    const node = props.target;
    const allowed = eligible();
    const options = {
      skip_image_recognition: skipImages(), enable_external_research: research(),
      detail_level: detailed() ? 'detailed' : 'brief', quality: high() ? 'high' : 'auto',
    } as const;
    void run(async () => {
      if (!raw.trim() && !attachments.length) throw new ApiError(400, '文章、URL、ファイルのいずれかを指定してください。');
      if (Array.from(raw).length > 100_000) throw new ApiError(400, '本文は100,000文字までです。');
      const session = await api<{ authenticated: boolean; user: { id: string } }>('/api/v2/session', { signal });
      if (!session.authenticated || session.user?.id !== actor) throw new ApiError(403, 'ログイン状態を確認してください。');
      if (await probe(allowed)) {
        // The server keeps originals by their hash, so sending the same input again is safe and needs no ticket.
        const received = await intake!.sendIntake(raw, attachments, signal);
        signal.throwIfAborted();
        clearInput();
        setView('ledger');
        setNotice(received.length + '件を受け付けました。');
        return;
      }
      if (!crypto.subtle || !crypto.randomUUID) throw new ApiError(400, '安全な接続で開いてください。');
      const target = choice !== 'auto' ? node : null;
      const previous = pendingTicket(actor);
      if (previous) { setUnresolved(previous); setView('history'); return; }
      const uploads = await stage(attachments, signal);
      const ticket = await issueTicket(raw, uploads, target?.id ?? null, target?.project_id ?? null);
      signal.throwIfAborted();
      const request: ClipInput = {
        source: raw, target_node_id: ticket.target, upload_ids: uploads,
        ...options,
      };
      rememberTicket(actor, ticket);
      setUnresolved(ticket);
      setView('history');
      acknowledge(actor, await submitClip(actor, request, ticket, signal));
    });
  }

  function list() {
    const actor = props.actor;
    setView('history');
    void run(async () => {
      setJobs(await clipHistory(actor, signal));
      setLoaded(true);
    });
  }

  return <dialog ref={panel} class={view() === 'ledger' ? s.dialog + ' ' + css.wide : s.dialog} aria-labelledby="docs-clip-heading"
    onCancel={(event) => { event.preventDefault(); close(); }}>
    <header class={s.dialogHeader}>
      <h2 id="docs-clip-heading">クリップ取り込み</h2>
      <button class="icon" aria-label="閉じる" disabled={busy()} onClick={close}><Glyph name="close" /></button>
    </header>
    <div class={css.tabs}>
      <button aria-pressed={view() === 'new' ? 'true' : 'false'} disabled={busy()} onClick={() => setView('new')}>新規</button>
      <button aria-pressed={view() === 'history' ? 'true' : 'false'} disabled={!props.screen.online || busy()} onClick={list}>取り込み履歴</button>
      <Show when={routing() === 'on'}>
        <button aria-pressed={view() === 'ledger' ? 'true' : 'false'} disabled={!props.screen.online || busy()}
          onClick={() => { setError(''); setNotice(''); setView('ledger'); }}>
          {intake?.labels.tab}
          <Show when={review()}>{total => <span class={css.badge}>要確認 {total()}</span>}</Show>
        </button>
      </Show>
    </div>
    <Show when={!props.screen.online}><p role="alert">オフラインです。</p></Show>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={notice() || busy()}><p role="status">{busy() ? '確認中…' : notice()}</p></Show>
    <Show when={unresolved()}>{(ticket) =>
      <div class={css.pending}>
        <p>受付確認中の操作ID</p>
        <code>{ticket().key}</code>
        <div class={s.inline}>
          <button class="outline" disabled={busy() || !props.screen.online}
            onClick={() => void run(async () => acknowledge(props.actor, await reconcile(props.actor, ticket(), signal)))}>受付を照合</button>
          <button disabled={busy()} onClick={() => {
            if (!window.confirm('このタブの照合情報を消しますか？ サーバーの処理は継続する場合があります。')) return;
            rememberTicket(props.actor, null);
            setUnresolved(null);
          }}>照合を終了</button>
        </div>
      </div>
    }</Show>
    <Show when={view() === 'new'}>
      <form onDragOver={(event) => { if (event.dataTransfer?.types.includes('Files')) event.preventDefault(); }}
        onDrop={(event) => {
          const dropped = Array.from(event.dataTransfer?.files ?? []);
          if (!dropped.length) return;
          event.preventDefault();
          if (!busy() && !unresolved()) addFiles(dropped);
        }}
        onSubmit={(event) => { event.preventDefault(); submit(); }} onKeyDown={(event) => {
        if (!event.isComposing && event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
          event.preventDefault();
          submit();
        }
      }}>
        <fieldset class={[s.inputs, s.form]} disabled={busy() || !!unresolved()}>
          <label>取り込むURLまたは文章
            <textarea autofocus name="source" rows={6} value={source()} onInput={(event) => setSource(event.currentTarget.value)}
              onPaste={(event) => {
                const pasted = Array.from(event.clipboardData?.files ?? []);
                if (pasted.length) { event.preventDefault(); addFiles(pasted); }
              }} />
          </label>
          <Show when={!routable()} fallback={<span>保存先　自動振り分け</span>}>
            <Show when={props.target} fallback={<span>保存先　自動判定</span>}>
              <label>保存先
                <select name="target" value={destination()}
                  onChange={(event) => setChosen(event.currentTarget.value as 'intake' | 'node' | 'auto')}>
                  <Show when={props.target}>{(node) => <option value="node">{label(node())} の下</option>}</Show>
                  <option value="auto">自動判定</option>
                </select>
              </label>
            </Show>
          </Show>
          <Show when={routing() === 'error'}>
            <div class={s.inline}>
              <span role="alert">自動振り分けの状態を確認できません。</span>
              <button type="button" class="outline" onClick={() => { probe(eligible()).catch(() => {}); }}>再確認</button>
            </div>
          </Show>
          <label>ファイルを追加
            <input ref={picker} type="file" name="files" multiple onChange={(event) => {
              addFiles(Array.from(event.currentTarget.files ?? []));
              event.currentTarget.value = '';
            }} />
          </label>
          <For each={files()}>{(file, index) => <div class={s.inline}>
            <span>{file.name}</span><button type="button" onClick={() => {
              const n = index();
              setFiles((old) => old.filter((_, i) => i !== n));
            }}>外す</button>
          </div>}</For>
          <Show when={destination() !== 'intake'}>
            <label class={s.check}><input type="checkbox" checked={detailed()} onChange={(event) => setDetailed(event.currentTarget.checked)} />詳しく整理する</label>
            <label class={s.check}><input type="checkbox" checked={high()} onChange={(event) => setHigh(event.currentTarget.checked)} />高精度で取り込む</label>
            <label class={s.check}><input type="checkbox" checked={skipImages()} onChange={(event) => setSkipImages(event.currentTarget.checked)} />添付画像をモデルに送信しない</label>
            <label class={s.check}><input type="checkbox" checked={research()} onChange={(event) => setResearch(event.currentTarget.checked)} />外部検索による追加調査を許可する</label>
          </Show>
          <div class={s.submit}>
            <button type="submit" aria-keyshortcuts="Control+Enter Meta+Enter" class="primary" disabled={!props.screen.online}>取り込む</button>
          </div>
        </fieldset>
      </form>
    </Show>
    <Show when={Ledger && view() === 'ledger'}>
      {Ledger && <Ledger online={props.screen.online} leave={close}
        onCounts={(counts) => setReview(counts.needs_review ?? 0)} />}
    </Show>
    <Show when={view() === 'history' && loaded()}>
      <div class={s.inline}>
        <span class="muted">直近の取り込み</span>
        <RefreshOnReturn blocked={busy() || !props.screen.online} run={list} />
      </div>
      <ol class={css.jobs}>
        <For each={jobs()} fallback={<li>取り込み履歴はありません。</li>}>{(job) => <li>
          <div class={s.inline}>
            <strong>{statuses[job.status]}</strong><time>{formatTime(job.created)}</time>
            <Show when={job.status === 'queued' || job.status === 'running'}>
              <button class="outline" disabled={busy() || !props.screen.online}
                onClick={() => void run(async () => track(await clipProgress(props.actor, job.id, signal)))}>進捗を更新</button>
            </Show>
          </div>
          <Show when={job.error}><p role="alert">{job.error}</p></Show>
          <Show when={Results && job.routed.length}>
            {Results && <Results records={job.routed} leave={close} />}
          </Show>
          <Show when={job.destination && !(Results && job.routed.length)}>
            <button class={css.result} disabled={busy()} onClick={() => { if (close()) props.open(job.destination); }}>
              {job.title || '保存先を開く'}
            </button>
          </Show>
          <small>受付ID　{job.id}</small>
        </li>}</For>
      </ol>
    </Show>
  </dialog>;
}
