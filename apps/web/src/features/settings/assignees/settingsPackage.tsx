import { createMemo, createSignal, onSettled, Show, untrack } from 'solid-js';

import { api, ApiError, type ScreenProps } from '../../../platform';
import { action } from '../../operations/async';
import { createLeaveNotice } from '../autosave';
import { mediaItem, uncertain } from '../../apps/opportunities/business';
import type { Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { accountInScope, digest, type Account, type Scope } from '../../apps/sns/media';
import { Labeled, Select } from '../../operations/parts';
import { ActionState } from '../../operations/shared';

type Credential = Schema['MediaCredentialResponse'];
type Kind = Credential['connection_type'];
interface Props { screen: ScreenProps; scope: Scope; account: Account; credential: Credential | null; disabled: boolean; done: () => void; close: () => void }
const kinds = [['cookie_export', 'Cookie'], ['api_token', 'APIトークン'], ['oauth', 'OAuth']] as const satisfies readonly (readonly [Kind, string])[];
const maxSize = 2 * 1024 * 1024;

export function credentialMatches(account: Account, scope: Scope, value: Credential) {
  return !!value.id && !!value.connection_id && value.platform_account_id === account.id && value.project_id === scope.project &&
    value.owner_user_id === scope.owner && Number.isSafeInteger(value.revision) && value.revision > 0 &&
    (!account.connection_id || value.connection_id === account.connection_id) &&
    (value.platform == null || value.platform === account.platform) && (value.account_ref == null || value.account_ref === account.account_ref);
}
/** 所有者、アカウント、どちらかの版が変わったら、選んだファイルを捨てる。 */
function identity({ scope, account, credential, screen }: Props) {
  if (!scope.owner || scope.owner !== screen.user?.id || !scope.project || !scope.person || !scope.revision || !digest(scope.hash) ||
      !accountInScope(account, scope) || !(account.current_revision.version > 0) || credential && !credentialMatches(account, scope, credential)) return undefined;
  return JSON.stringify([scope, account.id, account.platform, account.account_ref, account.connection_id, account.current_revision.id,
    account.current_revision.version, account.current_revision.content_hash, credential?.id, credential?.revision]);
}

export function ConnectionFile(props: Props) {
  const bound = createMemo(() => identity(props));
  return <Show when={bound()} keyed fallback={<p class={css.none}>接続先の所有者か版が一致しません。再取得してください。</p>}>{key => <FileForm {...props} bound={key} />}</Show>;
}

function FileForm(props: Props & { bound: string }) {
  let input!: HTMLInputElement;
  // 中身は秘密なので、画面の状態にも、送信の共通処理にも渡さない。
  let file: File | undefined;
  let pending: { selection: string; key: string } | undefined;
  let disposed = false;
  // 送信は画面を離れても続ける。
  const leftWith = createLeaveNotice();
  const work = action();
  const [selected, setSelected] = createSignal(false);
  const [over, setOver] = createSignal(false);
  const [kind, setKind] = createSignal<Kind>(untrack(() => props.credential?.connection_type ?? 'cookie_export'));
  const locked = () => props.disabled || !props.screen.online || work.busy() || identity(props) !== props.bound;
  onSettled(() => () => { disposed = true; file = undefined; pending = undefined; input.value = ''; });
  function clear() { file = undefined; input.value = ''; setSelected(false); setOver(false); }
  function choose(files: FileList | null) {
    if (locked() || !files?.length) return;
    const picked = files.length === 1 ? files[0] : undefined;
    clear();
    work.clear();
    if (!picked || !picked.size || picked.size > maxSize) {
      work.setError(!picked ? 'ファイルは1つだけ選んでください。' : picked.size ? '2MBまでのファイルを選んでください。' : '空のファイルは使えません。');
      return;
    }
    file = picked;
    setSelected(true);
  }
  function submit() {
    if (locked() || !file) return;
    const { scope, account, credential, bound, done } = props;
    const type = kind(), selection = JSON.stringify([bound, type]);
    if (pending && pending.selection !== selection) { work.setError('前回の結果を確認できていません。接続の状態を再取得してください。'); return; }
    const form = new FormData();
    if (credential) form.set('expected_revision', String(credential.revision));
    form.set('connection_type', type);
    // 元のファイル名は送らない。
    form.set('file', file, 'package');
    const key = pending?.key ?? crypto.randomUUID();
    pending = { selection, key };
    clear();
    const upload = async () => {
      const result = await api<Credential>(mediaItem('platform-accounts', account.id) + '/credential' + (credential ? '/rotate' : ''),
        { method: 'POST', body: form, headers: { 'Idempotency-Key': key } });
      if (!disposed && identity(props) !== bound || !result || !credentialMatches(account, scope, result) || result.connection_type !== type ||
          result.revision <= (credential?.revision ?? 0)) throw new ApiError(502, '接続先を確認できません。');
    };
    void work.run(() => upload().catch((reason: unknown) => { leftWith('接続ファイルの登録を確認できませんでした。担当の設定の外部連携で状態を確認してください。'); throw reason; }), () => { pending = undefined; if (!disposed) done(); }, reason => {
      // サーバーの文には中身が含まれることがあるので、そのまま出さない。
      if (uncertain(reason)) return '登録できたか確認できません。接続の状態を確認し、必要なら同じファイルでやり直してください。';
      pending = undefined;
      if (reason instanceof ApiError && reason.status === 409) return '接続の情報が変わっていました。再取得してからやり直してください。';
      if (reason instanceof ApiError && reason.status === 403) return 'この接続を変更する権限がありません。';
      return '登録できませんでした。ファイルの形式と、接続先が合っているかを確認してください。';
    });
  }
  return <form class={[css.item, css.pb]} aria-label="接続ファイル" onSubmit={e => { e.preventDefault(); submit(); }}
    onDragEnter={e => { e.preventDefault(); if (!locked()) setOver(true); }} onDragOver={e => e.preventDefault()}
    onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false); }}
    onDrop={e => { e.preventDefault(); e.stopPropagation(); setOver(false); choose(e.dataTransfer?.files ?? null); }}>
    <Labeled name="接続方式"><Select label="接続方式" value={kind()} options={kinds} disabled={locked()} change={value => { setKind(value); clear(); }} /></Labeled>
    <input ref={input} type="file" hidden aria-label="接続ファイルを選択" accept=".json,.txt,.har,.cookie,.cookies,application/json,text/plain,application/octet-stream" onChange={e => choose(e.currentTarget.files)} />
    <Show when={selected()}><p role="status">ファイルを選択しました。</p></Show>
    <ActionState state={work} />
    <div class={css.opts}>
      <button type="button" class={css.btn} disabled={work.busy()} onClick={() => { clear(); props.close(); }}>キャンセル</button>
      <button type="button" class={selected() ? css.btn : css.go} disabled={locked()} onClick={() => input.click()}>{over() ? 'ここに置く' : selected() ? '選び直す' : 'ファイルを選択'}</button>
      <Show when={selected()}><button type="submit" class={css.go} disabled={locked()}>{props.credential ? '更新' : '登録'}</button></Show>
    </div>
    <Show when={work.busy()}><p role="status">登録中…</p></Show>
  </form>;
}
