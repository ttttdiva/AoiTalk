import { createMemo, createSignal, For, Match, Show, Switch } from 'solid-js';
import { MonthField } from '../../DateField';
import { ApiError } from '../../platform';
import { Read } from '../../shell/Read';
import { Submit, ref, type Owner, type Schema } from './Owner';
import { amount, base, readRow, RowInput, RowReview } from './Amount';
import { Household } from './household/Household';
import { Imports } from './Imports';
import { Receipts } from './Receipts';
import s from './personal.module.css';

type Entry = Schema['FinanceEntryOut'];
type Preview = Schema['FinanceEntryPreviewResponse'] | Schema['FinanceEntryCorrectionPreviewOut'];
const entries = base + '/entries';
const datasets = base + '/datasets';
const tabs = {household:'家計簿',import:'CSV取込',receipts:'レシート',entries:'取込明細',summary:'確定集計'};
function EntryForm(props: Owner & {entry: Entry | null; done: () => void; close: () => void}) {
  const [review, setReview] = createSignal<Preview>();
  const [draft, setDraft] = createSignal<Record<string,unknown>>(() => props.entry ?? {kind:'expense'});
  const path = () => props.entry ? entries + '/' + ref(props.entry.row_ref) + '/correction' : entries;
  let changes: Record<string,unknown> = {};
  function preview(data: FormData) {
    const current = props.entry;
    const row = readRow(data);
    setDraft(row);
    if (current) {
      changes = Object.fromEntries(Object.entries(row).filter(([k,v]) => v !== (current[k as keyof Entry] ?? null)));
      if (!Object.keys(changes).length) throw new ApiError(400,'変更する項目を入力してください。');
      return {path:path() + '/preview', data:{row:changes}, preview:true};
    }
    return {path:entries + '/preview',data:{row:{...row,row_ref:crypto.randomUUID()},source:null},preview:true};
  }
  return <div class={s.item}>
    <h3>{props.entry ? '明細の訂正' : '明細を追加'}</h3>
    <Show keyed when={review()} fallback={
      <Submit<Preview> ctx={props.ctx} label="入力内容を確認" prepare={preview} done={setReview} cancel={props.close}>
        <RowInput row={draft()} />
      </Submit>
    }>{result =>
      <Submit ctx={props.ctx} label={props.entry ? '訂正を確定' : '明細を確定'} done={props.done}
        cancel={() => setReview()} prepare={() => ({
          path:path(),data:{
            ...(props.entry ? {row:changes} : {row:result.row,source:null}),
            owner_confirmed:true, confirmed_digest:result.confirmed_digest,
          },
        })}>
        <RowReview row={result.row} />
        <Show when={'additional_sources' in result}>
          <p class={s.small}>元の明細と出典は履歴に残ります。</p>
        </Show>
        <label class={s.check}><input type="checkbox" required />この内容を確認しました</label>
      </Submit>
    }</Show>
  </div>;
}

function EntryList(props: Owner & {data: Entry[]; refresh: () => void}) {
  const [edit, setEdit] = createSignal<Entry | null>();
  const [source, setSource] = createSignal('');
  const [query, setQuery] = createSignal('');
  const visible = createMemo(() => {
    const needle = query().trim().toLowerCase();
    return props.data.filter(row => [row.occurred_on,row.description,row.memo,row.category,row.account_alias].some(text =>
      text?.toLowerCase().includes(needle)));
  });
  return <Show when={edit() === undefined} fallback={
    <EntryForm ctx={props.ctx} entry={edit() ?? null} close={() => setEdit()} done={() => {setEdit(); props.refresh();}} />
  }>
    <div class={s.bar}>
      <input type="search" aria-label="明細を検索" placeholder="日付・内容・口座を検索"
        value={query()} onInput={e => setQuery(e.currentTarget.value)} />
      <span class={s.small}>{visible().length}件</span>
      <button class="primary" disabled={!props.ctx.online} onClick={() => setEdit(null)}>明細を追加</button>
    </div>
    <Show when={props.data.length === 1000}><p class={s.small}>最新の1,000件を表示しています。</p></Show>
    <For each={visible()} fallback={<p class={s.empty}>該当する明細はありません。</p>}>{entry =>
      <div class={s.item}>
        <div class={s.entry}>
          <div>
            <strong>{entry.description || entry.category || '未分類'}</strong>
            <div class={s.small}>{entry.occurred_on}　{entry.account_alias}　{entry.category}</div>
            <p>{entry.memo}</p>
          </div>
          <strong>{entry.kind === 'income' ? '収入' : '支出'}　{amount(entry.amount_minor,entry.currency)}</strong>
          <button class="outline" onClick={() => setSource(source() === entry.row_ref ? '' : entry.row_ref)}>出典</button>
          <button class="outline" disabled={!props.ctx.online} onClick={() => setEdit(entry)}>訂正</button>
        </div>
        <Show when={source() === entry.row_ref}>
          <Read<Schema['FinanceEntrySourcePage']> path={entries + '/' + ref(entry.row_ref) + '/sources'}>{result =>
            <For each={result.sources} fallback={<p class="muted">関連資料はありません。</p>}>{doc =>
              <p>{doc.kind === 'receipt' ? 'レシート' : doc.kind === 'statement_csv' ? '取込CSV' : '資料'}
               　{doc.mime_type}　{doc.source_ref.slice(-8)}　{doc.current ? '現行' : '履歴'}</p>
            }</For>
          }</Read>
        </Show>
      </div>
    }</For>
  </Show>;
}

function Summary(props: Owner) {
  const [dataset, setDataset] = createSignal('');
  const [month, setMonth] = createSignal('');
  const [create, setCreate] = createSignal(false);
  return <Read<Schema['FinanceDatasetPage']> path={datasets + '?limit=100'}>{(list, refresh) => <>
    <div class={s.bar}><h2>集計対象</h2>
      <button class="outline" disabled={!props.ctx.online} onClick={() => setCreate(true)}>明細を選択</button>
    </div>
    <Show when={create()}>
      <Read<Schema['FinanceEntryPage']> path={entries + '?limit=1000'}>{page =>
        <Submit<Schema['FinanceDatasetOut']> ctx={props.ctx} label="選んだ明細で集計対象を作成" cancel={() => setCreate(false)}
          prepare={data => {
            const row_refs = data.getAll('entry');
            if (!row_refs.length) throw new ApiError(400,'集計する明細を選択してください。');
            return {path:datasets + '/accept',data:{row_refs,owner_confirmed:true}};
          }} done={result => {setCreate(false); setDataset(result.dataset_ref); refresh();}}>
          <div class={s.options}>
            <For each={page.entries}>{entry =>
              <label class={s.check}><input type="checkbox" name="entry" value={entry.row_ref} />{entry.occurred_on}　
                {entry.account_alias}　{entry.description || entry.category}　{entry.kind === 'income' ? '収入' : '支出'}　
                {amount(entry.amount_minor,entry.currency)}</label>
            }</For>
          </div>
          <label class={s.check}><input required type="checkbox" />選択した明細を確認しました</label>
        </Submit>
      }</Read>
    </Show>
    <div class={s.row}>
      <label>集計対象<select value={dataset()} onChange={e => setDataset(e.currentTarget.value)}>
        <option value="">確認済みの集計対象を選択</option>
        <For each={list.datasets}>{item => <option value={item.dataset_ref} selected={item.dataset_ref === dataset()}>
          {item.member_count}件　{item.dataset_ref.slice(-8)}{item.complete ? '' : '（一部未確認）'}
        </option>}</For>
      </select></label>
      <label>対象月<MonthField label="対象月" value={month()} onChange={setMonth} /></label>
    </div>
    <Show when={dataset() && month()}>
      <Read<Schema['FinanceSummaryResponse']> path={datasets + '/' + ref(dataset()) + '/summary?month=' + encodeURIComponent(month())}>{report => <>
        <For each={report.totals} fallback={<p class={s.empty}>対象月の記録はありません。</p>}>{total =>
          <div class={s.entry}>
            <strong>{total.currency}　{total.record_count}件</strong>
            <span>収入　{amount(total.income_minor,total.currency)}</span>
            <span>支出　{amount(total.expense_minor,total.currency)}</span>
          </div>
        }</For>
        <Show when={report.duplicate_candidates.length}><p role="alert">重複の可能性がある明細 {report.duplicate_candidates.length}件</p></Show>
        <Show when={report.needs_review.length}><p role="alert">{report.needs_review.join('、')}</p></Show>
      </>}</Read>
    </Show>
  </>}</Read>;
}

export function Finance(props: Owner) {
  const tab = () => {
    const sub = props.ctx.route.sub;
    return sub && sub in tabs ? sub : 'household';
  };
  return <>
    <div class={s.switches} role="group" aria-label="家計簿メニュー">
      <For each={Object.entries(tabs)}>{([key,label]) =>
        <button aria-pressed={tab() === key ? 'true' : 'false'}
          onClick={() => props.ctx.navigate('personal','finance',key === 'household' ? undefined : key)}>{label}</button>
      }</For>
    </div>
    <Switch fallback={<Household ctx={props.ctx} />}>
      <Match when={tab() === 'entries'}>
        <Read<Schema['FinanceEntryPage']> path={entries + '?limit=1000'}>{(page, refresh) =>
          <EntryList ctx={props.ctx} data={page.entries} refresh={refresh} />
        }</Read>
      </Match>
      <Match when={tab() === 'summary'}><Summary ctx={props.ctx} /></Match>
      <Match when={tab() === 'import'}><Imports ctx={props.ctx} /></Match>
      <Match when={tab() === 'receipts'}><Receipts ctx={props.ctx} /></Match>
    </Switch>
  </>;
}
