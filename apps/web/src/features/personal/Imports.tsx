import { createMemo, createSignal, For, Show } from 'solid-js';
import { ApiError } from '../../platform';
import { Read } from '../../shell/Read';
import { ReceiptLinks } from './ReceiptLinks';
import { amount, base, readRow, RowInput, RowReview } from './Amount';
import { Submit, field, ref, required, type Owner, type Schema } from './Owner';
import s from './personal.module.css';

const path = base + '/imports';
const columns = {date:'日付',description:'内容',amount:'金額',deposit:'入金額',withdrawal:'出金額',account:'口座',category:'分類',memo:'メモ'};
const statuses: Record<string,string> = {
  new:'新規', needs_review:'要修正', excluded:'除外', registered:'登録済み', already_registered:'別の取込で登録済み',
  likely_duplicate:'重複の疑いが高い', possible_duplicate:'重複の可能性',
};
type Batch = Schema['FinanceImportBatchOut'];
type Row = Schema['FinanceImportRowOut'];
type Selection = Schema['FinanceImportSelection'];
type Review = Schema['FinanceImportRegisterPreviewOut'];

async function encodeFile(file: File) {
  if (!file.size) throw new ApiError(400,'空でないCSVを選択してください。');
  const bytes = new Uint8Array(await file.arrayBuffer());
  let text = '';
  for (let n=0;n<bytes.length;n+=16384) text += String.fromCharCode(...bytes.subarray(n,n+16384));
  return btoa(text);
}

function Upload(props: Owner & {open: (batch: string) => void}) {
  const [mapping, setMapping] = createSignal<Batch>();
  const [error, setError] = createSignal('');
  async function prepare(data: FormData) {
    const file = data.get('csv');
    if (!(file instanceof File)) throw new ApiError(400,'CSVを選択してください。');
    const column_map = Object.fromEntries(Object.keys(columns).flatMap(key => field(data,key) ? [[key,field(data,key)]] : []));
    return {path,data:{
      file_name:file.name,content_base64:await encodeFile(file), provider:field(data,'provider'),
      default_account_alias:field(data,'default') || null, column_map:Object.keys(column_map).length ? column_map : null,
    }};
  }
  return <Submit<Batch> ctx={props.ctx} label={mapping() ? '列の対応を適用' : 'CSVを読み込む'} prepare={prepare}
    done={response => {
      if (response.needs_mapping) setMapping(response);
      else if (response.batch_ref) props.open(response.batch_ref);
      else setError('取込結果を確認できません。取込履歴を確認してください。');
    }}>
    <div class={s.row}>
      <label>CSVファイル<input type="file" name="csv" accept=".csv,text/csv" required onChange={() => {
        setMapping(); setError('');
      }} /></label>
      <label>形式<select name="provider" onChange={() => setMapping()}>
        <option value="auto">自動判定</option>
        <option value="mf_me_csv">マネーフォワード ME</option>
        <option value="moneytree_csv">Moneytree</option>
      </select></label>
      <label>既定の口座別名<input name="default" maxlength={64} /></label>
    </div>
    <Show when={mapping()} keyed>{batch => <>
      <p>列の対応を確認してください。不足している項目　{batch.missing_fields.map(key => columns[key as keyof typeof columns] ?? key).join('、')}</p>
      <div class={s.columns}>
        <For each={Object.entries(columns)}>{([key,label]) =>
          <label>{label}<select name={key}>
            <option value="">未指定</option>
            <For each={batch.headers}>{header => <option value={header} defaultSelected={batch.column_map[key] === header}>{header}</option>}</For>
          </select></label>
        }</For>
      </div>
    </>}</Show>
    <Show when={error()}><p role="alert">{error()}</p></Show>
  </Submit>;
}

function ReviewTable(props: Owner & {batch: string; page: Schema['FinanceImportRowPage']; refresh: () => void}) {
  const [active, setActive] = createSignal(0);
  const [checked, setChecked] = createSignal<Record<number,Selection>>({});
  const [review, setReview] = createSignal<Review>();
  const [error, setError] = createSignal('');
  const [filter, setFilter] = createSignal('');
  const endpoint = () => path + '/' + ref(props.batch);
  const rows = createMemo(() => props.page.rows.filter(row => !filter() || row.status === filter()));
  const selections = createMemo(() => Object.values(checked()).sort((a,b) => a.line_no-b.line_no));
  function choose(row: Row, form: FormData) {
    const selection = {line_no: row.line_no, row:readRow(form),duplicate_confirmed:form.has('duplicate')};
    setChecked(prev => ({...prev,[row.line_no]:selection}));
    setActive(0);
    setError('');
  }
  function uncheck(line: number) {
    setChecked(prev => {
      const next = {...prev};
      delete next[line];
      return next;
    });
  }
  let requested: Selection[] = [];
  const [requiredLines, setRequiredLines] = createSignal<number[]>([]);
  function validate(result: Review) {
    if (JSON.stringify(requested) !== JSON.stringify(selections()) || result.batch_ref !== props.batch || result.rows.length !== selections().length
      || new Set(result.rows.map(row => row.line_no)).size !== selections().length
      || result.rows.some(row => !checked()[row.line_no])) {
      setError('選択した行と確認結果が一致しません。再読込してください。');
      return;
    }
    setError('');
    setRequiredLines(result.rows.filter(row => row.duplicate_required).map(row => row.line_no));
    setReview(result);
  }
  return <>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show keyed when={review()} fallback={<>
      <div class={s.bar}>
        <select aria-label="明細状態" onChange={e => setFilter(e.currentTarget.value)}>
          <option value="">すべての行</option>
          <For each={Object.entries(statuses)}>{([key,label]) => <option value={key}>{label}</option>}</For>
        </select>
        <Submit<Review> ctx={props.ctx} label={`選択した${selections().length}件を確認`} disabled={!selections().length}
          prepare={() => {
            requested = selections();
            return {path:endpoint() + '/register/preview',preview:true,data:{selections:requested}};
          }} done={validate} />
      </div>
      <For each={rows()} fallback={<p class={s.empty}>該当する行はありません。</p>}>{row =>
        <div class={s.item}>
          <div class={s.entry}>
            <div>
              <strong>{row.line_no}行　{String(row.proposal.occurred_on ?? '')}　{String(row.proposal.description ?? '')}</strong>
              <p class={s.small}>{statuses[row.status] || row.status}　{String(row.proposal.account_alias ?? '')}</p>
            </div>
            <span>{row.signed_amount == null ? '金額未確定' : amount(row.signed_amount,String(row.proposal.currency ?? 'JPY'))}</span>
            <Show when={checked()[row.line_no]}>
              <button class="outline" onClick={() => uncheck(row.line_no)}>選択を外す</button>
            </Show>
            <button class="outline" onClick={() => setActive(active() === row.line_no ? 0 : row.line_no)}>
              {active() === row.line_no ? '閉じる' : '詳細'}
            </button>
          </div>
          <Show when={active() === row.line_no}>
            <Read<Schema['FinanceSourceTextOut']> path={endpoint() + '/rows/' + row.line_no + '/source'}>{source =>
              <pre>{source.text}</pre>
            }</Read>
            <Show when={row.decision === 'registered'}>
              <ReceiptLinks ctx={props.ctx} batch={props.batch} row={row} refresh={props.refresh} />
            </Show>
            <Show when={row.review_reasons.length}>
              <p class={s.small}>要確認　{row.review_reasons.join('、')}</p>
            </Show>
            <Show when={row.selectable && row.status !== 'excluded' && !row.decision}>
              <form class={s.form} onSubmit={e => {
                e.preventDefault();
                try {choose(row, new FormData(e.currentTarget));}
                catch (reason) {setError(reason instanceof ApiError ? reason.message : '入力内容を確認してください。');}
              }}>
                <RowInput row={checked()[row.line_no]?.row ?? row.proposal} />
                <For each={row.match.candidates}>{candidate =>
                  <p class={s.small}>照合候補　{candidate.occurred_on}　{candidate.description}　{candidate.account_alias}</p>
                }</For>
                <Show when={row.status === 'likely_duplicate' || row.status === 'possible_duplicate' || requiredLines().includes(row.line_no)}>
                  <label class={s.check}><input type="checkbox" name="duplicate" required defaultChecked={checked()[row.line_no]?.duplicate_confirmed ?? false} />
                    重複の可能性を確認し、別の明細として登録します</label>
                </Show>
                <button class="outline" type="submit">登録対象に追加</button>
              </form>
            </Show>
            <Show when={!row.decision}>
              <Submit secondary ctx={props.ctx} label="この行を除外" done={props.refresh} confirm="取込対象から外しますか？"
                prepare={data => ({path:endpoint() + '/rows/' + row.line_no + '/exclude',data:{reason:required(data,'reason')}})}>
                <label>除外理由<input required name="reason" maxlength={200} /></label>
              </Submit>
            </Show>
          </Show>
        </div>
      }</For>
    </>}>{check =>
      <Submit<Schema['FinanceImportRegisterOut']> ctx={props.ctx} label="確認した明細を登録" done={props.refresh}
        disabled={check.rows.some(row => row.duplicate_required && !row.duplicate_confirmed)} cancel={() => setReview()}
        prepare={() => ({path:endpoint() + '/register',data:{
          confirmation_digest:check.confirmation_digest,owner_confirmed:true,selections:requested,
        }})}>
        <For each={check.rows}>{row => <div>
          <strong>{row.line_no}行</strong><RowReview row={row.row} />
          <Show when={row.duplicate_required && !row.duplicate_confirmed}>
            <p role="alert">この行は重複の確認が必要です。詳細に戻って別の明細か確認してください。</p>
          </Show>
        </div>}</For>
        <label class={s.check}><input required type="checkbox" />選択した明細をすべて確認しました</label>
      </Submit>
    }</Show>
  </>;
}

export function Imports(props: Owner) {
  const [batch, setBatch] = createSignal('');
  const [page, setPage] = createSignal(0);
  function open(id: string) { setBatch(id); setPage(0); }
  return <>
    <h2>取引明細の取込</h2>
    <Show keyed when={batch()} fallback={<>
      <Upload ctx={props.ctx} open={open} />
      <h3>取込履歴</h3>
      <Read<Schema['FinanceImportBatchPage']> path={path + '?limit=50'}>{list =>
        <For each={list.batches} fallback={<p class={s.empty}>まだファイルはありません。</p>}>{item =>
          <div class={s.entry}>
            <div><strong>{item.file_name}</strong><p class={s.small}>全{item.row_count}行　登録{item.registered_count}件　除外{item.excluded_count}件</p></div>
            <button class="outline" onClick={() => open(item.batch_ref)}>明細を確認</button>
          </div>
        }</For>
      }</Read>
    </>}>{id => <>
      <button class="outline" onClick={() => open('')}>取込履歴へ戻る</button>
      <Read<Schema['FinanceImportRowPage']> path={path + '/' + ref(id) + '/rows?limit=100&offset=' + page()*100}>{(data,refresh) => <>
        <Show when={data.total > 100}>
          <div class={s.row}>
            <button disabled={!page()} onClick={() => setPage(n => n-1)}>前へ</button>
            <p>{page()+1} / {Math.ceil(data.total/100)}ページ　登録対象はページ内で選択</p>
            <button disabled={(page()+1)*100 >= data.total} onClick={() => setPage(n => n+1)}>次へ</button>
          </div>
        </Show>
        <ReviewTable ctx={props.ctx} page={data} refresh={refresh} batch={id} />
      </>}</Read>
    </>}</Show>
  </>;
}
