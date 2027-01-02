import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { SingleDateField } from '../../DateField';
import { ApiError } from '../../platform';
import { createQuery } from '../operations/async';
import { Drafts } from './Drafts';
import { dateTime, Read } from '../../shell/Read';
import { Submit, field, ref, required, type Owner, type Schema } from './Owner';
import { Icon } from '../../Icon';
import s from './personal.module.css';
import l from './Ledger.module.css';

const base = '/api/personal-ledger';
const entries = base + '/entries';
const reminders = '/api/personal-reminders';
type Deadline = Schema['PersonalLedgerDeadlineOut'];
type Inventory = Schema['PersonalLedgerInventoryOut'];
type Entry = Schema['PersonalLedgerEntryOut'];
const labels: Record<string,string> = {
  opening_balance:'初期在庫', purchase:'入庫', consumption:'出庫', void:'取消',
  deadline_candidate:'期限の登録', deadline_verification:'期限の確認', deadline_completion:'完了',
  awaiting_user_review:'確認待ち', scheduled:'予約済み', delivered:'通知済み',
  cancelled:'取消済み', acknowledged:'既読', invalidated:'無効',
  multiple_effective_candidates:'同じ項目に複数の期限があります', multiple_units:'複数の単位が混在しています',
  multiple_opening_balances:'同じ単位で初期在庫が重複しています', negative_balance:'残数がマイナスです',
};

const summary = (issues: string[]) => issues.map(key => labels[key] ?? key).join('、');
const normalized = (text: string) => text.normalize('NFKC').trim().toLocaleLowerCase();
const namesInJapanese = new Intl.Collator('ja');
const inDueOrder = (a: Deadline, b: Deadline) =>
  Number(!!a.completed_on) - Number(!!b.completed_on) || (a.due_date === b.due_date ? 0 : a.due_date < b.due_date ? -1 : 1);

// A refresh replaces the entire list. Only one row may hold an edit or an unconfirmed write.
function createEditor() {
  const [active, setActive] = createSignal('');
  let anchor: HTMLButtonElement | undefined;
  return {
    active,
    open(key: string, button: HTMLButtonElement) {
      anchor = button;
      setActive(key);
    },
    lock: setActive,
    cancel() {
      setActive('');
      onSettled(() => anchor?.focus());
    },
  };
}
type Editor = ReturnType<typeof createEditor>;
type InputProps = Owner & {done: () => void; cancel: () => void};

function DeadlineInput(props: InputProps & {current?: Deadline}) {
  return <Submit ctx={props.ctx} inline cancel={props.cancel} label={props.current ? '訂正を記録' : '期限を保存'} done={props.done}
    prepare={data => ({
      path: entries, data: {
        ledger:'deadline', entry_type:'deadline_candidate',
        subject_key:props.current?.subject_key ?? crypto.randomUUID(),
        payload:{due_date:required(data,'due'),label:required(data,'label')},
        ...(props.current && {supersedes_entry_id:props.current.candidate_entry_id}),
      },
    })}>
    <div class={s.row}>
      <label>名称<input name="label" required autocomplete="off" maxlength={120} placeholder="例　図書館の本を返却"
        defaultValue={props.current?.label || props.current?.subject_key || ''} /></label>
      <label>期限日<SingleDateField label="期限日" name="due" required defaultValue={props.current?.due_date ?? ''} /></label>
    </div>
    <Show when={props.current}><p class={s.small}>訂正前の記録は履歴に残り、訂正後は再確認が必要です。</p></Show>
  </Submit>;
}

function InventoryInput(props: InputProps & {
  entry?: Entry; item?: Inventory; operation?: string; existing?: Inventory[];
}) {
  const [kind, setKind] = createSignal(() => props.entry?.entry_type ?? props.operation ?? 'opening_balance');
  const creating = () => !props.entry && !props.item;
  return <Submit ctx={props.ctx} inline cancel={props.cancel} label={props.entry ? '訂正を記録' : creating() ? '品目を登録' : labels[kind()] + 'を記録'}
    done={props.done} prepare={data => {
      const label = required(data,'label');
      if (creating() && props.existing?.some(row => normalized(row.label || row.subject_key) === normalized(label)))
        throw new ApiError(400,'同じ品名が登録されています。既存の品目から入庫・出庫してください。');
      return {path:entries, data:{
        ledger:'inventory', entry_type:kind(),
        subject_key:props.entry?.subject_key ?? props.item?.subject_key ?? crypto.randomUUID(),
        payload:{label,quantity:Number(required(data,'quantity')), unit:props.entry?.payload.unit ?? required(data,'unit'),
          occurred_on:required(data,'date'),note:field(data,'note') || null},
        ...(props.entry && {supersedes_entry_id:props.entry.id}),
      }};
    }}>
    <div class={s.row}>
      <label>品名<input name="label" autocomplete="off" required maxlength={120} placeholder="例　コピー用紙"
        defaultValue={String(props.entry?.payload.label || props.item?.label || props.entry?.subject_key || props.item?.subject_key || '')}
        readonly={!!props.item?.label} /></label>
      <Show when={creating()}>
        <label>操作<select name="kind" onChange={e => setKind(e.currentTarget.value)}>
          <For each={['opening_balance','purchase','consumption']}>{id => <option value={id}>{labels[id]}</option>}</For>
        </select></label>
      </Show>
      <label>数量<input class={l.quantity} name="quantity" required type="number" min={kind() === 'opening_balance' ? 0 : 1}
        max={1000000000} defaultValue={String(props.entry?.payload.quantity ?? '')} /></label>
      <Show when={!props.entry} fallback={<span>{String(props.entry?.payload.unit)}</span>}>
        <label>単位<input class={l.unit} required name="unit" maxlength={16} pattern="[a-z0-9ぁ-んァ-ヶ一-鿿][a-z0-9ぁ-んァ-ヶ一-鿿ー々_\-]{0,15}"
          title="日本語・半角英小文字・数字、2文字目からはハイフンと下線も使えます"
          defaultValue={props.item?.balances.length === 1 ? props.item.balances[0]?.unit : ''} placeholder="例　箱" /></label>
      </Show>
      <label>記録日<SingleDateField label="記録日" required name="date" defaultValue={String(props.entry?.payload.occurred_on ?? '')} /></label>
      <label>メモ（任意）<input name="note" autocomplete="off" maxlength={200} defaultValue={String(props.entry?.payload.note ?? '')} /></label>
    </div>
    <Show when={props.entry}><p class={s.small}>この行の訂正を追記します。品名の変更は現在の在庫にも反映されます。</p></Show>
  </Submit>;
}

function reminderTime(value: string) {
  const when = new Date(value);
  if (Number.isNaN(+when) || +when <= Date.now()) throw new ApiError(400,'未来の時刻を指定してください。');
  const offset = -when.getTimezoneOffset();
  const pad = (part: number) => String(part).padStart(2, '0');
  const local = `${when.getFullYear()}-${pad(when.getMonth()+1)}-${pad(when.getDate())}T${pad(when.getHours())}:${pad(when.getMinutes())}`;
  if (local !== value.slice(0,16)) throw new ApiError(400,'この日時をタイムゾーンで確認できません。');
  return local + ':00' + (offset < 0 ? '-' : '+') + pad(Math.floor(Math.abs(offset) / 60)) + ':' + pad(Math.abs(offset) % 60);
}

function DeadlineRow(props: Owner & {row: Deadline; refresh: () => void; editor: Editor}) {
  const id = () => props.row.candidate_entry_id;
  const endpoint = () => entries + '/' + ref(id());
  const zone = () => Intl.DateTimeFormat().resolvedOptions().timeZone;
  const disabled = () => !props.ctx.online || !!props.editor.active();
  return <article class={s.item}>
    <div class={[l.line,l.deadline]}>
      <time class={l.due} datetime={props.row.due_date}>{props.row.due_date}</time>
      <div class={l.name}>
        <strong>{props.row.label || props.row.subject_key}</strong>
        <div class={s.small}>
          {props.row.candidate_origin === 'agent_observation' ? 'エージェントの記録' : '本人入力'}
          <Show when={props.row.completed_on}>　完了日 {props.row.completed_on}</Show>
        </div>
      </div>
      <span class={s.badge}>{props.row.status === 'verified' ? '確認済み' : '未確認'}</span>
      <div class={s.row}>
        <button disabled={disabled()} onClick={e => props.editor.open('done'+id(),e.currentTarget)}>
          {props.row.completion_entry_id ? '完了日の訂正' : '完了'}
        </button>
        <button disabled={disabled()} onClick={e => props.editor.open('edit'+id(),e.currentTarget)}>訂正</button>
        <Show when={props.row.status === 'unverified'}>
          <Submit secondary ctx={props.ctx} label="この期限日を確認" done={props.refresh}
            disabled={!!props.editor.active() && props.editor.active() !== 'verify'+id()} onLock={busy=>props.editor.lock(busy ? 'verify'+id() : '')}
            prepare={() => ({path:endpoint() + '/verify',data:{confirmed_digest:props.row.confirm_digest}})} />
        </Show>
        <Show when={props.row.status === 'verified' && props.row.verified_entry_id && !props.row.completed_on && !props.row.needs_review.length}>
          <button class="outline" disabled={disabled()} onClick={e => props.editor.open('notify'+id(),e.currentTarget)}>通知を設定</button>
        </Show>
      </div>
    </div>
    <Show when={props.row.needs_review.length}><p role="alert">要確認　{summary(props.row.needs_review)}</p></Show>
    <Show when={props.editor.active() === 'done'+id()}>
      <Submit inline cancel={props.editor.cancel} ctx={props.ctx} label={props.row.completion_entry_id ? '完了日を訂正' : '完了を記録'}
        prepare={data => ({path:endpoint() + '/complete', data:{completed_on:required(data,'completed_on'),
          ...(props.row.completion_entry_id && {supersedes_entry_id:props.row.completion_entry_id})}})} done={props.refresh}>
        <label>完了日<SingleDateField label="完了日" name="completed_on" required defaultValue={props.row.completed_on ?? ''} /></label>
      </Submit>
    </Show>
    <Show when={props.editor.active() === 'edit'+id()}>
      <DeadlineInput current={props.row} ctx={props.ctx} done={props.refresh} cancel={props.editor.cancel} />
    </Show>
    <Show when={props.editor.active() === 'notify'+id()}>
      <Submit inline cancel={props.editor.cancel} ctx={props.ctx} label="通知の下書きを作成" done={() => props.ctx.navigate('personal','ledger','reminders')}
        prepare={form => {
          const data = {candidate_entry_id:id(), confirmed_digest:props.row.confirm_digest,
            remind_at:reminderTime(required(form,'time')),time_zone:zone()};
          return [{path:reminders + '/selections',data},{path:reminders + '/propose',data}];
        }}>
        <label>通知日時（{zone()}）<SingleDateField label="通知日時" withTime name="time" required /></label>
      </Submit>
    </Show>
  </article>;
}

function Records(props: Owner & {inventory: boolean}) {
  const [query,setQuery] = createSignal('');
  const [limit, setLimit] = createSignal(50);
  const term = createMemo(() => normalized(query()));
  const editor = createEditor();
  const request = createQuery<Schema['PersonalLedgerStateResponse']>(() => base + '/state');
  const data = createMemo(() => request.busy() || request.error() ? undefined : request.data());
  const matches = (row: Deadline | Inventory) => normalized(row.label || row.subject_key).includes(term());
  const orderedDeadlines = createMemo(() => props.inventory ? [] : [...(data()?.deadlines ?? [])].sort(inDueOrder));
  const orderedStock = createMemo(() => props.inventory ? [...(data()?.inventory ?? [])].sort((a,b) =>
    namesInJapanese.compare(a.label || a.subject_key, b.label || b.subject_key)) : []);
  const deadlines = createMemo(() => term() ? orderedDeadlines().filter(matches) : orderedDeadlines());
  const stock = createMemo(() => term() ? orderedStock().filter(matches) : orderedStock());
  const disabled = () => !data() || !props.ctx.online || !!editor.active();
  const items = () => props.inventory ? stock() : deadlines();
  function refresh() {
    editor.lock('');
    void request.reload();
  }
  return <>
    <div class={s.bar}>
      <div class={s.row}>
        <h2>{props.inventory ? '在庫' : '期限'}</h2>
        <Show when={data()}><span class={s.small} aria-live="polite">{items().length}件
          <Show when={!props.inventory && deadlines().length}>（未完了{deadlines().filter(row => !row.completed_on).length}件）</Show>
        </span></Show>
      </div>
      <div class={s.row}>
        <input type="search" name="filter" autocomplete="off" aria-label={props.inventory ? '品名を検索' : '期限を検索'}
          placeholder={props.inventory ? '品名で検索…' : '名称で検索…'} value={query()} disabled={!!editor.active()}
          onInput={e => {setQuery(e.currentTarget.value);setLimit(50);}} />
        <RefreshOnReturn blocked={!props.ctx.online || !!editor.active() || request.busy()} run={refresh}/>
        <button class="primary" disabled={disabled()} onClick={e => editor.open('new',e.currentTarget)}>
          <Icon name="add" />{props.inventory ? '品目を追加' : '期限を追加'}
        </button>
      </div>
    </div>
    <Show when={request.busy()}><p role="status" class={s.small}>読み込み中…</p></Show>
    <Show when={request.error()}><p role="alert">{request.error()}</p></Show>
    <Show when={editor.active() === 'new'}>
      <Show when={props.inventory} fallback={<DeadlineInput ctx={props.ctx} done={() => {setQuery('');refresh();}} cancel={editor.cancel} />}>
        <InventoryInput ctx={props.ctx} existing={data()?.inventory ?? []} done={() => {setQuery('');refresh();}} cancel={editor.cancel} />
      </Show>
    </Show>
    <section class={l.list}>
      <Show when={data() && !items().length && !editor.active()}>
        <p class={s.empty}>{query() ? '一致する項目はありません。' : props.inventory
          ? '在庫はありません。' : '期限はありません。'}</p>
      </Show>
      <Show when={props.inventory} fallback={
        <For each={deadlines().slice(0,limit())}>{row => <DeadlineRow ctx={props.ctx} row={row} refresh={refresh} editor={editor} />}</For>
      }>
        <For each={stock().slice(0,limit())}>{item =>
          <article class={s.item}>
            <div class={l.line}>
              <strong class={l.name}>{item.label || item.subject_key}</strong>
              <For each={item.balances}>{value =>
                <span class={l.balance}>{value.balance.toLocaleString('ja-JP')} {value.unit}</span>
              }</For>
              <For each={['purchase','consumption']}>{kind =>
                <button class="outline" disabled={disabled()} onClick={e => editor.open(kind+item.subject_key,e.currentTarget)}>
                  {labels[kind]}
                </button>
              }</For>
            </div>
            <Show when={item.needs_review.length}><p role="alert">要確認　{summary(item.needs_review)}</p></Show>
            <Show when={['purchase','consumption'].find(kind => editor.active() === kind+item.subject_key)} keyed>{kind =>
              <InventoryInput ctx={props.ctx} item={item} operation={kind} done={refresh} cancel={editor.cancel} />
            }</Show>
          </article>
        }</For>
      </Show>
    </section>
    <Show when={items().length > limit()}>
      <button class="outline" disabled={!!editor.active()} onClick={() => setLimit(value => value + 50)}>
        さらに表示（残り{items().length - limit()}件）
      </button>
    </Show>
  </>;
}

function Reminders(props: Owner) {
  return <Read<Schema['ReminderListResponse']> path={reminders + '?limit=100'}
    serviceMessage={error=>error.status===503?'現在、個人通知サービスを利用できません。通知の予約状況は未確認です。時間をおいて再試行してください。':undefined}>
    {(list,refresh) => <>
    <div class={s.bar}>
      <h2>個人通知　{list.items.length}件</h2>
      <RefreshOnReturn run={refresh}/>
    </div>
    <Show when={!list.delivery_available}><p role="status">現在、通知の予約は利用できません。</p></Show>
    <For each={list.items} fallback={<p class={s.empty}>通知の記録はありません。</p>}>{row =>
      <div class={s.item}>
        <strong>{row.title || row.label || row.subject_key}</strong>
        <div class={s.row}>
          <span>{labels[row.status] ?? row.status}</span>
          <span>{dateTime(row.remind_at)}</span>
          <Show when={row.status === 'awaiting_user_review' && row.delivery_available && list.delivery_available && row.confirmation_digest}>
            <Submit ctx={props.ctx} label="この日時で通知を予約" done={refresh}
              prepare={() => ({path:reminders + '/' + ref(row.draft_ref) + '/schedule', data:{confirmed_digest:row.confirmation_digest}})} />
          </Show>
          <Show when={['awaiting_user_review','scheduled','delivered'].includes(row.status)}>
            <Submit secondary ctx={props.ctx} label={row.status === 'delivered' ? '既読にする' : '通知を取り消す'} done={refresh}
              prepare={() => ({path:reminders + '/' + ref(row.draft_ref) + (row.status === 'delivered' ? '/ack' : '/cancel'),data:{}})} />
          </Show>
        </div>
      </div>
    }</For>
  </>}</Read>;
}

function History(props: Owner & { readOnly?:boolean }) {
  const [pages, setPages] = createSignal<number[]>([]);
  return <Read<Schema['PersonalLedgerEntriesResponse']>
    path={entries + '?limit=50' + (pages().length ? '&before_seq=' + pages().at(-1) : '')}>{(page,refresh) => {
    const editor = createEditor();
    const names = new Map(page.entries.filter(row => row.payload.label).map(row => [row.id,String(row.payload.label)]));
    return <>
      <For each={page.entries} fallback={<p class={s.empty}>履歴はありません。</p>}>{entry =>
        <article class={s.item}>
          <div class={l.line}>
            <div class={l.name}>
              <strong>{names.get(entry.id) || names.get(entry.refers_to_entry_id || entry.supersedes_entry_id || '') || entry.subject_key}</strong>
              <div class={s.small}>
                {entry.origin === 'agent_observation' ? 'エージェントの記録' : entry.origin === 'user_confirmed' ? '本人確認' : '本人入力'}
                {'　'}{dateTime(entry.recorded_at)}
              </div>
            </div>
            <span>{labels[entry.entry_type] ?? entry.entry_type}</span>
            <span>{String(entry.payload.due_date || entry.payload.completed_on || entry.payload.occurred_on || '')}</span>
            <Show when={entry.payload.quantity != null}>{String(entry.payload.quantity)} {String(entry.payload.unit)}</Show>
            <Show when={entry.superseded}><span class={s.small}>訂正済み</span></Show>
            <Show when={!props.readOnly && !entry.superseded && entry.entry_type !== 'void'}>
              <Show when={entry.ledger === 'inventory'}>
                <button class="outline" disabled={!props.ctx.online || !!editor.active()}
                  onClick={e => editor.open(entry.id,e.currentTarget)}>訂正</button>
              </Show>
              <Submit secondary ctx={props.ctx} label="取消" confirm="この記録を取り消しますか？　履歴は残ります。" done={refresh}
                disabled={!!editor.active() && editor.active() !== 'void'+entry.id} onLock={busy=>editor.lock(busy ? 'void'+entry.id : '')}
                prepare={() => ({path:entries,data:{entry_type:'void',ledger:entry.ledger,subject_key:entry.subject_key,
                  supersedes_entry_id:entry.id,payload:{}}})} />
            </Show>
          </div>
          <Show when={entry.payload.note}><p>{String(entry.payload.note)}</p></Show>
          <Show when={editor.active() === entry.id}>
            <InventoryInput entry={entry} ctx={props.ctx} done={refresh} cancel={editor.cancel} />
          </Show>
        </article>
      }</For>
      <Show when={pages().length || page.next_before_seq}>
        <div class={s.row}>
          <button class="outline" disabled={!!editor.active() || !pages().length} onClick={() => setPages(p => p.slice(0,-1))}>前へ</button>
          <button class="outline" disabled={!!editor.active() || !page.next_before_seq} onClick={() => setPages(p => [...p,page.next_before_seq!])}>次へ</button>
        </div>
      </Show>
    </>;
  }}</Read>;
}

export function Ledger(props: Owner) {
  const tab = () => props.ctx.route.sub || 'deadline';
  return <>
    <Show when={tab()==='overview'}>
      <Read<Schema['PersonalLedgerStateResponse']> path={base+'/state'}>{data=>
        <div class={s.columns}>
          <section>
            <div class={s.bar}><h2>期限　{data.deadlines.length}件</h2>
              <button class="outline" onClick={()=>props.ctx.navigate('personal','ledger','deadline')}>期限を管理</button>
            </div>
            <For each={[...data.deadlines].sort(inDueOrder)} fallback={<p class={s.empty}>登録された期限はありません。</p>}>{item=>
              <div class={s.item}><strong>{item.label || item.subject_key}</strong>
                <p>{item.due_date}　{item.completed_on?'完了':item.status==='verified'?'確認済み':'未確認'}</p>
                <Show when={item.needs_review.length}><p role="alert">{summary(item.needs_review)}</p></Show>
              </div>}
            </For>
          </section>
          <section>
            <div class={s.bar}><h2>在庫　{data.inventory.length}件</h2>
              <button class="outline" onClick={()=>props.ctx.navigate('personal','ledger','inventory')}>在庫を管理</button>
            </div>
            <For each={data.inventory} fallback={<p class={s.empty}>在庫の記録はありません。</p>}>{item=>
              <div class={s.item}><strong>{item.label || item.subject_key}</strong>
                <For each={item.balances}>{value=><span>{value.balance} {value.unit}</span>}</For>
                <Show when={item.needs_review.length}><p role="alert">{summary(item.needs_review)}</p></Show>
              </div>}
            </For>
          </section>
        </div>}
      </Read>
      <div class={s.bar}><h2>変更履歴</h2>
        <button class="outline" onClick={()=>props.ctx.navigate('personal','ledger','history')}>訂正と取消</button>
      </div>
      <History ctx={props.ctx} readOnly/>
    </Show>
    <Show when={tab() === 'drafts'}><Drafts ctx={props.ctx} /></Show>
    <Show when={tab() === 'history'}><h2>台帳履歴</h2><History ctx={props.ctx} /></Show>
    <Show when={tab() === 'reminders'}><Reminders ctx={props.ctx} /></Show>
    <Show when={tab() === 'deadline'}><Records ctx={props.ctx} inventory={false} /></Show>
    <Show when={tab() === 'inventory'}><Records ctx={props.ctx} inventory /></Show>
  </>;
}
