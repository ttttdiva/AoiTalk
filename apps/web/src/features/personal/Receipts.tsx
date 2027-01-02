import { createMemo, createSignal, For, Show } from 'solid-js';
import { Read } from '../../shell/Read';
import { amount, base, readRow, RowInput, RowReview } from './Amount';
import { Submit, ref, type Owner, type Schema } from './Owner';
import s from './personal.module.css';

const receipts = base + '/receipts';
const candidates = receipts + '/candidates';
type Source = Schema['ReceiptSourceOut'];
type Candidate = Schema['ReceiptCandidateOut'];
type Preview = Schema['ReceiptConfirmationPreviewOut'];
function CandidateForm(props: Owner & {candidate: Candidate; refresh: () => void}) {
  const endpoint = () => candidates + '/' + ref(props.candidate.candidate_ref);
  const [preview, setPreview] = createSignal<Preview>();
  const [draft, setDraft] = createSignal<Record<string, unknown>>(() => ({
    ...Object.fromEntries(Object.entries(props.candidate.fields).map(([name, field]) =>
      [name, field && typeof field === 'object' && 'value' in field ? field.value : ''])),
    kind:'expense',
  }));
  const [error, setError] = createSignal('');
  const request = () => ({revision:props.candidate.revision, candidate_digest:props.candidate.confirmed_digest});
  function prepare(data: FormData) {
    const {occurred_on,kind,amount_minor,currency,account_alias,category} = readRow(data);
    const row = {occurred_on,kind,amount_minor,currency,account_alias,category};
    setDraft(row);
    return {path:endpoint() + '/confirmation-preview',preview:true,data:{...request(),row}};
  }
  function review(result: Preview) {
    const source = props.candidate.source;
    if (result.candidate_ref !== props.candidate.candidate_ref || result.revision !== props.candidate.revision ||
        result.source.source_ref !== source.source_ref || result.source.source_sha256 !== source.source_sha256) {
      setError('資料か候補が変わりました。再読込して確認してください。');
      return;
    }
    setError('');
    setPreview(result);
  }
  return <>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={props.candidate.source_text}>
      <details><summary>読み取り結果</summary><pre>{props.candidate.source_text}</pre></details>
    </Show>
    <Show when={props.candidate.needs_review.length}>
      <p class={s.small}>要確認　{props.candidate.needs_review.join('、')}</p>
    </Show>
    <Show keyed when={preview()} fallback={
      <Submit<Preview> ctx={props.ctx} label="レシートの内容を確認" prepare={prepare} done={review}>
        <RowInput row={draft()} short />
      </Submit>
    }>{check =>
      <Submit<Schema['ReceiptCandidateAcceptanceOut']> ctx={props.ctx} label="明細として確定" cancel={() => setPreview()}
        verify={result => result.candidate_ref === props.candidate.candidate_ref && result.status === 'accepted'}
        prepare={data => ({path:endpoint() + '/confirm',data:{
          ...request(),row:draft(),confirmed_digest:check.confirmed_digest,owner_confirmed:true,duplicate_confirmed:data.has('duplicate'),
        }})} done={props.refresh}>
        <RowReview row={check.row} />
        <Show when={check.duplicate_scan_incomplete}><p role="alert">重複の照合は完了していません。</p></Show>
        <Show when={check.possible_duplicate || check.duplicate_scan_incomplete}>
          <label class={s.check}><input required type="checkbox" name="duplicate" />重複の可能性を確認し、別の明細として登録します</label>
        </Show>
        <label class={s.check}><input required type="checkbox" />レシートの内容を確認しました</label>
      </Submit>
    }</Show>
  </>;
}

function SourcePanel(props: Owner & {source: Source}) {
  const [note, setNote] = createSignal('');
  return <Read<Candidate[]> path={candidates + '?source_ref=' + ref(props.source.source_ref) + '&limit=50'}>{(items,refresh) =>
    <Show when={items.length > 0} fallback={<>
      <Submit<Schema['ReceiptCandidateProposalOut']> ctx={props.ctx} label="読み取り候補を作成"
        prepare={() => ({path:candidates,data:{source_ref:props.source.source_ref,source_sha256:props.source.source_sha256}})}
        done={response => {
          if (response.status === 'candidate_needs_review' && response.candidate_ref) refresh();
          else setNote(response.status === 'processor_unavailable' ? '現在、読み取りは利用できません。' : '候補を読み取れませんでした。資料を確認してください。');
        }} />
      <Show when={note()}><p role="status">{note()}</p></Show>
    </>}>
      <For each={items}>{candidate =>
        <div class={s.item}>
          <Show when={candidate.source.source_ref === props.source.source_ref &&
            candidate.source.source_sha256 === props.source.source_sha256} fallback={<p role="alert">元資料が変わりました。</p>}>
            <Show when={candidate.status === 'pending'} fallback={
              <p>確定済み　{candidate.accepted_row && amount(candidate.accepted_row.amount_minor, candidate.accepted_row.currency)}</p>}>
              <CandidateForm ctx={props.ctx} candidate={candidate} refresh={refresh} />
            </Show>
          </Show>
        </div>
      }</For>
    </Show>
  }</Read>;
}

export function Receipts(props: Owner) {
  const [active, setActive] = createSignal('');
  return <Read<Source[]> path={receipts + '/sources'}>{items => {
    const selected = createMemo(() => items.find(item => item.source_ref === active()));
    return <>
      <h2>レシート</h2>
      <Show when={items.length} fallback={<p class={s.empty}>読み取れる資料はありません。</p>}>
        <label>資料<select value={active()} onChange={e => setActive(e.currentTarget.value)}>
          <option value="">資料を選択</option>
          <For each={items}>{item => <option value={item.source_ref}>
            {item.mime_type}　{item.byte_size.toLocaleString('ja-JP')} バイト　{item.source_ref.slice(-8)}
          </option>}</For>
        </select></label>
        <Show keyed when={selected()}>{item => <SourcePanel source={item} ctx={props.ctx} />}</Show>
      </Show>
    </>;
  }}</Read>;
}
