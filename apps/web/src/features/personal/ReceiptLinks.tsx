import { createSignal, For, Show } from 'solid-js';
import { Read } from '../../shell/Read';
import { amount, base, RowReview } from './Amount';
import { ref, Submit, type Owner, type Schema } from './Owner';
import s from './personal.module.css';

type Link = Owner & {
  batch: string;
  row: Schema['FinanceImportRowOut'];
  refresh: () => void;
};

function LinkAction(props: Link & {receipt: string; unlink?: boolean}) {
  const endpoint = () => base + '/imports/' + ref(props.batch) + '/rows/' + props.row.line_no +
    (props.unlink ? '/receipt-unlink' : '/receipt-link');
  const [check, setCheck] = createSignal<Schema['FinanceReceiptLinkPreviewOut']>();
  const title = () => props.unlink ? 'レシートの関連を解除' : 'レシートを関連付ける';
  return <Show keyed when={check()} fallback={
    <Submit<Schema['FinanceReceiptLinkPreviewOut']> ctx={props.ctx} label={title()} secondary
      prepare={() => ({path: endpoint() + '/preview',preview:true,data:{receipt_candidate_ref:props.receipt}})}
      verify={result => result.batch_ref === props.batch && result.line_no === props.row.line_no && result.effective_amount_change === false}
      done={setCheck} />
  }>{preview =>
    <Submit<Schema['FinanceReceiptLinkOut']> ctx={props.ctx} label="出典の変更を確定" cancel={() => setCheck()}
      prepare={() => ({path:endpoint(),data:{receipt_candidate_ref:props.receipt,confirmed_digest:preview.confirmed_digest,owner_confirmed:true}})}
      verify={result => result.batch_ref === props.batch && result.line_no === props.row.line_no}
      done={props.refresh}>
      <RowReview row={preview.row} />
      <p class={s.small}>明細の金額は変わりません。出典の履歴は残ります。</p>
      <label class={s.check}><input type="checkbox" required />{title()}操作を確認しました</label>
    </Submit>
  }</Show>;
}

export function ReceiptLinks(props: Link) {
  return <>
    <For each={props.row.match.candidates.filter(match => match.kind === 'receipt' && match.receipt_candidate_ref)}>{candidate =>
      <div class={s.entry}>
        <div>レシート候補　{candidate.occurred_on}　{amount(candidate.amount_minor,candidate.currency)}
          <p class={s.small}>{candidate.description}　{candidate.receipt_candidate_ref?.slice(-8)}</p>
        </div>
        <LinkAction ctx={props.ctx} batch={props.batch} row={props.row} refresh={props.refresh} receipt={candidate.receipt_candidate_ref!} />
      </div>
    }</For>
    <Read<Schema['FinanceEntrySourcePage']> path={base + '/entries/' + ref(props.row.row_ref) + '/sources'}>{page =>
      <For each={page.sources.filter(doc => doc.kind === 'receipt' && doc.current && doc.receipt_candidate_ref)}>{doc =>
        <div class={s.entry}>
          <div>関連付け済み　{doc.mime_type}　{doc.receipt_candidate_ref?.slice(-8)}</div>
          <LinkAction ctx={props.ctx} batch={props.batch} row={props.row} refresh={props.refresh} receipt={doc.receipt_candidate_ref!} unlink />
        </div>
      }</For>
    }</Read>
  </>;
}
