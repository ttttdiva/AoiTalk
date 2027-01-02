import { createMemo, createSignal, For, Show } from 'solid-js';

import { SingleDateField } from '../../../DateField';
import { api, apiUrl, ApiError, autonomous, message, type ScreenProps } from '../../../platform';
import { action, createGuard, createQuery } from '../../operations/async';
import { command, confirmed, entity, root, sourceUrl, uncertain } from './business';
import { date, segment, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { nonempty } from '../../operations/protocol';
import { Facts, Labeled, Section } from '../../operations/parts';
import { ActionState, ReadState } from '../../operations/shared';

export type Detail = Schema['OpportunityDetailResponse'];
type Item = Schema['OpportunityResponse'];
type Connection = Schema['ConnectionResponse'];
type Input = { screen: ScreenProps; row: Detail; refresh: () => void };
const lines = (text: string) => text.split(/\r?\n/).map(row => row.trim()).filter(Boolean);
const number = (text: string) => text.trim() ? Number(text) : null;
const texts = (value: unknown) => Array.isArray(value) ? value.filter(nonempty) : [];
const yen = (value: unknown) => typeof value === 'number' ? value.toLocaleString() + '円' : '';

/** 自分で見つけた案件の登録。 */
export function CreateWork(props: { screen: ScreenProps; saved: (id: string) => void; refresh: () => void }) {
  const [title, setTitle] = createSignal('');
  const [source, setSource] = createSignal('');
  const [url, setUrl] = createSignal('');
  const [connection, setConnection] = createSignal('');
  const [unknown, setUnknown] = createSignal(false);
  const data = createQuery<Connection[]>(() => root + '/connections');
  const changes = action();
  const send = command();
  let saved = false;
  createGuard(() => props.screen, () => !saved && !!(title() || source() || url()), () => !saved && changes.busy());
  function save() {
    if (!props.screen.online || unknown() || changes.busy()) return;
    const link = sourceUrl(url());
    if (url().trim() && !link) { changes.setError('募集ページのURLを確認してください。'); return; }
    const target = data.data()?.find(row => row.id === connection());
    if (connection() && !target) { changes.setError('選んだサービスを確認できません。'); return; }
    const body: Schema['OpportunityCreateRequest'] = {
      title: title().trim(), source_url: link ?? null, source_text: source().trim() || null, status: 'open',
      connection_id: target?.id ?? null, project_id: target?.project_id ?? null,
    };
    function request() { return send<Item>(root + '/opportunities', 'POST', body); }
    function done(row: Awaited<ReturnType<typeof request>>) {
      confirmed(row);
      saved = true;
      props.refresh();
      props.saved(row.id);
    }
    function failed(error: unknown) {
      if (!uncertain(error)) return message(error);
      setUnknown(true);
      props.refresh();
      return '登録できたか確認できませんでした。';
    }
    void changes.run(request, done, failed);
  }
  return <form onSubmit={e => { e.preventDefault(); save(); }}>
    <fieldset class={css.fieldset} disabled={!props.screen.online || changes.busy() || unknown()}>
      <Labeled name="案件名"><input class={css.tin} name="title" maxlength={500} required value={title()} onInput={e => setTitle(e.currentTarget.value)} /></Labeled>
      <Labeled name="募集ページのURL"><input class={css.tin} type="url" name="source_url" autocomplete="off" spellcheck="false" maxlength={4000} value={url()} onInput={e => setUrl(e.currentTarget.value)} /></Labeled>
      <Labeled name="募集文"><textarea class={css.tin} rows={8} name="source" maxlength={1000000} value={source()} onInput={e => setSource(e.currentTarget.value)} /></Labeled>
      <ReadState error={data.error()} busy={data.busy()} retry={() => void data.reload()} present={!!data.data()} />
      <Labeled name="応募先のサービス"><select name="connection" value={connection()} onChange={e => setConnection(e.currentTarget.value)}>
        <option value="">指定なし</option>
        <For each={data.data()}>{row => <option value={row.id}>{row.display_name}</option>}</For></select></Labeled>
      <div class={css.opts}><button type="submit" class={css.go} disabled={!title().trim() || !(url().trim() || source().trim())}>案件を登録</button></div>
    </fieldset>
    <ActionState state={changes} />
  </form>;
}

/** 評価。いくらで何時間かかり、何が不安かの見積もり。 */
export function Evaluations(props: Input) {
  const [summary, setSummary] = createSignal('');
  const [risk, setRisk] = createSignal('');
  const [missing, setMissing] = createSignal('');
  const [hours, setHours] = createSignal('');
  const [cost, setCost] = createSignal('');
  const [revenue, setRevenue] = createSignal('');
  const [unknown, setUnknown] = createSignal(false);
  const changes = action();
  const send = command();
  createGuard(() => props.screen, () => !!(summary() || risk() || missing() || hours() || cost() || revenue()), changes.busy);
  function save() {
    if (unknown() || changes.busy() || !props.screen.online || !summary().trim()) return;
    const input: Schema['EvaluationCreateRequest'] = {
      summary: summary().trim(), risks: lines(risk()), missing_requirements: lines(missing()),
      estimated_effort_hours: number(hours()), estimated_cost: number(cost()), estimated_revenue: number(revenue()),
    };
    function request() { return send<Schema['EvaluationResponse']>(entity('opportunities', props.row.id) + '/evaluations', 'POST', input); }
    function done(row: Awaited<ReturnType<typeof request>>) {
      if (row.opportunity_id !== props.row.id) throw new ApiError(502, '評価した案件を確認できません。');
      setSummary(''); setRisk(''); setMissing(''); setHours(''); setCost(''); setRevenue('');
      changes.setNotice('評価を保存しました。');
      props.refresh();
    }
    function failed(error: unknown) {
      if (!uncertain(error)) return message(error);
      props.refresh(); setUnknown(true);
      return '保存できたか確認できませんでした。';
    }
    void changes.run(request, done, failed);
  }
  return <details><summary>評価 {props.row.evaluations?.length ?? 0}件</summary><div class={css.fieldset} style={{ 'margin-top': '10px' }}>
    <For each={props.row.evaluations}>{row => <div class={css.item}>
      <b>第{String(row.version ?? '—')}版</b><p class={css.pre}>{nonempty(row.summary) ? row.summary : '要約なし'}</p>
      <Facts rows={[['想定時間', row.estimated_effort_hours != null ? String(row.estimated_effort_hours) + '時間' : ''], ['見込み報酬', yen(row.estimated_revenue)], ['見込み費用', yen(row.estimated_cost)],
        ['不安な点', texts(row.risks).join('、')], ['足りない条件', texts(row.missing_requirements).join('、')]]} />
    </div>}</For>
    <Show when={props.row.status !== 'archived'}><form onSubmit={e => { e.preventDefault(); save(); }}>
      <fieldset class={css.fieldset} disabled={!props.screen.online || changes.busy() || unknown()}>
        <Labeled name="評価の要約"><textarea class={css.tin} name="evaluation" rows={3} required maxlength={32000} value={summary()} onInput={e => setSummary(e.currentTarget.value)} /></Labeled>
        <div class={css.two}>
          <Labeled name="想定時間（時間）"><input class={css.tin} name="hours" type="number" min="0" step="any" value={hours()} onInput={e => setHours(e.currentTarget.value)} /></Labeled>
          <Labeled name="見込み報酬（円）"><input class={css.tin} name="revenue" type="number" min="0" step="any" value={revenue()} onInput={e => setRevenue(e.currentTarget.value)} /></Labeled>
          <Labeled name="見込み費用（円）"><input class={css.tin} name="cost" type="number" min="0" step="any" value={cost()} onInput={e => setCost(e.currentTarget.value)} /></Labeled>
        </div>
        <div class={css.two}>
          <Labeled name="不安な点"><textarea class={css.tin} name="risk" rows={2} value={risk()} onInput={e => setRisk(e.currentTarget.value)} /></Labeled>
          <Labeled name="足りない条件"><textarea class={css.tin} name="requirements" rows={2} value={missing()} onInput={e => setMissing(e.currentTarget.value)} /></Labeled>
        </div>
        <div class={css.opts}><button type="submit" class={css.btn} disabled={!summary().trim()}>評価を追加</button></div>
      </fieldset>
    </form></Show>
    <ActionState state={changes} />
  </div></details>;
}

export function Attachments(props: { ids: unknown }) {
  return <Show when={texts(props.ids).length}><div class={css.opts}><For each={texts(props.ids)}>{(id, i) =>
    <a class={css.lnk} href={apiUrl(entity('artifacts', id) + '/content')} target="_blank" rel="noopener noreferrer">添付{i() + 1} ↗</a>}</For></div></Show>;
}
export const draftPrice = (row: Record<string, unknown>) => typeof row.offered_price === 'number'
  ? '提示額 ' + row.offered_price.toLocaleString() + (row.currency === 'JPY' || !row.currency ? '円' : ' ' + String(row.currency)) : '';
/** 応募文の条件。金額、納期。 */
const draftTerms = (row: Record<string, unknown>) => [draftPrice(row), nonempty(row.delivery_estimate) ? '納期 ' + row.delivery_estimate : ''].filter(Boolean).join(' · ');

/** 応募文の版の一覧と、自分で書く時の入力欄。 */
export function DraftRecords(props: Input) {
  const [text, setText] = createSignal('');
  const [price, setPrice] = createSignal('');
  const [currency, setCurrency] = createSignal('JPY');
  const [eta, setEta] = createSignal('');
  const [assets, setAssets] = createSignal<Schema['ArtifactResponse'][]>([]);
  const [verify, setVerify] = createSignal(false);
  const changes = action();
  const send = command();
  const locked = () => changes.busy() || !props.screen.online || props.row.status === 'archived' || verify();
  createGuard(() => props.screen, () => !!(text().trim() || price() || eta() || assets().length), changes.busy);
  function failed(error: unknown) {
    if (!uncertain(error)) return message(error);
    setVerify(true); props.refresh();
    return '保存できたか確認できませんでした。';
  }
  function attach(file: File) {
    if (locked()) return;
    if (file.size > 25 * 1024 * 1024) { changes.setError('添付できるのは25 MBまでです。'); return; }
    const form = new FormData();
    form.append('file', file);
    form.append('opportunity_id', props.row.id);
    if (props.row.project_id) form.append('project_id', props.row.project_id);
    function request() { return api<Schema['ArtifactResponse']>(root + '/artifacts', { method: 'POST', body: form }); }
    function done(asset: Awaited<ReturnType<typeof request>>) {
      if (asset.size_bytes !== file.size || !asset.id) throw new ApiError(502, '添付を保存できたか確認できませんでした。');
      setAssets(rows => [...rows, asset]);
    }
    void changes.run(request, done, failed);
  }
  function save() {
    if (locked() || !text().trim()) return;
    const input: Schema['DraftCreateRequest'] = {
      message: text(), offered_price: number(price()), currency: currency().trim() || null,
      delivery_estimate: eta().trim() || null, artifact_version_ids: assets().map(file => file.id),
    };
    function request() { return send<Schema['DraftResponse']>(entity('opportunities', props.row.id) + '/drafts', 'POST', input); }
    function done(row: Awaited<ReturnType<typeof request>>) {
      if (row.opportunity_id !== props.row.id) throw new ApiError(502, '応募文の案件を確認できません。');
      setText(''); setPrice(''); setEta(''); setAssets([]);
      changes.setNotice('応募文を保存しました。');
      props.refresh();
    }
    void changes.run(request, done, failed);
  }
  return <details><summary>応募文の一覧 {props.row.drafts?.length ?? 0}件</summary><div class={css.fieldset} style={{ 'margin-top': '10px' }}>
    <For each={props.row.drafts}>{draft => <details class={css.item}>
      <summary>第{String(draft.version ?? '—')}版 · {date(nonempty(draft.created_at) ? draft.created_at : '')}</summary>
      <p class={css.pre}>{nonempty(draft.message) ? draft.message : '本文を取得できません。'}</p>
      <Show when={draftTerms(draft)}><p>{draftTerms(draft)}</p></Show><Attachments ids={draft.artifact_version_ids} />
    </details>}</For>
    <Show when={props.row.status !== 'archived'}><form onSubmit={e => { e.preventDefault(); save(); }}>
      <fieldset class={css.fieldset} disabled={locked()}>
        <Labeled name="自分で書く応募文"><textarea class={css.tin} name="proposal" rows={6} required maxlength={64000} value={text()} onInput={e => setText(e.currentTarget.value)} /></Labeled>
        <div class={css.two}>
          <Labeled name="提示額"><input class={css.tin} name="price" type="number" min="0" step="any" value={price()} onInput={e => setPrice(e.currentTarget.value)} /></Labeled>
          <Labeled name="通貨"><input class={css.tin} name="currency" maxlength={16} value={currency()} onInput={e => setCurrency(e.currentTarget.value)} /></Labeled>
          <Labeled name="納期"><input class={css.tin} name="eta" maxlength={255} value={eta()} onInput={e => setEta(e.currentTarget.value)} /></Labeled>
        </div>
        <Labeled name="添付"><input type="file" name="artifact" onChange={e => {
          const file = e.currentTarget.files?.[0];
          if (file) attach(file);
          e.currentTarget.value = '';
        }} /></Labeled>
        <For each={assets()}>{asset => <div class={css.opts}>
          <a class={css.lnk} href={apiUrl(entity('artifacts', asset.id) + '/content')} target="_blank" rel="noopener noreferrer">{asset.filename || '添付'} ↗</a>
          <button type="button" class={css.ghost} onClick={() => setAssets(rows => rows.filter(row => row.id !== asset.id))}>外す</button>
        </div>}</For>
        <div class={css.opts}><button type="submit" class={css.btn} disabled={!text().trim()}>応募文を保存</button></div>
      </fieldset>
    </form></Show>
    <ActionState state={changes} />
  </div></details>;
}

/** 書いた応募文を、送信前の「確認」に出す。応募はまだしない。 */
export function Propose(props: Input & { done: () => void }) {
  const drafts = () => (props.row.drafts ?? []).filter(row => nonempty(row.id) && nonempty(row.message));
  const [draft, setDraft] = createSignal('');
  const [target, setTarget] = createSignal('');
  const connections = createQuery<Connection[]>(() => root + '/connections');
  const allowed = createMemo(() => connections.data()?.filter(row => (row.project_id ?? null) === (props.row.project_id ?? null)) ?? []);
  const connection = () => allowed().find(row => row.id === (target() || props.row.connection_id));
  const chosen = () => drafts().find(row => row.id === draft()) ?? drafts()[0];
  const changes = action();
  const send = command();
  function propose() {
    const to = connection()?.id ?? '', id = String(chosen()?.id ?? '');
    if (!to || !id || changes.busy() || !props.screen.online) return;
    function request() { return send<Schema['ActionResponse']>(root + '/actions', 'POST', { connection_id: to, application_draft_id: id }, true); }
    function done(row: Awaited<ReturnType<typeof request>>) {
      if (row.application_draft_id !== id || row.connection_id !== to || !row.id) throw new ApiError(502, '「確認」に出せたか確かめられませんでした。');
      props.done();
    }
    void changes.run(request, done);
  }
  return <div class={css.fieldset}>
    <ReadState busy={connections.busy()} error={connections.error()} retry={() => void connections.reload()} present={!!connections.data()} />
    <Show when={connections.data()}>
      <div class={css.two}>
        <Show when={drafts().length > 1}><Labeled name="応募文"><select name="draft" value={String(chosen()?.id ?? '')} onChange={e => setDraft(e.currentTarget.value)}>
          <For each={drafts()}>{row => <option value={String(row.id)}>第{String(row.version ?? '—')}版</option>}</For></select></Labeled></Show>
        <Labeled name="応募先のサービス"><select name="draft_connection" value={connection()?.id ?? ''} onChange={e => setTarget(e.currentTarget.value)}>
          <option value="">選択してください</option>
          <For each={allowed()}>{row => <option value={row.id}>{row.display_name}</option>}</For></select></Labeled>
      </div>
      <div class={css.opts}><button type="button" class={css.go} disabled={!connection() || changes.busy() || !props.screen.online} onClick={propose}>「確認」に出す</button></div>
    </Show>
    <ActionState state={changes} />
  </div>;
}

/** 受注後の制作条件。クラウドワークスから読み、確かめた内容を記録する。 */
export function Fulfillment(props: Input & { openCard: (id: string) => void }) {
  const url = createMemo(() => '/api/marketplace/crowdworks/opportunities/' + segment(props.row.id));
  const [open, setOpen] = createSignal(false);
  const data = createQuery<Schema['FulfillmentStatusEnvelope']>(() => open() ? url() + '/fulfillment' : undefined);
  const [materials, setMaterials] = createSignal('');
  const [identity, setIdentity] = createSignal(false);
  const [received, setReceived] = createSignal(false);
  const [deadline, setDeadline] = createSignal('');
  const [none, setNone] = createSignal(false);
  const [note, setNote] = createSignal('');
  const [resume, setResume] = createSignal(false);
  const [verify, setVerify] = createSignal(false);
  const changes = action();
  const send = command();
  const auto = () => autonomous(props.screen.capabilities);
  const dirty = createMemo(() => !!(materials() || identity() || received() || deadline() || none() || note() || resume()));
  createGuard(() => props.screen, dirty, changes.busy);
  function confirm() {
    if (!props.screen.online || !dirty() || verify() || changes.busy() || data.data()?.result.status !== 'contract_accepted') return;
    const input: Schema['FulfillmentConfirmationRequest'] = {
      delivery_deadline_at: deadline() || null, delivery_deadline_confirmed: none(), received_materials: lines(materials()),
      materials_confirmed: received(), identity_confirmed: identity(), note: note(), resume: auto() && resume(),
    };
    function request() { return send<Schema['FulfillmentConfirmationEnvelope']>(url() + '/fulfillment-confirmation', 'POST', input); }
    function done(result: Awaited<ReturnType<typeof request>>) {
      if (!result.success) throw new ApiError(502, '保存した内容を確認できません。');
      setMaterials(''); setIdentity(false); setReceived(false); setDeadline(''); setNone(false); setNote(''); setResume(false);
      changes.setNotice(result.result.resumed ? '保存し、制作を再開しました。' : '保存しました。');
      void data.reload(); props.refresh();
    }
    function failed(error: unknown) { if (uncertain(error)) setVerify(true); void data.reload(); return message(error); }
    void changes.run(request, done, failed);
  }
  const check = (name: string, text: string, on: () => boolean, set: (value: boolean) => void) =>
    <label class={css.ck}><input name={name} type="checkbox" checked={on()} onChange={e => set(e.currentTarget.checked)} />{text}</label>;
  return <Section title="制作条件">
    <Show when={open()} fallback={<div class={css.opts}><button type="button" class={css.btn} disabled={!props.screen.online} onClick={() => setOpen(true)}>制作条件を取得</button></div>}>
      <ReadState busy={data.busy()} error={data.error()} retry={() => void data.reload()} present={!!data.data()} />
      <Show when={data.data()?.result}>{value => <div class={css.fieldset}>
        <For each={value().blocking}>{issue => <p class={css.bd}>{issue.message}</p>}</For>
        <Show when={value().conditions}>{info => <Facts rows={[['納期', info().deadline.delivery_deadline_at ?? info().deadline.status], ['AIの利用', info().ai_usage.status],
          ['必要な素材', info().materials.required?.join('、') || '記録なし']]} />}</Show>
        <Show when={auto() && value().fulfillment_card_id}>{id => <button type="button" class={css.lnk} onClick={() => props.openCard(id())}>制作のチャットを開く ›</button>}</Show>
        <Show when={value().status === 'contract_accepted'}><details><summary>確認した条件を保存</summary>
          <form style={{ 'margin-top': '10px' }} onSubmit={e => { e.preventDefault(); confirm(); }}>
            <fieldset class={css.fieldset} disabled={changes.busy() || !props.screen.online || verify()}>
              <Labeled name="受け取った素材"><textarea class={css.tin} name="materials" rows={2} value={materials()} onInput={e => setMaterials(e.currentTarget.value)} /></Labeled>
              {check('received', '素材を確認済み', received, setReceived)}
              {check('identity', '本人情報を確認済み', identity, setIdentity)}
              <Labeled name="納期（日本時間）"><SingleDateField label="納期（日本時間）" name="deadline" disabled={none()} value={deadline()} onChange={setDeadline} /></Labeled>
              {check('no_deadline', '納期の定めなし', none, value => { setNone(value); setDeadline(''); })}
              <Labeled name="補足"><textarea class={css.tin} name="notes" rows={2} maxlength={2000} value={note()} onInput={e => setNote(e.currentTarget.value)} /></Labeled>
              <Show when={auto()}>{check('resume', '条件がそろったら制作を再開', resume, setResume)}</Show>
              <div class={css.opts}><button class={css.btn} type="submit" disabled={!dirty()}>保存</button></div>
            </fieldset>
          </form>
        </details></Show>
        <ActionState state={changes} />
      </div>}</Show>
    </Show>
  </Section>;
}
