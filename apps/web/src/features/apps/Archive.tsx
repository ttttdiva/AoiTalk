import { createEffect, createMemo, createSignal, For, onCleanup, onSettled, Show, untrack } from 'solid-js';
import { Icon } from '../../Icon';
import { api, ApiError, json, message, request } from '../../platform';
import { showModal } from '../../shell/layers';
import s from './Archive.module.css';
import d from './AppDetail.module.css';

const fwRequest = '621c55e1-8027-40cd-bad4-83125f1dc103';
const macroPaths = ['data', 'src', 'templates', 'run.bat', 'Start-FWRequest.ps1'];
const categories = [
  ['credentials', '認証情報'], ['git', 'Git履歴'],
  ['dependencies', '依存・ビルド・キャッシュ'], ['runtime', 'ログ・実行データ'],
] as const;
export type ArchiveSettings = {
  includePaths: string[] | null;
  exclusions: Partial<Record<typeof categories[number][0], boolean>>;
  latestCommitOnly: boolean;
};
export type ArchiveProps = { appId: string; appName?: string; projectId?: string | undefined; online: boolean };
export type ArchiveProgress = { loaded: number; total: number; retrying: boolean };
const defaults: ArchiveSettings = { includePaths: null, exclusions: { credentials: true }, latestCommitOnly: false };

function read(key: string): ArchiveSettings {
  try {
    const value = JSON.parse(localStorage.getItem(key) ?? 'null');
    if (!value || typeof value.exclusions !== 'object' || !value.exclusions) return defaults;
    const paths = value.includePaths;
    if (paths !== null && (!Array.isArray(paths) || !paths.every(p => typeof p === 'string' && p.trim()))) return defaults;
    const exclusions: ArchiveSettings['exclusions'] = {};
    for (const [name] of categories) if (value.exclusions[name] === true) exclusions[name] = true;
    return { includePaths: paths, exclusions, latestCommitOnly: value.latestCommitOnly === true };
  } catch { return defaults; }
}

function isMacro(settings: ArchiveSettings) {
  const paths = settings.includePaths;
  return paths?.length === macroPaths.length && macroPaths.every(p => paths.some(q => p.toLowerCase() === q.toLowerCase()))
    && !settings.latestCommitOnly && !categories.some(([key]) => settings.exclusions[key]);
}

function filesPath(props: ArchiveProps, settings?: ArchiveSettings) {
  const query = new URLSearchParams();
  if (props.projectId) query.set('project_id', props.projectId);
  const base = '/api/apps/' + encodeURIComponent(props.appId) + '/files';
  if (!settings) {
    query.set('archive_current', 'true');
    return base + '?' + query;
  }
  if (settings.includePaths !== null) query.set('include_paths', JSON.stringify(settings.includePaths));
  if (props.appId.toLowerCase() === fwRequest && isMacro(settings)) query.set('fwrequest_runnable', 'true');
  if (settings.latestCommitOnly) query.set('latest_commit_only', 'true');
  for (const [key] of categories) if (settings.exclusions[key]) query.set('exclude_' + key, 'true');
  return base + '/archive' + (query.size ? '?' + query : '');
}

function formatBytes(bytes: number) {
  if (bytes >= 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
  if (bytes >= 1024) return Math.round(bytes / 1024) + ' KB';
  return bytes + ' B';
}

function formatElapsed(seconds: number) {
  if (seconds >= 60) {
    const mins = Math.floor(seconds / 60);
    const secs = seconds % 60;
    return `${mins}分${secs}秒`;
  }
  return `${seconds}秒`;
}

interface Entry { name: string; path: string; children: Map<string, Entry> }
function tree(files: { path: string }[]) {
  const roots = new Map<string, Entry>();
  for (const { path } of files) {
    let children = roots;
    let prefix = '';
    for (const name of path.split('/')) {
      prefix += (prefix ? '/' : '') + name;
      if (!children.has(name)) children.set(name, { name, path: prefix, children: new Map() });
      children = children.get(name)!.children;
    }
  }
  return roots;
}

type Selection = { paths: string[]; change: (paths: string[], changed: Entry) => void };
function Branch(props: Selection & { nodes: Map<string, Entry>; inherited: boolean }) {
  return <For each={Array.from(props.nodes.values())}>{node => {
    const [open, setOpen] = createSignal(false);
    const inside = (path: string) => path === node.path || path.startsWith(node.path + '/');
    const checked = () => props.inherited || props.paths.includes(node.path);
    const partial = () => !checked() && props.paths.some(inside);
    function toggle() {
      const next = props.paths.filter(path => !inside(path));
      if (!checked()) next.push(node.path);
      props.change(next, node);
    }
    // Removing a child from a selected folder makes the unaffected siblings explicit.
    function change(paths: string[], changed: Entry) {
      if (checked()) {
        paths = paths.filter(path => path !== node.path);
        for (const sibling of node.children.values()) if (sibling !== changed) paths.push(sibling.path);
      }
      props.change(paths, node);
    }
    return <div>
      <div class={s.entry}>
        <Show when={node.children.size} fallback={<span />}>
          <button type="button" aria-expanded={open() ? 'true' : 'false'} aria-label={node.path + (open() ? 'を折りたたむ' : 'を展開')}
            onClick={() => setOpen(!open())}><Icon name="chevron" /></button>
        </Show>
        <label><input type="checkbox" aria-label={node.path} checked={!!checked()} prop:indeterminate={partial()}
          onChange={toggle} />{node.name}</label>
      </div>
      <Show when={open()}>
        <div class={s.nested}><Branch nodes={node.children} inherited={!!checked()} paths={props.paths} change={change} /></div>
      </Show>
    </div>;
  }}</For>;
}

function Files(props: ArchiveProps & Selection) {
  const [nodes, setNodes] = createSignal<Map<string, Entry>>();
  const [error, setError] = createSignal('');
  const controller = new AbortController();
  onCleanup(() => controller.abort());
  async function load() {
    setError('');
    try {
      const result = await api<{ files: { path: string }[] }>(filesPath(props), { signal: controller.signal });
      setNodes(tree(result.files));
    } catch (e) { if (!controller.signal.aborted) setError(message(e)); }
  }
  onSettled(() => { void load(); });
  return <div class={s.files}>
    <Show when={error()}><p role="alert">{error()} <button type="button" class="outline" onClick={load}>再試行</button></p></Show>
    <Show when={nodes()} keyed fallback={!error() && <p role="status">ファイルを読み込み中…</p>}>{roots =>
      <Show when={roots.size} fallback={<p>選択できるファイルがありません。</p>}>
        <Branch nodes={roots} inherited={false} paths={props.paths} change={props.change} />
      </Show>
    }</Show>
  </div>;
}

export function ArchiveEditorDialog(props: ArchiveProps & { current: ArchiveSettings; cancel: () => void; save: (settings: ArchiveSettings) => void }) {
  let dialog!: HTMLDialogElement;
  const [draft, setDraft] = createSignal(untrack(() => props.current));
  const macro = () => props.appId.toLowerCase() === fwRequest && isMacro(draft());
  const [custom, setCustom] = createSignal(untrack(() => !macro() && draft().includePaths !== null));
  const [error, setError] = createSignal('');
  onSettled(() => {
    showModal(dialog);
    return () => dialog.close();
  });
  function choose(mode: 'all' | 'custom' | 'macro') {
    setCustom(mode === 'custom');
    if (mode === 'macro') setDraft({ includePaths: macroPaths, exclusions: {}, latestCommitOnly: false });
    else setDraft({ ...(macro() ? defaults : draft()), includePaths: mode === 'all' ? null : [] });
  }
  function save() {
    try { props.save(draft()); }
    catch { setError('設定を保存できません。'); }
  }
  return <dialog ref={dialog} class={s.dialog} aria-label="ダウンロード設定" onCancel={e => { e.preventDefault(); props.cancel(); }}>
    <h2>ダウンロード設定<Show when={props.appName}><span> ／ {props.appName}</span></Show></h2>
    <div class={s.body}>
      <fieldset><legend>ダウンロード範囲</legend>
        <div class={s.choices}>
          <Show when={props.appId.toLowerCase() === fwRequest}>
            <label><input type="radio" name="scope" checked={!custom() && macro()} onChange={() => choose('macro')} />マクロ本体のみ</label>
          </Show>
          <label><input type="radio" name="scope" checked={draft().includePaths === null} onChange={() => choose('all')} />すべての階層</label>
          <label><input type="radio" name="scope" checked={custom()} onChange={() => choose('custom')} />個別に選択</label>
        </div>
      </fieldset>
      <Show when={custom()}>
        <Files {...props} paths={draft().includePaths ?? []} change={includePaths => setDraft({ ...draft(), includePaths })} />
        <p class={s.scope}>{draft().includePaths?.join('、') || '未選択'}</p>
      </Show>
      <Show when={custom() || !macro()}>
        <fieldset><legend>除外する項目</legend>
          <div class={s.filters}>
            <For each={categories}>{([key, label]) =>
              <label><input type="checkbox" checked={!!draft().exclusions[key] || (draft().latestCommitOnly && (key === 'credentials' || key === 'git'))}
                disabled={draft().latestCommitOnly && (key === 'credentials' || key === 'git')}
                onChange={e => setDraft({ ...draft(), exclusions: { ...draft().exclusions, [key]: e.currentTarget.checked } })} />{label}</label>
            }</For>
          </div>
        </fieldset>
        <label><input type="checkbox" checked={draft().latestCommitOnly}
          onChange={e => setDraft({ ...draft(), latestCommitOnly: e.currentTarget.checked })} />最新コミットの差分のみ</label>
      </Show>
    </div>
    <footer>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <button type="button" class="outline" onClick={() => props.cancel()}>キャンセル</button>
      <button type="button" class="primary" disabled={draft().includePaths?.length === 0} onClick={save}>設定を保存</button>
    </footer>
  </dialog>;
}

export function useArchiveDownload(getProps: () => ArchiveProps) {
  const storageKey = createMemo(() => {
    const p = getProps();
    return 'aoitalk-app-archive-download:' + (p.projectId || 'global') + ':' + p.appId;
  });
  const [savedTick, setSavedTick] = createSignal(0);
  const [editing, setEditing] = createSignal(false);
  const [busy, setBusy] = createSignal(false);
  const [progress, setProgress] = createSignal<ArchiveProgress>();
  const [elapsedSec, setElapsedSec] = createSignal(0);
  const [error, setError] = createSignal('');
  let lifetime = new AbortController();
  let activeAbort: AbortController | undefined;
  let elapsedTimer: ReturnType<typeof setInterval> | undefined;

  function stopTimer() {
    if (elapsedTimer !== undefined) {
      clearInterval(elapsedTimer);
      elapsedTimer = undefined;
    }
  }

  createEffect(storageKey, () => {
    activeAbort?.abort();
    activeAbort = undefined;
    stopTimer();
    lifetime.abort();
    lifetime = new AbortController();
    setEditing(false);
    setBusy(false);
    setProgress(undefined);
    setElapsedSec(0);
    setError('');
  });
  onCleanup(() => {
    activeAbort?.abort();
    stopTimer();
    lifetime.abort();
  });

  const settings = createMemo(() => {
    savedTick();
    return read(storageKey());
  });

  const scope = createMemo(() => {
    const p = getProps();
    const value = settings();
    const paths = value.includePaths;
    const label = !paths ? 'すべての階層' : !paths.length ? '選択なし' :
      p.appId.toLowerCase() === fwRequest && isMacro(value) ? 'マクロ本体のみ' : paths.join('、');
    const excluded = categories.filter(([name]) => value.exclusions[name] ||
      (value.latestCommitOnly && (name === 'credentials' || name === 'git'))).map(([, name]) => name);
    return [value.latestCommitOnly && '最新コミットの差分', label, excluded.length && excluded.join('・') + 'を除外'].filter(Boolean).join(' ／ ');
  });

  const disabled = createMemo(() => busy() || !getProps().online || settings().includePaths?.length === 0);

  function save(next: ArchiveSettings) {
    localStorage.setItem(storageKey(), JSON.stringify(next));
    setSavedTick(v => v + 1);
    setError('');
    setEditing(false);
  }

  function cancel() {
    activeAbort?.abort();
    activeAbort = undefined;
    stopTimer();
    setProgress(undefined);
    setElapsedSec(0);
    setBusy(false);
  }

  async function download() {
    const p = getProps();
    const key = storageKey();
    const currentSettings = settings();
    if (busy() || !p.online || currentSettings.includePaths?.length === 0) return;
    const path = filesPath(p, currentSettings);
    const controller = new AbortController();
    activeAbort = controller;
    const onLifetimeAbort = () => controller.abort();
    lifetime.signal.addEventListener('abort', onLifetimeAbort, { once: true });
    const signal = controller.signal;
    setBusy(true);
    setProgress(undefined);
    setElapsedSec(0);
    setError('');
    const startedAt = Date.now();
    stopTimer();
    elapsedTimer = setInterval(() => {
      setElapsedSec(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)));
    }, 1000);
    // Build the ZIP first, then fetch it in ranges. The managed-network
    // route can cut one large response after a few hundred KB; a failed
    // range is retried smaller instead of losing the whole transfer.
    const [endpoint, search = ''] = path.split('?');
    const query = new URLSearchParams(search);
    const body: Record<string, unknown> = {};
    for (const [name, value] of query) body[name] = name === 'include_paths' ? JSON.parse(value) : name === 'project_id' ? value : value === 'true';
    let ticket = '';
    try {
      const prepared = await request(endpoint!, { ...json('POST', { ...body, prepare_only: true }), timeoutMs: 0, signal })
        .then(async response => { try { return await response.json(); } catch { return {}; } }) as { ticket?: unknown; filename?: unknown; size?: unknown };
      ticket = typeof prepared.ticket === 'string' ? prepared.ticket : '';
      const size = typeof prepared.size === 'number' ? prepared.size : 0;
      if (!ticket || !size) {
        setError('ZIPファイルを取得できませんでした。');
        return;
      }
      setProgress({ loaded: 0, total: size, retrying: false });
      const parts: ArrayBuffer[] = [];
      let offset = 0;
      let chunk = 8 * 1024 * 1024;
      let failures = 0;
      while (offset < size) {
        const end = Math.min(size, offset + chunk) - 1;
        try {
          const response = await request(endpoint! + '/' + encodeURIComponent(ticket), {
            headers: { Range: 'bytes=' + offset + '-' + end },
            timeoutMs: 0, signal,
          });
          const part = await response.arrayBuffer();
          if (part.byteLength !== end - offset + 1) throw new Error('short range');
          parts.push(part);
          offset += part.byteLength;
          failures = 0;
          chunk = Math.min(8 * 1024 * 1024, chunk * 2);
          setProgress({ loaded: offset, total: size, retrying: false });
        } catch {
          signal.throwIfAborted();
          if (++failures > 16) {
            throw new ApiError(502, 'ダウンロードが中断されました。');
          }
          setProgress({ loaded: offset, total: size, retrying: true });
          chunk = Math.max(256 * 1024, Math.floor(chunk / 2));
          await new Promise(resolve => setTimeout(resolve, 400 * failures));
        }
      }
      if (signal.aborted || key !== storageKey()) return;
      const archive = new Blob(parts, { type: 'application/zip' });
      const url = URL.createObjectURL(archive);
      const link = document.createElement('a');
      try {
        link.download = (typeof prepared.filename === 'string' && prepared.filename) || (p.appName || 'app') + '.zip';
        link.href = url;
        link.hidden = true;
        document.body.append(link);
        link.click();
      } finally {
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
      }
    } catch (e) {
      if (!signal.aborted) setError(message(e));
    } finally {
      lifetime.signal.removeEventListener('abort', onLifetimeAbort);
      if (activeAbort === controller) activeAbort = undefined;
      stopTimer();
      if (ticket) void request(endpoint! + '/' + encodeURIComponent(ticket), { method: 'DELETE', timeoutMs: 0 }).catch(() => {});
      setProgress(undefined);
      setElapsedSec(0);
      setBusy(false);
    }
  }

  return {
    settings,
    scope,
    editing,
    openSettings: () => setEditing(true),
    closeSettings: () => setEditing(false),
    save,
    busy,
    progress,
    elapsedSec,
    error,
    disabled,
    download,
    cancel,
  };
}

function ArchiveProgressView(props: {
  controller: ReturnType<typeof useArchiveDownload>;
}) {
  const pct = () => {
    const p = props.controller.progress();
    if (!p || !p.total) return 0;
    return Math.min(100, Math.round((p.loaded / p.total) * 100));
  };
  const statusText = () => {
    const p = props.controller.progress();
    if (p?.retrying) return `中断から再開中… ${pct()}%`;
    if (p) return `ZIPをダウンロード中… ${pct()}% (${formatBytes(p.loaded)} / ${formatBytes(p.total)})`;
    return 'ZIPを準備中…';
  };
  return (
    <Show when={props.controller.busy()}>
      <div class={d.archiveProgress}>
        <span role="status">{statusText()}</span>
        <span class="muted" aria-hidden="true">{formatElapsed(props.controller.elapsedSec())}</span>
        <Show when={props.controller.progress()}>
          <div class={d.archiveProgressBar} aria-hidden="true">
            <div class={d.archiveProgressFill} style={{ width: `${pct()}%` }} />
          </div>
        </Show>
        <button type="button" class="outline" onClick={() => props.controller.cancel()}>やめる</button>
      </div>
    </Show>
  );
}

export function ArchiveStatus(props: {
  controller: ReturnType<typeof useArchiveDownload>;
  appProps: ArchiveProps;
}) {
  const showBar = () => props.controller.busy() || !!props.controller.error();
  return <>
    <Show when={showBar()}>
      <div class={d.archiveStatus}>
        <ArchiveProgressView controller={props.controller} />
        <Show when={props.controller.error()}>
          <span role="alert">{props.controller.error()}</span>
        </Show>
      </div>
    </Show>
    <Show when={props.controller.editing()}>
      <ArchiveEditorDialog
        {...props.appProps}
        current={props.controller.settings()}
        cancel={props.controller.closeSettings}
        save={props.controller.save}
      />
    </Show>
  </>;
}

export function Archive(props: ArchiveProps) {
  const ctrl = useArchiveDownload(() => props);
  return <div class={s.archive} role="group" aria-label={(props.appName || 'アプリ') + 'のダウンロード'}>
    <button type="button" class="primary" disabled={ctrl.disabled()}
      onClick={() => void ctrl.download()}>{ctrl.busy() ? 'ダウンロード中…' : 'ZIPをダウンロード'}</button>
    <button type="button" class="outline" aria-haspopup="dialog" disabled={ctrl.busy() || !props.online}
      onClick={ctrl.openSettings}><Icon name="settings" />ダウンロード設定</button>
    <span class={s.scope} title={ctrl.scope()}>{ctrl.scope()}</span>
    <ArchiveProgressView controller={ctrl} />
    <Show when={ctrl.error()}><p role="alert">{ctrl.error()}</p></Show>
    <Show when={ctrl.editing()}>
      <ArchiveEditorDialog {...props} current={ctrl.settings()} cancel={ctrl.closeSettings} save={ctrl.save} />
    </Show>
  </div>;
}
