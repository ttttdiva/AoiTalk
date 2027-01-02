import { createSignal, For, Show } from 'solid-js';
import { api, ApiError, json, message } from '../../../platform';
import { path, segment } from '../conversation';
import type { ToolContext, ToolDialog } from '../tools';
import style from '../chat.module.css';

export interface Branch { id: string; chatId: string; name: string; parentMessageId: string | null; createdAt: string }
type Removed = { ok: boolean; activeBranchId: string; branches: Branch[] };

/** 分岐（Vellium BranchManager）。AoiTalk の分岐は同じフォーク族の会話で、名前は会話の題名。 */
export function createBranchDialog(host: ToolContext): ToolDialog {
  const [branches, setBranches] = createSignal<Branch[]>([]);
  const [editing, setEditing] = createSignal<string>();
  const [draft, setDraft] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const [failure, setFailure] = createSignal('');
  let name = '';
  let list!: HTMLUListElement;

  const branchPath = (id: string) => path(host.id()) + '/branches/' + segment(id);
  const label = (row: Branch) => row.name || '無題の分岐';
  const focusRow = (id: string) => requestAnimationFrame(() =>
    [...list?.querySelectorAll<HTMLButtonElement>('[data-rename]') ?? []].find(button => button.dataset.rename === id)?.focus());

  async function run(command: () => Promise<void>) {
    if (busy()) return;
    setBusy(true);
    setFailure('');
    try { await command(); }
    catch (reason) { setFailure(message(reason)); }
    finally { setBusy(false); }
  }
  function begin(row: Branch) {
    name = row.name;
    setDraft(row.name);
    setEditing(row.id);
  }
  function cancel(id: string) {
    setEditing(undefined);
    focusRow(id);
  }
  function rename(row: Branch) {
    const next = name.replace(/\s+/g, ' ').trim();
    if (!next) return;
    void run(async () => {
      const saved = await api<Branch>(branchPath(row.id), json('PATCH', { name: next }));
      if (saved.id !== row.id) throw new ApiError(409, '分岐名の保存結果を確認できませんでした。');
      setBranches(rows => rows.map(item => item.id === saved.id ? saved : item));
      setEditing(undefined);
      const session = host.session();
      if (session && session.id === saved.id) host.setSession({ ...session, title: saved.name });
      else host.refreshHistory();
      focusRow(saved.id);
    });
  }
  function remove(row: Branch) {
    if (branches().length <= 1 || !window.confirm(`分岐「${label(row)}」とそのメッセージを削除しますか？`)) return;
    void run(async () => {
      const here = host.id();
      const result = await api<Removed>(branchPath(row.id), { method: 'DELETE' });
      setBranches(result.branches);
      setEditing(undefined);
      if (row.id === here) host.openSession(result.activeBranchId);
      else host.refreshHistory();
    });
  }

  return {
    title: '分岐の管理',
    closeLabel: '閉じる',
    async load(signal) {
      setEditing(undefined);
      setFailure('');
      setBranches(await api<Branch[]>(path(host.id()) + '/branches', { signal }));
    },
    body: () => <>
      <ul class={style.branches} ref={el => { list = el; }} aria-label="分岐">
        <For each={branches()}>{row => <li aria-current={row.id === host.id() ? 'true' : undefined}>
          <Show when={editing() === row.id} fallback={<>
            <span class={style.branchName} title={label(row)}>
              <span>{label(row)}</span>
              <small>{row.parentMessageId ? '分岐した会話' : '元の会話'}{row.id === host.id() ? '・表示中' : ''}</small>
            </span>
            <Show when={row.id !== host.id()}>
              <button type="button" class="outline" disabled={busy()} aria-label={`${label(row)}を開く`}
                onClick={() => host.openSession(row.id)}>開く</button>
            </Show>
            <button type="button" class="outline" data-rename={row.id} disabled={busy()} aria-label={`${label(row)}の名前を変更`}
              onClick={() => begin(row)}>名前を変更</button>
            <button type="button" class={['outline', style.danger]} disabled={busy() || branches().length <= 1}
              aria-label={`${label(row)}を削除`} title={branches().length <= 1 ? '最後の分岐は削除できません' : undefined}
              onClick={() => remove(row)}>削除</button>
          </>}>
            {/* The dialog is already a form, so Enter and Escape are handled here. */}
            <input aria-label="分岐名" name="branch-name" maxlength="80" value={draft()} autocomplete="off"
              ref={el => { requestAnimationFrame(() => el.focus()); }}
              onInput={e => { name = e.currentTarget.value; setDraft(name); }}
              onKeyDown={e => {
                if (e.isComposing || e.keyCode === 229) return;
                if (e.key === 'Enter') { e.preventDefault(); rename(row); }
                else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); cancel(row.id); }
              }} />
            <button type="button" class="outline" disabled={busy() || !draft().trim()} onClick={() => rename(row)}>名前を保存</button>
            <button type="button" class="outline" disabled={busy()} onClick={() => cancel(row.id)}>やめる</button>
          </Show>
        </li>}</For>
      </ul>
      <Show when={failure()}><div role="alert">{failure()}</div></Show>
    </>,
  };
}
