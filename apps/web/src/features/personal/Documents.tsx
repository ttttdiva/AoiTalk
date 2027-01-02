import { createDragReorder } from '../operations/DragReorder';
import { createEffect, createSignal, flush, For, onSettled, Show, untrack } from 'solid-js';
import { SingleDateField } from '../../DateField';
import { ApiError, json, type RequestOptions, type ScreenProps } from '../../platform';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { dateTime, Read } from '../../shell/Read';
import { hashFor } from '../../shell/routes';
import { clipProgress, issueTicket, pendingTicket, reconcile, rememberTicket, stage, statuses, submitClip,
  type ClipInput, type Job, type Ticket } from '../docs/clip';
import { createAccount, IntegrationError, personalActor } from '../personal-integrations/account';
import type { Schema } from './Owner';
import s from './personal.module.css';

type Followup = Schema['DocumentFollowup'];
type Receipt = Schema['DocumentDriveReceipt'];
type Settings = Schema['DocumentDriveSettings'];
type Context = {ctx:ScreenProps; actor:string};

const base = '/api/personal-documents';
const PAGE = 50;
const MAX_FILES = 32;
const TICKETS = 'documents';

const kinds = {printed_deadline:'書類に記載の期限', suggested_recheck:'再確認の提案'};
const receiptStatus = {
  excluded:'対象外（取込開始前からあったファイル）', pending:'待機中', importing:'取込中',
  stored:'取込済み', failed:'失敗', missing:'Driveから消失',
};
const readingStatus:Record<string,string> = {
  complete:'すべて読取済み', partial:'一部のみ読取', none:'読み取れていません', unsupported:'読み取っていません',
};
const trashStatus = {
  none:'移動していません', pending:'移動待ち', trashing:'移動の確認中', trashed:'移動済み', blocked:'移動していません',
};
const trashReasons:Record<string,string> = {
  trash_scope_required:'移動の権限で接続し直す必要があります。',
  not_stored:'保存が完了していません。',
  stored_copy_ambiguous:'保存した原本を1つに特定できません。',
  docs_unreadable:'保存した書類をDocsで開けません。',
  ocr_incomplete:'文字の読み取りが完了していません。',
  stored_copy_mismatch:'保存した原本の再確認で内容が一致しません。',
  drive_file_missing:'Driveにファイルが見つかりません。',
  drive_file_changed:'Drive側でファイルが変更されています。',
  drive_file_moved:'Drive側で別の場所へ移されています。',
  drive_cannot_trash:'Driveがこのファイルのゴミ箱への移動を許可しません。',
  precondition_unsupported:'Driveで変更の競合を防げないため移動しません。',
  preexisting_file:'取り込み開始前からあったファイルのため、移動しません。',
  trash_not_applied:'Drive側に移動が反映されていません。',
  already_trashed:'すでにDriveのゴミ箱にありました。',
};

/** Writes and reads stay bound to the account that opened this screen. */
function owned(actor:string, init:RequestOptions = {}):RequestOptions {
  return {...init, headers:{...init.headers as Record<string,string>, 'X-AoiTalk-Personal-Owner':actor}};
}
const readable = (reason:unknown) => reason instanceof ApiError && /[ぁ-んァ-ヶ一-龠]/.test(reason.message);
function explain(reason:unknown):never {
  // Our own endpoints answer with a readable Japanese sentence; codes go to the shared table.
  if (readable(reason)) throw new IntegrationError((reason as ApiError).message);
  throw reason;
}
const size = (bytes:number) => bytes < 1024 * 1024 ? Math.max(1, Math.round(bytes / 1024)) + ' KB'
  : (bytes / 1024 / 1024).toFixed(1) + ' MB';

export function Documents(props:{ctx:ScreenProps}) {
  const actor = untrack(() => personalActor(props.ctx));
  const [stored,setStored] = createSignal(0);
  return <Show when={actor} fallback={<p role="alert">本人用の画面を開けません。</p>}>
    <Followups ctx={props.ctx} actor={actor} reload={stored()} />
    <Read<Settings> path={base + '/drive/settings'}>{settings => <>
      <AddDocument ctx={props.ctx} actor={actor} settings={settings} stored={() => setStored(value => value + 1)} />
      <DriveStatus ctx={props.ctx} actor={actor} settings={settings} />
    </>}</Read>
  </Show>;
}

function Followups(props:Context & {reload:number}) {
  return <section class={s.section} aria-labelledby="documents-followups">
    <h2 id="documents-followups" tabindex="-1">期限・再確認の提案</h2>
    <Read<Schema['DocumentFollowupList']> path={base + '/followups?status=open'} reload={props.reload}>{data =>
      <FollowupList ctx={props.ctx} actor={props.actor} initial={data.items} />
    }</Read>
  </section>;
}

function FollowupList(props:Context & {initial:Followup[]}) {
  const [items,setItems] = createSignal(() => props.initial);
  function replace(next:Followup) {
    if (next.status === 'dismissed') {
      setItems(rows => rows.filter(row => row.id !== next.id));
      document.getElementById('documents-followups')?.focus({preventScroll:true});
    } else setItems(rows => rows.map(row => row.id === next.id ? next : row));
  }
  return <Show when={items().length} fallback={<p class={s.empty}>確認する提案はありません。</p>}>
    <ul class={s.list}>
      <For each={items()}>{item =>
        <FollowupRow ctx={props.ctx} actor={props.actor} item={item} replace={replace} />
      }</For>
    </ul>
  </Show>;
}

function FollowupRow(props:Context & {item:Followup; replace:(next:Followup) => void}) {
  const item = untrack(() => props.item);
  const actor = untrack(() => props.actor);
  const account = createAccount(() => props.ctx, actor);
  const [date,setDate] = createSignal(item.suggested_date);
  const locked = () => !props.ctx.online || account.busy() || account.expired();
  const heading = 'followup-' + item.id;

  function decide(action:'accept'|'dismiss') {
    if (locked() || (action === 'accept' && !date())) return;
    const replace = props.replace;
    const body = {on_date:date()};
    void account.run(async () => {
      const next = await account.request<Followup>(base + '/followups/' + encodeURIComponent(item.id) + '/' + action,
        owned(actor, action === 'accept' ? json('POST',body) : {method:'POST'})).catch(explain);
      if (next.id !== item.id || next.status !== (action === 'accept' ? 'accepted' : 'dismissed') ||
          (action === 'accept' && !next.task_id)) {
        throw new IntegrationError('結果を確認できません。画面を開き直してください。');
      }
      replace(next);
      return '';
    });
  }

  return <li class={s.item} aria-labelledby={heading}>
    <div class={s.row}>
      <span class={item.kind === 'printed_deadline' ? s.badge : s.outlined}>{kinds[item.kind]}</span>
      <a id={heading} href={hashFor('docs', item.topic_node_id)}>{item.document_title}</a>
    </div>
    <p><strong>{item.action}</strong></p>
    <p class={s.small}>根拠: {item.basis}</p>
    <p class={s.small}>{item.field_label}の記載日 {item.printed_date}（{item.page_index}ページ）</p>
    <Show when={props.item.status === 'accepted' && props.item.task_id} fallback={
      <div class={[s.row, s.decide]}>
        <label>日付
          <SingleDateField label="日付" value={date()} disabled={locked()} onChange={setDate} />
        </label>
        <button class="outline" disabled={locked() || !date()} onClick={() => decide('accept')}>タスクに登録</button>
        <button disabled={locked()} onClick={() => decide('dismiss')}>見送る</button>
      </div>
    }>
      <p role="status">タスクに登録しました。<a href={hashFor('tasks', props.item.task_id!)}>タスクを開く</a></p>
    </Show>
    <Show when={account.error()}><p role="alert">{account.error()}</p></Show>
  </li>;
}

const DOC_DRAFT_KEY = 'personal:documents:add';

function AddDocument(props:Context & {settings:Settings; stored:() => void}) {
  const actor = untrack(() => props.actor);
  const archive = untrack(() => props.settings.archive_node_id);
  const account = createAccount(() => props.ctx, actor);
  const uploadDraft = createDraft<{ files: File[]; skip: boolean }>({
    key: () => DOC_DRAFT_KEY,
    actor: () => actor,
    storage: 'memory',
    initial: () => ({ files: [], skip: false }),
    isEmpty: v => v.files.length === 0 && !v.skip,
  });
  const files = () => uploadDraft.value().files;
  const skip = () => uploadDraft.value().skip;
  const setFiles = (next: File[] | ((old: File[]) => File[])) =>
    uploadDraft.set(prev => ({ ...prev, files: typeof next === 'function' ? next(prev.files) : next }));
  const setSkip = (next: boolean) => uploadDraft.set(prev => ({ ...prev, skip: next }));
  const [pending,setPending] = createSignal<Ticket | null>(null);
  const [request,setRequest] = createSignal<ClipInput | null>(null);
  const [job,setJob] = createSignal<Job | null>(null);
  const [problem,setProblem] = createSignal('');
  let list!:HTMLOListElement;
  let picker!:HTMLInputElement;
  const locked = () => !props.ctx.online || account.busy() || account.expired() || !archive || !!pending();
  const running = (value:Job | null) => value?.status === 'queued' || value?.status === 'running';
  onSettled(() => {
    try { setPending(pendingTicket(actor, TICKETS)); }
    catch { setProblem('前回の受付情報を読み取れません。ブラウザの保存領域を確認してください。'); }
  });

  function add(next:File[]) {
    setProblem('');
    const usable = next.filter(file => !file.type || file.type === 'application/pdf' || file.type.startsWith('image/'));
    if (usable.length !== next.length) setProblem('写真とPDF以外のファイルは追加していません。');
    if (files().length + usable.length > MAX_FILES) return setProblem('1通の書類は' + MAX_FILES + 'ファイルまでです。');
    setFiles(old => [...old, ...usable]);
  }
  function move(from:number, step:number) {
    const next = [...files()];
    const [file] = next.splice(from, 1);
    next.splice(from + step, 0, file!);
    setFiles(next);
    flush();
  }

  const reorder = createDragReorder({ count: () => files().length, disabled: locked, move: (from,to) => move(from,to-from) });
  function remove(from:number) {
    const next = files().filter((_, i) => i !== from);
    setFiles(next);
    flush();
    const target = list?.children[Math.min(from, next.length - 1)];
    (target?.querySelector<HTMLButtonElement>('[data-remove]:enabled') ?? picker)?.focus();
  }

  const stored = untrack(() => props.stored);
  let reported = '';
  function apply(next:Job) {
    // Suggestions appear when a document is stored, so tell the list once per job.
    if (next.status === 'succeeded' && reported !== next.id) { reported = next.id; stored(); }
    setJob(next);
  }
  function acknowledge(next:Job) {
    rememberTicket(actor, null, TICKETS);
    deleteDraft('memory', actor, DOC_DRAFT_KEY);
    uploadDraft.clear();
    setPending(null);
    setRequest(null);
    apply(next);
  }
  function run(work:() => Promise<void>) {
    setProblem('');
    void account.run(async () => {
      try { await work(); }
      catch (reason) {
        if (!(reason instanceof ApiError)) throw reason;
        if (reason.status === 404) throw new IntegrationError('受付が見つかりません。自動では再送しません。');
        // Uploads are not a provider connection, so the integration wording would mislead here.
        throw new IntegrationError(readable(reason) ? reason.message : '送信の結果を確認できません。');
      }
      return '';
    });
  }
  function submit(event:SubmitEvent) {
    event.preventDefault();
    if (locked() || !files().length) return;
    const chosen = files();
    const skipRecognition = skip();
    run(async () => {
      await account.verify();
      const previous = pendingTicket(actor, TICKETS);
      if (previous) { setPending(previous); return; }
      const uploads = await stage(chosen, account.signal);
      const ticket = await issueTicket('', uploads, archive, null);
      account.signal.throwIfAborted();
      const body:ClipInput = {source:'', target_node_id:ticket.target, upload_ids:uploads,
        skip_image_recognition:skipRecognition, enable_external_research:false, detail_level:'brief', quality:'auto'};
      rememberTicket(actor, ticket, TICKETS);
      setRequest(body);
      setPending(ticket);
      acknowledge(await submitClip(actor, body, ticket, account.signal));
    });
  }
  function check(ticket:Ticket) {
    run(async () => { await account.verify(); acknowledge(await reconcile(actor, ticket, account.signal)); });
  }
  function resend(ticket:Ticket, body:ClipInput) {
    run(async () => { await account.verify(); acknowledge(await submitClip(actor, body, ticket, account.signal)); });
  }
  function abandon() {
    if (!window.confirm('この受付の確認をやめますか？ サーバーの処理は続く場合があります。')) return;
    rememberTicket(actor, null, TICKETS);
    setPending(null);
    setRequest(null);
    setProblem('');
  }
  async function progress(id:string) {
    try {
      const next = await clipProgress(actor, id, account.signal);
      if (!account.signal.aborted) { setProblem(''); apply(next); }
    } catch {
      if (!account.signal.aborted) setProblem('処理の状況を確認できません。');
    }
  }
  createEffect(() => job(), current => {
    if (!current || !running(current)) return;
    const timer = setTimeout(() => void progress(current.id), 5000);
    return () => clearTimeout(timer);
  });

  return <section class={s.section} aria-labelledby="documents-add">
    <h2 id="documents-add">書類を追加</h2>
    <Show when={!archive}>
      <p role="alert">保存先（個人Docsの書類アーカイブ）がないため、追加できません。</p>
    </Show>
    <form class={s.form} onSubmit={submit}>
      <DraftNotice resumed={uploadDraft.resumed()} disabled={locked()} onDiscard={() => { uploadDraft.discard(); setProblem(''); }} />
      <label>写真・PDF（複数選択できます）
        <input ref={picker} type="file" multiple accept="image/*,application/pdf" disabled={locked()} onChange={event => {
          add(Array.from(event.currentTarget.files ?? []));
          event.currentTarget.value = '';
        }} />
      </label>
      <p class={s.small}>選んだファイルは1通の書類として、この順番で保存します。</p>
      <Show when={files().length}>
        <ol ref={list} class={[s.list, s.files]} aria-label="保存する順番">
          <For each={files()}>{(file, index) => <li {...reorder.row(index)}>
            <span>{index() + 1}. {file.name}</span>
            <span class={s.small}>{size(file.size)}</span>
            <button type="button" data-remove="" aria-label={file.name + 'を外す'} disabled={locked()}
              onClick={() => remove(index())}>外す</button>
          </li>}</For>
        </ol>
      </Show>
      <label class={s.check}>
        <input type="checkbox" checked={skip()} disabled={locked()} onChange={e => setSkip(e.currentTarget.checked)} />
        <span>文字を読み取らずに保存する</span>
      </label>
      <Show when={!skip()}>
        <p class={s.small}>読み取りでは、縮小した画像・PDFの先頭6ページまでをOpenAIのデータ共有無料枠へ送ります。</p>
      </Show>
      <button class="primary" disabled={locked() || !files().length}>
        {account.busy() ? '送信中…' : '書類を保存'}
      </button>
    </form>
    <Show when={account.error() || problem()}><p role="alert">{account.error() || problem()}</p></Show>
    <Show when={!account.busy() && pending()} keyed>{ticket =>
      <div class={s.review}>
        <p>前回の送信の受付結果が未確認です。確認するまで次の書類は送れません。</p>
        <div class={s.row}>
          <button class="outline" disabled={!props.ctx.online} onClick={() => check(ticket)}>受付を照合</button>
          <Show when={request()} keyed>{body =>
            <button class="outline" disabled={!props.ctx.online} onClick={() => resend(ticket, body)}>同じ内容で再送</button>
          }</Show>
          <button onClick={abandon}>確認をやめる</button>
        </div>
      </div>
    }</Show>
    <Show when={job()}>{current =>
      <div class={s.review} role="status">
        <p><strong>{statuses[current().status]}</strong>{running(current()) ? '（自動で更新します）' : ''}</p>
        <Show when={current().error}><p class={s.warn}>{current().error}</p></Show>
        <Show when={current().destination}>
          <p><a href={hashFor('docs', current().destination)}>{current().title || '保存した書類を開く'}</a></p>
        </Show>
        <Show when={running(current())}>
          <span class="muted">完了後に自動で更新します</span>
        </Show>
      </div>
    }</Show>
  </section>;
}

function DriveStatus(props:Context & {settings:Settings}) {
  const connect = () => props.ctx.navigate('settings','connections','drive-documents');
  return <section class={s.section} aria-labelledby="documents-drive">
    <h2 id="documents-drive">Driveからの取込</h2>
    <Show when={props.settings.connected} fallback={<>
      <p class={s.small}>Google Driveを接続すると、選んだフォルダに入れた書類を取り込めます。</p>
      <div class={s.row}><button class="outline" onClick={connect}>Google Driveの接続を設定</button></div>
    </>}>
      <DriveReceipts ctx={props.ctx} actor={props.actor} settings={props.settings} connect={connect} />
    </Show>
  </section>;
}

function DriveReceipts(props:Context & {settings:Settings; connect:() => void}) {
  const actor = untrack(() => props.actor);
  const account = createAccount(() => props.ctx, actor);
  const [summary,setSummary] = createSignal(() => props.settings);
  const [offset,setOffset] = createSignal(0);
  const [revision,setRevision] = createSignal(0);
  function recount() {
    void account.run(async () => {
      setSummary(await account.request<Settings>(base + '/drive/settings', owned(actor)));
      return '';
    },false);
  }
  return <>
    <dl class={s.facts}>
      <dt>フォルダ</dt>
      <dd>{summary().folder_name ?? '未選択'}{summary().enabled ? '' : '（取込は停止中）'}</dd>
      <dt>最終同期</dt>
      <dd>{summary().last_sync_at ? dateTime(summary().last_sync_at) : '未同期'}</dd>
      <dt>件数</dt>
      <dd>取込済み {summary().stored}・待機中 {summary().waiting}・失敗 {summary().failed}・対象外 {summary().excluded}・ゴミ箱へ移動 {summary().trashed}</dd>
    </dl>
    <Show when={!['ok','idle'].includes(summary().sync_status)}>
      <p role="alert">前回の同期で取り込めていないものがあります。設定と下の一覧を確認してください。</p>
    </Show>
    <div class={s.row}>
      <button class="outline" disabled={!props.ctx.online} aria-disabled={account.busy() ? 'true' : undefined}
        onClick={() => { if (!props.ctx.online || account.busy()) return; setRevision(value => value + 1); recount(); }}>一覧を更新</button>
      <button onClick={() => props.connect()}>取込の設定</button>
    </div>
    <Show when={account.error()}><p role="alert">{account.error()}</p></Show>
    <Read<Schema['DocumentDriveReceiptPage']> path={base + '/drive/receipts?limit=' + PAGE + '&offset=' + offset()}
      reload={revision()}>{page => <>
      <ul class={s.list} aria-label="取込の記録">
        <For each={page.items} fallback={<li class={s.empty}>取込の記録はありません。</li>}>{item =>
          <ReceiptRow ctx={props.ctx} actor={actor} item={item} canTrash={summary().can_trash} changed={recount} />
        }</For>
      </ul>
      <Show when={offset() > 0 || page.has_more}>
        <div class={s.row}>
          <button class="outline" disabled={offset() === 0} onClick={() => setOffset(Math.max(0, offset() - PAGE))}>前へ</button>
          <span class={s.small}>{offset() / PAGE + 1}ページ目</span>
          <button class="outline" disabled={!page.has_more} onClick={() => setOffset(offset() + PAGE)}>次へ</button>
        </div>
      </Show>
    </>}</Read>
  </>;
}

function ReceiptRow(props:Context & {item:Receipt; canTrash:boolean; changed:() => void}) {
  const actor = untrack(() => props.actor);
  const account = createAccount(() => props.ctx, actor);
  const [item,setItem] = createSignal(() => props.item);
  let rowEl!:HTMLLIElement;
  const offline = () => !props.ctx.online || account.expired();
  const locked = () => offline() || account.busy();
  const retryable = () => ['failed','missing','excluded'].includes(item().status);
  const trashable = () => props.canTrash && item().status === 'stored' && item().trash_status !== 'trashed';

  function act(action:'retry'|'trash') {
    if (locked()) return;
    const current = item();
    if (action === 'trash' && !window.confirm('「' + current.name + '」をDriveのゴミ箱へ移動しますか？ 保存した原本を確認してから移動します。')) return;
    const changed = props.changed;
    void account.run(async () => {
      const next = await account.request<Receipt>(base + '/drive/receipts/' + encodeURIComponent(current.id) + '/' + action,
        owned(actor, {method:'POST', timeoutMs:600_000}));
      if (next.id !== current.id) throw new IntegrationError('結果を確認できません。一覧を更新してください。');
      const hadFocus = rowEl?.contains(document.activeElement);
      setItem(next);
      changed();
      if (hadFocus) {
        flush();
        if (!rowEl?.contains(document.activeElement)) {
          (rowEl?.querySelector<HTMLElement>('a, button:enabled') ?? rowEl)?.focus();
        }
      }
      if (action === 'trash' && !['trashed','blocked'].includes(next.trash_status)) {
        throw new IntegrationError('Driveの状態を確認できませんでした。時間をおいてお試しください。');
      }
      return '';
    });
  }

  const reading = () => {
    const unread = item().unread_pages;
    const status = item().ocr_status;
    return (status ? readingStatus[status] ?? status : '記録なし') +
      (unread.length ? '（未読: ' + unread.join('、') + 'ページ）' : '');
  };
  const trash = () => {
    const reason = item().trash_reason;
    return trashStatus[item().trash_status] +
      (reason ? '：' + (trashReasons[reason] ?? '理由を確認できません（' + reason + '）') : '');
  };

  return <li ref={rowEl} tabindex={-1} class={s.item}>
    <div class={s.row}>
      <strong>
        <Show when={item().topic_node_id} fallback={item().name}>
          <a href={hashFor('docs', item().topic_node_id!)}>{item().name}</a>
        </Show>
      </strong>
      <span class={item().status === 'stored' ? s.badge : s.outlined}>{receiptStatus[item().status]}</span>
      <Show when={item().replacement}><span class={s.outlined}>差替え</span></Show>
      <Show when={item().duplicate}><span class={s.outlined}>重複（保存済み）</span></Show>
      <span class={s.small}>{dateTime(item().updated_at)}</span>
    </div>
    <Show when={item().status === 'stored'}>
      <dl class={s.facts}>
        <dt>全ページ保全</dt><dd>{item().preserved ? '確認済み' : '未確認'}</dd>
        <dt>文字読取</dt><dd>{reading()}</dd>
        <dt>Driveのゴミ箱</dt><dd>{trash()}</dd>
      </dl>
    </Show>
    <Show when={item().error_message}><p class={s.warn}>{item().error_message}</p></Show>
    <Show when={retryable() || trashable()}>
      <div class={s.row}>
        <Show when={retryable()}>
          <button class="outline" aria-label={item().name + 'を取り込む'} disabled={offline()} aria-disabled={account.busy() ? 'true' : undefined} onClick={() => act('retry')}>取り込む</button>
        </Show>
        <Show when={trashable()}>
          <button class="outline" aria-label={item().name + 'をDriveのゴミ箱へ移動'} disabled={offline()} aria-disabled={account.busy() ? 'true' : undefined}
            onClick={() => act('trash')}>Driveのゴミ箱へ移動</button>
        </Show>
        <Show when={account.busy()}><span role="status" class={s.small}>処理しています…</span></Show>
      </div>
    </Show>
    <Show when={account.error()}><p role="alert">{account.error()}</p></Show>
  </li>;
}
