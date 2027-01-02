import { createMemo, createSignal, For, Show } from 'solid-js';
import { ApiError } from '../../../platform';
import { action, createGuard, createQuery } from '../../operations/async';
import { command, confirmed, mediaItem, sourceUrl } from './business';
import { date, type Schema } from '../../operations/domain';
import { checkVariant, digest, lines, type Account, type Variant } from '../sns/media';
import type { Binding } from '../sns/Assets';
import { ActionState, ReadState } from '../../operations/shared';
import css from '../sns/sns.module.css';

type Check = Schema['AssessmentCheckRequest'];
type Qa = Schema['QaResultCreateRequest'];
type Rights = Schema['RightsRecordCreateRequest'];
type Entry = Schema['RightsRecordResponse'] | Schema['QaResultResponse'];
export type Revision = Binding & { version:Variant; account:Account; reload:()=>void };

export function evidence(value:string): NonNullable<Qa['evidence']> {
  return lines(value).map(raw => {
    const sha = raw.replace(/^sha256:/i,'').toLowerCase();
    if (digest(sha)) return { type:'artifact' as const,sha256:sha,mime_type:'application/octet-stream',label:null,note:null };
    const url = sourceUrl(raw);
    if (!url) throw new ApiError(400,'根拠には有効な URL または SHA-256 を指定してください。');
    return { type:'url' as const,url,label:null,note:null };
  });
}
export function assessmentChecks(result:string,checks:Check[]) {
  const chosen = checks.filter(row => row.code.trim()).map(row=>({...row,code:row.code.trim()}));
  if (['passed','cleared'].includes(result) && (!chosen.length || chosen.some(row=>row.status !== 'passed') ||
    checks.some(row => !row.code.trim() && row.status !== 'not_run'))) {
    throw new ApiError(400,'確認した項目を入力し、すべての結果を確認してください。');
  }
  return chosen;
}

const choices = {
  qa:[['review_required','要確認'],['passed','合格'],['failed','不合格']],
  rights:[['review_required','要確認'],['cleared','権利確認済み'],['blocked','利用不可']],
} as const;
const initial = (): Check => ({code:'',status:'not_run',mandatory:true,message:null});
const outcome = (result:string) => ({review_required:'要確認',passed:'合格',failed:'不合格',cleared:'権利確認済み',blocked:'利用不可'}[result] ?? result);

export function Assessment(props:Revision & {kind:'qa'|'rights'}) {
  const changes = action();
  const send = command();
  const [checks, setChecks] = createSignal<Check[]>([initial()]);
  const [dirty,setDirty] = createSignal(false);
  const kind = () => props.kind === 'qa' ? '品質':'権利';
  const path = createMemo(() => mediaItem('content-variant-revisions',props.version.id)+'/'+props.kind);
  const data = createQuery<Entry[]>(path);
  const valid = createMemo(() => checkVariant(props.version,props.content,props.account,props.scope));
  createGuard(() => props.screen,dirty,changes.busy);
  function update(index:number, patch: Partial<Check>) {
    setChecks(all=>all.map((row,i)=>i===index ? {...row,...patch}:row));
    setDirty(true);
  }
  function saved(row:Entry) {
    if (confirmed(row).content_variant_revision_id !== props.version.id ||
        row.revision_hash && row.revision_hash !== props.version.content_hash ||
        row.owner_user_id && row.owner_user_id !== props.scope.owner) {
      throw new ApiError(409,'記録した原稿の版を確認できません。');
    }
    setDirty(false);
    setChecks([initial()]);
    changes.setNotice(kind()+'の判定を記録しました。');
    void data.reload();
    props.reload();
  }
  function save(form:HTMLFormElement) {
    if (changes.busy() || !props.screen.online || !valid()) return;
    const data = new FormData(form);
    const val = (k:string) => String(data.get(k) ?? '').trim();
    async function submit() {
      const result = val('result');
      const info = {
        checks: assessmentChecks(result,checks()),
        evidence: evidence(val('evidence')),
        findings: lines(val('findings')).map((message,index)=>({code:'finding-'+(index+1),message,severity:'warning' as const})),
        policy_revision_id:val('policy_id') || null,policy_revision_hash:val('policy_hash') || null,
      };
      if (!!info.policy_revision_id !== !!info.policy_revision_hash ||
          info.policy_revision_hash && !digest(info.policy_revision_hash)) throw new ApiError(400,'規則の版 ID と SHA-256 を対で指定してください。');
      const body:Qa|Rights = props.kind === 'qa' ? {...info,result:result as Qa['result']} :
        {...info,result:result as Rights['result'],note:val('note') || null};
      return send<Entry>(path(),'POST',body);
    }
    function accept(row:Entry) { saved(row); form.reset(); }
    void changes.run(submit,accept);
  }
  return <section class={css.divider}>
    <h3>{kind()}の確認 · 第{props.version.version}版</h3>
    <ReadState busy={data.busy()} error={data.error()} retry={data.reload} />
    <For each={data.data()?.filter(row=> row.content_variant_revision_id===props.version.id)}>{row=>
      <details><summary>{date(row.created_at)} · {outcome(row.result)}</summary>
        <For each={row.checks}>{item=><p>{item.code} · {item.status}　{item.message}</p>}</For>
        <For each={row.findings}>{item=><p>{item.message}</p>}</For>
        <Show when={'note' in row && row.note}>{value=><p>{value()}</p>}</Show>
        <Show when={row.policy_revision_id}><p class={css.meta}>{row.policy_revision_id} · {row.policy_revision_hash}</p></Show>
      </details>}
    </For>
    <Show when={valid()}>
      <form class={css.block} onSubmit={e=>{e.preventDefault();save(e.currentTarget);}} onInput={()=>setDirty(true)}>
        <For each={checks()} keyed={false}>{(check,index)=><div class={css.fields}>
          <label class={css.field}>確認項目 {index+1}
            <input name={'check_'+index} maxlength={120} value={check().code} onInput={e=>update(index,{code:e.currentTarget.value})} />
          </label>
          <label class={css.field}>確認結果 {index+1}
            <select name={'status_'+index} value={check().status} onChange={e=>update(index,{status:e.currentTarget.value as Check['status']})}>
              <option value="not_run">未確認</option><option value="passed">問題なし</option><option value="failed">問題あり</option>
            </select>
          </label>
          <button type="button" class={css.link} onClick={()=>{setChecks(all=>all.length===1?[initial()]:all.filter((_,i)=>i!==index));setDirty(true);}}>項目を外す</button>
        </div>}</For>
        <button class="outline" type="button" disabled={checks().length >= 50} onClick={()=>setChecks(all=>[...all,initial()])}>確認項目を追加</button>
        <label class={css.field}>根拠の URL または SHA-256（各行1件）<textarea name="evidence" rows={2}/></label>
        <label class={css.field}>懸念事項（各行1件）<textarea name="findings" rows={2}/></label>
        <Show when={props.kind==='rights'}><label class={css.field}>権利に関する補足<textarea name="note" rows={2}/></label></Show>
        <details><summary>判定に使った規則</summary>
          <label class={css.field}>版 ID<input name="policy_id"/></label>
          <label class={css.field}>SHA-256<input name="policy_hash"/></label>
        </details>
        <label class={css.field}>判定<select name="result">
          <For each={choices[props.kind]}>{([value,label])=><option value={value}>{label}</option>}</For>
        </select></label>
        <ActionState state={changes}/>
        <button class="primary" disabled={!props.screen.online || changes.busy()}>{kind()}の判定を記録</button>
      </form>
    </Show>
  </section>;
}
