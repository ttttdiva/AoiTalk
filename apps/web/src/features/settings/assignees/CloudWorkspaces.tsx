import { createSignal, For, Show } from 'solid-js';
import { api, json } from '../../../platform';
import { action, createLiveRefresh, createQuery } from '../../operations/async';
import { date, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { Confirm, Facts, Field, Labeled, Select, Toggle } from '../../operations/parts';
import { ActionState, ReadState } from '../../operations/shared';

const url = '/api/resources/workspaces';
type Command = Schema['WorkspaceCommand'];
const labels: Record<string, string> = {
  done: '完了', running: '実行中', disconnected: '切断', deleted: '削除済み', interrupted: '中断',
  off: '未登録', execution_failed: '実行エラー', authentication: '認証エラー', stale: '状態が変わりました',
  unavailable: '接続できません', budget: '上限に到達', operation_failed: '操作失敗', rate_limit: '利用制限中',
  list: '一覧', read: '読込', write: '書込', search: '検索', artifact: '成果物保存', exec: 'コード実行',
  publish: '公開', download: '取得', delete: '削除', destroy: '作業場削除', connect: '接続',
};
const label = (s: string) => labels[s] ?? s;

export function CloudWorkspaces() {
  const [open, setOpen] = createSignal(false);
  const data = createQuery<Schema['WorkspaceOverview']>(() => open() ? url : undefined, undefined, false);
  const work = action();
  const [id, setId] = createSignal('');
  const [repo, setRepo] = createSignal('');
  const [path, setPath] = createSignal('');
  const [code, setCode] = createSignal(false);
  const [pending, setPending] = createSignal<{ text: string; body: Command }>();
  const chosen = () => data.data()?.rows.find(r => r.card === id());
  createLiveRefresh(() => !!chosen()?.seq && !pending() && !work.busy(), () => { if (!data.busy()) void data.reload(); }, 8000);
  function choose(value: string) {
    const row = data.data()?.rows.find(r => r.card === value);
    setId(value); setRepo(row?.repository ?? ''); setPath(''); setPending(undefined);
    setCode(!!row?.code_requested && !!data.data()?.monthly); work.clear();
  }
  function submit(body: Command) {
    setPending(undefined);
    void work.run(async () => {
      try { return await api<{ data?: string }>(url, json('POST', body)); }
      finally { await data.reload(); }
    }, value => {
      if (body.action === 'delete') setPath('');
      if (body.action !== 'download' || !value.data) return;
      const bytes = Uint8Array.from(atob(value.data), c => c.charCodeAt(0));
      const link = document.createElement('a');
      link.download = body.sha256 + '.bin';
      link.href = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
      link.click(); setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    });
  }
  function send(action: Command['action'], hash?: string) {
    const row = chosen();
    if (!row || work.busy()) return;
    const body: Command = { action, card: row.card, seq: row.seq ?? 0, code: action === 'connect' && code() };
    if (action === 'connect') body.repository = repo().trim() || null;
    if (hash) body.sha256 = hash;
    if (action === 'delete') body.path = path().trim();
    if (action === 'delete' || action === 'destroy' || action === 'publish') {
      body.confirm = action === 'destroy' ? row.card : hash ?? body.path;
      const text = action === 'destroy' ? `「${row.title}」の作業場と非公開の成果物をすべて削除しますか？` :
        action === 'publish' ? `成果物 ${hash} をインターネットに公開しますか？` : `「${body.path}」を削除しますか？`;
      setPending({ text, body });
    } else submit(body);
  }
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>クラウド作業場 · Cloudflare Computer</summary>
    <ReadState busy={data.busy()} error={data.error()} retry={() => void data.reload()} present={!!data.data()} />
    <Show when={data.data()}>{d => <div class={css.form}>
      <Facts rows={[
        ['接続先', d().configured ? '設定済み' : '未設定'],
        ['今日の操作', d().configured ? `${d().calls} / ${d().daily} 回` : '停止中'],
        ['今月のコード実行', d().monthly ? `${d().code_calls} / ${d().monthly} 回` : '無効'],
      ]} />
      <Show when={d().rows.length} fallback={<p>割り当てられる仕事はありません。</p>}>
        <Field name="仕事"><Select label="仕事" value={id()} disabled={work.busy()} change={choose}
          options={[[ '', '仕事を選択' ], ...d().rows.map(r => [r.card, (r.actions.length ? '接続中 · ' : '') + r.title] as const)]} /></Field>
      </Show>
      <Show when={chosen()}>{row => <>
        <Facts rows={[
          ['状態', (row().actions.length ? '接続中 · ' : '') + label(row().state ?? 'off')],
          ['利用可能', row().actions.length ? 'ファイル・Git・非公開保存' + (row().actions.includes('clone') ? '・取得' : '') + (row().actions.includes('exec') ? '・隔離JavaScript（読取専用）' : '') : ''],
          ['使用容量', row().seq ? `${row().storage ?? 0} B` : ''],
        ]} />
        <Show when={d().configured}>
          <Labeled name="取得を許可するGitHubリポジトリ（任意）"><input value={repo()} onInput={e => setRepo(e.currentTarget.value)} placeholder="https://github.com/owner/repo.git" /></Labeled>
          <Show when={d().monthly}><Field name="隔離JavaScript（有料枠）"><Toggle label="コード実行を許可" on={code()} change={setCode} /></Field></Show>
          <div class={css.li}><button type="button" class={css.btn} disabled={work.busy()} onClick={() => send('connect')}>{row().seq ? '再接続して割り当て' : '登録して割り当て'}</button>
            <Show when={row().actions.length}><button type="button" class={css.btn} disabled={work.busy()} onClick={() => send('disconnect')}>切断</button></Show></div>
          <For each={Object.entries(row().artifacts ?? {})}>{([hash, name]) => <div class={css.item}>
            <b>{name}</b><small style={{'overflow-wrap': 'anywhere'}}>{hash}</small>
            <button type="button" class={css.btn} disabled={work.busy()} onClick={() => send('download', hash)}>保存</button>
            <Show when={row().published?.[hash]} fallback={<Show when={row().publish}><button type="button" class={css.btn} disabled={work.busy()} onClick={() => send('publish', hash)}>公開…</button></Show>}>{link => <a href={link()} rel="noreferrer" target="_blank">公開先</a>}</Show>
          </div>}</For>
          <Show when={row().seq && row().state !== 'deleted'}><details><summary>削除</summary>
            <Labeled name="削除するファイル"><input value={path()} onInput={e => setPath(e.currentTarget.value)} placeholder="作業場内の相対パス" /></Labeled>
            <button type="button" class={css.btn} disabled={work.busy() || !path().trim()} onClick={() => send('delete')}>ファイルを削除…</button>
            <button type="button" class={[css.btn, css.dn]} disabled={work.busy()} onClick={() => send('destroy')}>作業場を削除…</button>
          </details></Show>
        </Show>
        <Show when={pending()}>{p => <Confirm text={p().text} yes={label(p().body.action)} cancel={() => setPending(undefined)} run={() => submit(p().body)} busy={work.busy()} />}</Show>
        <ActionState state={work} />
        <For each={row().history?.slice(-5).reverse() ?? []}>{entry => <div class={css.li}>{date(entry.at)} · {label(entry.action)} · {label(entry.state)}</div>}</For>
      </>}</Show>
    </div>}</Show>
  </details>;
}
