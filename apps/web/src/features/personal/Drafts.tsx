import { createSignal, For, Show } from 'solid-js';
import { SingleDateField } from '../../DateField';
import { ApiError } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { Read } from '../../shell/Read';
import { Submit, field, ref, required, type Owner, type Schema } from './Owner';
import s from './personal.module.css';
import l from './Ledger.module.css';

const path = '/api/personal-drafts';
type Draft = Schema['PersonalDraftView'];
const labels: Record<string,string> = {
  awaiting_user_review:'確認待ち', discarded:'破棄済み', accepted:'記帳済み',
  materialized_requires_verification:'期限の本人確認待ち',
  subject_key:'識別名', due_date:'期限日', label:'名称', entry_type:'操作',
  quantity:'数量', unit:'単位', occurred_on:'記録日', note:'メモ',
  opening_balance:'初期在庫', purchase:'入庫', consumption:'出庫',
};
function Proposal(props: {proposal: Schema['DraftProposal']; source: string}) {
  return <>
    <dl class={s.profile}>
      <For each={Object.entries(props.proposal.data)}>{([key,value]) => <>
        <dt>{labels[key] ?? key}</dt>
        <dd>{key === 'entry_type' ? labels[String(value)] ?? String(value) : String(value)}</dd>
      </>}</For>
    </dl>
    <h3>根拠の原文</h3>
    <pre>{props.source}</pre>
  </>;
}

function Decision(props: Owner & {draft: Draft; done: () => void}) {
  let action = '';
  const source = () => typeof props.draft.evidence.source_text === 'string' ? props.draft.evidence.source_text : '';
  return <>
    <Proposal proposal={props.draft.proposal} source={source()} />
    <Show when={props.draft.status === 'awaiting_user_review' && source() && /^[a-f0-9]{64}$/.test(props.draft.confirmed_digest)}>
      <p class={s.small}>{props.draft.proposal.kind === 'deadline'
        ? '受理した期限日は、期限一覧で改めて本人確認してください。' : '受理した数量は在庫の残数に反映されます。'}</p>
      <Submit<Record<string,unknown>> ctx={props.ctx} label="選択した処理を実行"
        prepare={data => {
          action = required(data,'action') === 'accept' ? 'accept' : 'discard';
          return {path:path + '/' + ref(props.draft.draft_ref) + '/' + action,data:{confirmed_digest:props.draft.confirmed_digest}};
        }} verify={value => value.draft_id === props.draft.draft_ref && typeof value.replayed === 'boolean'
          && (action === 'discard' ? value.status === 'discarded' && !value.target_id
            : !!value.target_id && value.target_kind === props.draft.proposal.kind
              && value.status === (props.draft.proposal.kind === 'deadline' ? 'materialized_requires_verification' : 'accepted'))}
        done={props.done}>
        <div class={s.row}>
          <label class={s.check}><input type="radio" name="action" required value="accept" />台帳に反映</label>
          <label class={s.check}><input type="radio" name="action" required value="discard" />破棄</label>
        </div>
        <label class={s.check}><input type="checkbox" required />候補と根拠を確認しました</label>
      </Submit>
    </Show>
  </>;
}

function Evidence(props: Owner & {done: () => void; cancel: () => void}) {
  const [revision, reset] = createSignal(1);
  return <Show keyed when={revision()}>{version => {
    const [kind, setKind] = createSignal('deadline');
    const [stock, setStock] = createSignal<Schema['PersonalLedgerInventoryOut']>();
    const [dirty, setDirty] = createSignal(false);
    const [locked, setLocked] = createSignal('');
    return <>
      <div onInput={() => setDirty(true)}>
        <Submit inline ctx={props.ctx} label="根拠を保存" done={() => reset(version + 1)} cancel={props.cancel}
          disabled={!!locked() && locked() !== 'new'} onLock={busy => setLocked(busy ? 'new' : '')}
          prepare={data => {
            const date = required(data,'date');
            const label = field(data,'label');
            if (kind() === 'inventory' && !data.has('stock')) throw new ApiError(400,'登録先の読み込みを確認してください。');
            const key = stock()?.subject_key || field(data,'subject');
            if (!key && !label) throw new ApiError(400,'原文にある名称を入力してください。');
            const proposal = {kind:kind(), data:{
              subject_key:key || crypto.randomUUID(),
              ...(label && {label}),
              ...(kind() === 'deadline' ? {due_date:date}
                : {entry_type:required(data,'type'),quantity:Number(required(data,'quantity')),unit:required(data,'unit'),occurred_on:date}),
            }};
            return {path:path + '/evidence',data:{proposal,source_text:String(data.get('source') ?? '')}};
          }}>
          <div class={s.row}>
            <label>種類<select name="kind" onChange={e => {setKind(e.currentTarget.value); setStock(undefined);}}>
              <option value="deadline">期限</option><option value="inventory">在庫</option>
            </select></label>
            <Show when={kind() === 'inventory'}>
              <Read<Schema['PersonalLedgerStateResponse']> path="/api/personal-ledger/state">{data =>
                <div class={l.destination}>
                  <ComboBox label="登録先" name="stock" showLabel value={stock()?.subject_key || ''}
                    options={[{value:'',label:'新しい品目'}, ...data.inventory.map(item => ({
                      value:item.subject_key,label:item.label || item.subject_key,
                      detail:item.balances.map(row=>row.balance + ' ' + row.unit).join('、'),
                    }))]} change={value => {setStock(data.inventory.find(item => item.subject_key === value));setDirty(true);}} />
                </div>
              }</Read>
            </Show>
          </div>
          <label>根拠の原文<textarea name="source" rows={3} maxlength={16384} required /></label>
          <p class={s.small}>各項目が空白などで区切られた原文を使い、下の欄に同じ内容を入力してください。
            {kind() === 'deadline' ? '例　図書返却 2027-01-15' : '例　コピー用紙 入庫 2 パック 2027-01-15'}</p>
          <div class={s.row}>
            <Show when={!stock()} fallback={
              <Show when={stock()?.label}><label>原文の名称<input name="label" readonly value={stock()?.label || ''} /></label></Show>
            }>
              <label>原文の名称<input name="label" autocomplete="off" maxlength={120} /></label>
            </Show>
            <label>原文の日付<SingleDateField label="原文の日付" name="date" required /></label>
            <Show when={kind() === 'inventory'}>
              <label>操作<select name="type"><option value="opening_balance">初期在庫</option><option value="purchase">入庫</option><option value="consumption">出庫</option></select></label>
              <label>数量<input class={l.quantity} type="number" required name="quantity" min="0" max="1000000000" /></label>
              <label>単位<input class={l.unit} required name="unit" maxlength={16} /></label>
            </Show>
          </div>
          <Show when={!stock()}>
            <details><summary>既存の識別名を指定（任意）</summary>
              <label>識別名<input name="subject" autocomplete="off" maxlength={64} pattern="[a-z0-9][a-z0-9_\-]{0,63}"
                title="半角英小文字・数字・ハイフン・下線を使えます" /></label>
            </details>
          </Show>
        </Submit>
      </div>
      <Show when={version > 1}><p role="status">根拠を保存しました。原文を確認して候補を作成できます。</p></Show>
      <Read<Schema['PersonalDraftEvidencePage']> path={path + '/evidence?limit=100'}>{page =>
        <For each={page.items}>{item =>
          <div class={s.item}>
            <Proposal proposal={item.proposal} source={item.source_text} />
            <Submit ctx={props.ctx} label="この根拠から候補を作成" done={props.done}
              disabled={dirty() || !!locked() && locked() !== item.evidence_ref}
              onLock={busy => setLocked(busy ? item.evidence_ref : '')}
              prepare={() => ({path,data:{proposal:item.proposal,evidence_ref:item.evidence_ref}})} />
          </div>
        }</For>
      }</Read>
    </>;
  }}</Show>;
}

export function Drafts(props: Owner) {
  const [cursors, setCursors] = createSignal<string[]>([]);
  const [selected, setSelected] = createSignal('');
  const [editing, setEditing] = createSignal(false);
  const [revision, reload] = createSignal(0);
  function refresh() {
    setSelected('');
    setCursors([]);
    setEditing(false);
    reload(n => n+1);
  }
  return <>
    <div class={s.bar}><h2>記帳候補</h2>
      <Show when={!editing()}><button class="outline" disabled={!props.ctx.online} onClick={() => setEditing(true)}>根拠を登録・選択</button></Show>
    </div>
    <Show when={!editing()} fallback={<Evidence ctx={props.ctx} done={refresh} cancel={() => setEditing(false)} />}>
      <Read<Schema['PersonalDraftPage']> path={path + '?limit=50' + (cursors().length ? '&cursor=' + ref(cursors().at(-1)!) : '')} reload={revision()}>{page => <>
        <For each={page.items} fallback={<p class={s.empty}>記帳候補はありません。</p>}>{item =>
          <div class={s.item}>
            <div class={s.entry}>
              <strong>{String(item.proposal.data.label || item.proposal.data.subject_key)}　{item.proposal.kind === 'deadline' ? '期限' : '在庫'}</strong>
              <span class={s.small}>{item.proposed_by === 'agent' ? 'エージェントの提案' : '本人入力'}</span>
              <span class={s.badge}>{labels[item.status] ?? item.status}</span>
              <button class="outline" onClick={() => setSelected(selected() === item.draft_ref ? '' : item.draft_ref)}>
                {selected() === item.draft_ref ? '閉じる' : '内容を確認'}</button>
            </div>
            <Show when={selected() === item.draft_ref}>
              <Read<Draft> path={path + '/' + ref(item.draft_ref)}>{draft =>
                <Show when={draft.draft_ref === item.draft_ref && draft.confirmed_digest === item.confirmed_digest}
                  fallback={<button onClick={refresh}>変更後の候補を確認</button>}>
                  <Decision ctx={props.ctx} draft={draft} done={refresh} />
                </Show>
              }</Read>
            </Show>
          </div>
        }</For>
        <div class={s.row}>
          <button class="outline" disabled={!cursors().length} onClick={() => setCursors(list => list.slice(0,-1))}>前へ</button>
          <button class="outline" disabled={!page.items.length || !page.next_cursor || cursors().includes(page.next_cursor)}
            onClick={() => setCursors(list => [...list,page.next_cursor!])}>次へ</button>
        </div>
      </>}</Read>
    </Show>
  </>;
}
