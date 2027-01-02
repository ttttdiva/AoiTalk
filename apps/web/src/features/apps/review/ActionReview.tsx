import { createEffect, createMemo, createSignal, For, lazy, Loading, onSettled, Show } from 'solid-js';

import { SingleDateField } from '../../../DateField';
import { api, ApiError, message, request, type ScreenProps } from '../../../platform';
import { action, createGuard, createQuery } from '../../operations/async';
import { command, confirmed, entity, sourceUrl, stateName, uncertain, validateReceipt } from '../opportunities/business';
import { date, dueText, segment, type Schema } from '../../operations/domain';
import css from '../../operations/dots.module.css';
import { actionKind, type Dots } from '../../operations/dots';
import { Facts, Labeled, Pick, Posting, Section } from '../../operations/parts';
import { nonempty, record } from '../../operations/protocol';
import { serviceName } from '../../settings/assignees/settingsLinks';
import { ActionState, ReadState } from '../../operations/shared';

const Deliverable = lazy(() => import('../sns/ProductFiles').then(module => ({ default: module.Deliverable })));
type Row = Schema['ActionResponse'];

export function activeAttempt(row: Row) {
  const active = row.attempts?.filter(item => item.status === 'running' && item.action_version === row.action_version &&
    item.action_id === row.id && nonempty(item.id) && (item.execution_mode ?? item.executor_type) === 'manual');
  return active?.length === 1 ? active[0] : undefined;
}

/** Bind decisions to the exact proposal reviewed. Execution is a separate user operation. */
export function decision(row: Row, approved: boolean, reason: string): Schema['ActionDecisionRequest'] {
  if (!validateReceipt(row) || !row.payload || !row.version || !row.action_version || !row.payload_hash ||
      !row.artifact_hashes || row.execution_mode === 'provider' ||
      !(approved ? ['proposed','failed','rejected'] : ['proposed','approved']).includes(row.status ?? '')) {
    throw new ApiError(409, '選択中の提案と版を照合できませんでした。');
  }
  return {
    expected_version: row.version, action_version: row.action_version,
    payload_hash: row.payload_hash, artifact_hashes: [...row.artifact_hashes], reason: reason.trim() || null,
  };
}

function Package(props: { row: Row }) {
  const [preview, setPreview] = createSignal<Schema['MediaActionPackagePreview']>();
  const operation = action();
  const controller = new AbortController();
  onSettled(() => () => controller.abort());
  const path = createMemo(() => entity('actions',props.row.id) + '/package');
  const query = createMemo(() => new URLSearchParams({
    expected_action_version: String(props.row.action_version),
    expected_payload_hash: props.row.payload_hash ?? '',
  }));
  function inspect() {
    const url = path() + '?' + query();
    setPreview(undefined);
    function verified(value: Schema['MediaActionPackagePreview']) {
      const bind = value.manifest?.action;
      if (bind?.id !== props.row.id || bind?.action_version !== props.row.action_version ||
          bind?.payload_hash !== props.row.payload_hash || !/^[a-f\d]{64}$/i.test(value.manifest_sha256)) {
        throw new ApiError(409, '素材と操作の内容が一致しません。最新の版を確認してください。');
      }
      setPreview(value);
    }
    void operation.run(() => api<Schema['MediaActionPackagePreview']>(url,{signal:controller.signal}),verified);
  }
  function download() {
    const original = preview();
    if (!original || operation.busy()) return;
    const url = path() + '/content?' + query() + '&expected_manifest_sha256=' + segment(original.manifest_sha256);
    async function fetchPackage() {
      const response = await request(url,{signal:controller.signal});
      if (response.headers.get('content-type')?.split(';')[0]?.toLowerCase() !== 'application/zip' ||
          response.headers.get('X-MediaOps-Manifest-SHA256') !== original?.manifest_sha256) {
        throw new ApiError(409,'資料一覧と取得したZIPが一致しません。');
      }
      return response.blob();
    }
    function save(file: Blob) {
      if (preview() !== original || !original || controller.signal.aborted) return;
      const href = URL.createObjectURL(file);
      const anchor = document.createElement('a');
      anchor.href = href;
      anchor.download = original.filename;
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(href),1000);
    }
    void operation.run(fetchPackage,save);
  }
  return <div class={css.item}>
    <b>提出資料</b>
    <button type="button" class={css.btn} onClick={inspect} disabled={operation.busy()}>資料を照合</button>
    <ActionState state={operation} />
    <Show when={preview()}>{item => <>
      <p>{item().manifest.status === 'verified' ? '資料を照合しました。' : '収録できない資料があります。'}</p>
      <For each={item().manifest.assets}>{asset => <p class={css.dimt}>
        {asset.filename || asset.role} · {asset.status} {asset.reason}
      </p>}</For>
      <button type="button" class={css.btn} disabled={operation.busy()} onClick={download}>ZIPで保存</button>
    </>}</Show>
  </div>;
}

function Evidence(props: {
  reconcile: boolean; disabled: boolean;
  submit: (data: Schema['AttemptCompleteRequest'] & Schema['ReconcileRequest']) => void;
  version: number; screen: ScreenProps;
}) {
  const [note, setNote] = createSignal('');
  const [status,setStatus] = createSignal('');
  const [receipt, setReceipt] = createSignal('');
  const [url,setUrl] = createSignal('');
  const [remoteId,setRemoteId] = createSignal('');
  const [remoteStatus,setRemoteStatus] = createSignal('');
  const [files,setFiles] = createSignal('');
  const [error,setError] = createSignal('');
  const [observed,setObserved] = createSignal('');
  const dirty = createMemo(() => !!(note() || status() || receipt() || url() || remoteId() || remoteStatus() || files() || observed()));
  createGuard(() => props.screen, dirty, () => false);
  function submit() {
    if (props.disabled || !status() || (props.reconcile && status() === 'uncertain')) return;
    const identifiers = files().split(/[\s,、]+/).filter(Boolean);
    if ((props.reconcile || status() === 'uncertain') && !note().trim() && !identifiers.length) {
      setError('照合に使った記録または資料のIDを入力してください。');
      return;
    }
    if (url().trim() && !sourceUrl(url())) {
      setError('外部のURLを確認してください。');
      return;
    }
    if (observed() && !Number.isFinite(Date.parse(observed()))) {
      setError('確認日時を入力してください。');
      return;
    }
    setError('');
    props.submit({
      expected_version: props.version, outcome:status(), evidence_note: note().trim() || null,
      evidence_artifact_ids: identifiers, provider_receipt_ref: receipt().trim() || null, remote_url: url().trim() || null,
      remote_resource_id: remoteId().trim() || null, remote_status: remoteStatus().trim() || null,
      provider_observed_at: observed() ? new Date(observed()).toISOString() : null,
    });
  }
  return <form class={css.form} onSubmit={e => { e.preventDefault(); submit(); }}>
    <fieldset disabled={props.disabled} class={css.fieldset}>
      <div class={css.two}>
        <Labeled name="結果"><select name="result" required value={status()} onChange={e => setStatus(e.currentTarget.value)}>
          <option value="">選択してください</option><option value="succeeded">成功</option><option value="failed">失敗</option>
          <Show when={!props.reconcile}><option value="uncertain">分からない</option></Show>
        </select></Labeled>
        <Labeled name="確認した日時"><SingleDateField label="確認した日時" name="observed" withTime value={observed()} disabled={props.disabled} onChange={setObserved} /></Labeled>
      </div>
      <Labeled name="確認した内容"><textarea class={css.tin} name="evidence" rows={2} maxlength={8000} value={note()} onInput={e => setNote(e.currentTarget.value)} /></Labeled>
      <Labeled name="結果のURL"><input class={css.tin} name="resource_url" type="url" value={url()} onInput={e => setUrl(e.currentTarget.value)} /></Labeled>
      <details><summary>受付番号と資料</summary>
        <div class={css.two} style={{ 'margin-top': '10px' }}>
          <Labeled name="受付番号"><input class={css.tin} name="receipt" value={receipt()} maxlength={255} onInput={e => setReceipt(e.currentTarget.value)} /></Labeled>
          <Labeled name="外部サービスでのID"><input class={css.tin} name="resource_id" value={remoteId()} maxlength={255} onInput={e => setRemoteId(e.currentTarget.value)} /></Labeled>
          <Labeled name="外部サービスでの状態"><input class={css.tin} name="remote_status" value={remoteStatus()} maxlength={64} onInput={e => setRemoteStatus(e.currentTarget.value)} /></Labeled>
          <Labeled name="根拠資料のID"><input class={css.tin} name="evidence_ids" value={files()} onInput={e => setFiles(e.currentTarget.value)} /></Labeled>
        </div>
      </details>
      <Show when={error()}><p role="alert" class={css.bd}>{error()}</p></Show>
      <div class={css.opts}><button type="submit" class={css.go} disabled={!status()}>結果を保存</button></div>
    </fieldset>
  </form>;
}

export function createActionQuery(id: () => string | undefined) {
  return createQuery<Row>(() => { const value = id(); return value ? entity('actions', value) : undefined; },
    async (url, signal) => confirmed(await api<Row>(url, { signal })));
}
export type ActionQuery = ReturnType<typeof createActionQuery>;

/** 送る内容を、読む順に取り出す。文章が無い時は、送るデータをそのまま出す。 */
export function proposal(row: Row) {
  const payload = row.payload, content = record(payload?.payload) ? payload.payload : payload;
  const posts = content?.posts, sales = content?.sales, amount = content?.price;
  const connection = record(payload?.connection) ? payload.connection : {};
  return {
    title: [content?.title, content?.subject].find(nonempty) ?? '',
    body: Array.isArray(posts) ? posts.filter(record).map(item => item.text).filter(nonempty).join('\n\n') :
      [content?.message, content?.text, content?.body, content?.description, content?.caption, content?.application_text].find(nonempty) ?? '',
    price: typeof amount === 'number' && Number.isFinite(amount) && record(sales) && nonempty(sales.currency)
      ? amount.toLocaleString() + ' ' + sales.currency + (sales.tax_included === true ? '（税込）' : sales.tax_included === false ? '（税別）' : '') : '',
    offered: typeof content?.offered_price === 'number' ? content.offered_price.toLocaleString() + (content.currency === 'JPY' || !content.currency ? '円' : ' ' + String(content.currency)) :
      nonempty(content?.offered_price) ? content.offered_price : '',
    delivery: nonempty(content?.delivery_estimate) ? content.delivery_estimate : '',
    target: serviceName([connection.provider_key, row.platform].find(nonempty) ?? ''),
  };
}

const providerRun = (row: Row) => row.execution_mode === 'provider' || row.payload?.execution_mode === 'provider';
const manualRun = (row: Row) => !providerRun(row) && (row.execution_mode === 'manual' || row.payload?.execution_mode === 'manual' ||
  row.action_type === 'engagement.submit_application');
const draftText = (row: Row) => row.action_type === 'engagement.submit_application' ? '応募文' : row.action_type?.startsWith('media.') ? '投稿文' : '内容';

/** 確認の中央。送る内容を読んで、番号か文章で返す。承認と実行は別の操作のまま残す。 */
export function ActionMain(props: { screen: ScreenProps; dots: Dots; query: ActionQuery; readOnly: boolean; changed: () => void }) {
  const changes = action();
  const send = command();
  const [stale, setStale] = createSignal(false);
  const [revision, setRevision] = createSignal('');
  const row = () => props.query.data();
  const version = () => row() && [row()!.id, row()!.version, row()!.action_version, row()!.payload_hash].join('/');
  // 読み直した版を見てからでないと、次の操作を受け付けない。
  createEffect(version, () => { setStale(false); setRevision(''); });
  const fresh = () => !props.query.busy() && !props.query.error() && !stale();
  const disabled = () => !fresh() || !props.screen.online || changes.busy() || props.readOnly;
  const state = () => row()?.status ?? '';
  const attempt = () => row() ? activeAttempt(row()!) : undefined;
  const running = () => !!row()?.attempts?.some(item => item.status === 'running' || item.status === 'started');
  const permitted = () => !!row() && validateReceipt(row()!) && !props.readOnly;
  const decidable = () => permitted() && manualRun(row()!) && !!row()!.payload && ['proposed', 'rejected', 'failed', 'approved'].includes(state());
  const drafts = createQuery<Schema['OpportunityDetailResponse']>(() => row()?.opportunity_id && row()?.application_draft_id && decidable()
    ? entity('opportunities', row()!.opportunity_id!) : undefined);
  const others = () => (drafts.data()?.drafts ?? []).filter(draft => nonempty(draft.id) && draft.id !== row()?.application_draft_id);
  const shown = createMemo(() => row() ? proposal(row()!) : undefined);
  const subject = () => row()?.title || shown()?.title || '対象';
  const key = () => 'act~' + row()?.id;

  function commit(route: string, body: object, notice: string, done?: () => void, kind: 'action' | 'attempt' = 'action') {
    const current = row();
    if (!current || !permitted() || disabled()) return;
    const target: Row = current;
    function saved(result: Row & { action_id?: string }) {
      if (kind === 'attempt') {
        if (!result.id || result.action_id !== target.id) throw new ApiError(502, '実行の記録を確認できません。');
      } else {
        confirmed(result, target.id);
        if (result.version == null || target.version == null || result.version <= target.version) throw new ApiError(502, '更新後の内容を確認できません。');
      }
      setStale(true);
      changes.setNotice(notice);
      done?.();
      void props.query.reload();
      props.changed();
    }
    function failed(reason: unknown) {
      if (uncertain(reason) || reason instanceof ApiError && reason.status === 409) {
        setStale(true);
        void props.query.reload();
        return '結果を確認できません。';
      }
      return message(reason);
    }
    void changes.run(() => send<Row & { action_id?: string }>(entity('actions', current.id) + route, 'POST', body), saved, failed);
  }
  function decide(approved: boolean, answer: string) {
    const current = row();
    if (!current || !decidable() || disabled()) return;
    let body: Schema['ActionDecisionRequest'];
    try { body = decision(current, approved, ''); } catch (reason) { changes.setError(message(reason)); return; }
    const record = { key: key(), title: subject(), source: actionKind(current.action_type), answer };
    const done = () => { if (!approved) props.dots.markAnswered(record); };
    commit(approved ? '/approve' : '/reject', body, approved ? '承認しました。送信はまだしていません。' : '見送りにしました。', done);
  }
  function rewrite(text: string) {
    const current = row();
    if (!current) return;
    if (!props.dots.tell('「' + subject() + '」の' + draftText(current) + 'を直して、もう一度確認に出してください（確認の番号 ' + current.id + '）。\n修正してほしい点：' + text)) {
      changes.setError('AoiDotsに送れません。');
      return;
    }
    props.dots.markAnswered({ key: key(), title: subject(), source: actionKind(current.action_type), answer: text });
  }
  function start() {
    const current = row();
    if (!current?.version || state() !== 'approved' || running()) return;
    commit('/attempts', { expected_version: current.version, executor_type: 'manual', execution_mode: 'manual' }, '送信を始めた記録を付けました。', undefined, 'attempt');
  }
  function finish(input: Schema['AttemptCompleteRequest'] & Schema['ReconcileRequest']) {
    const current = row();
    if (!current) return;
    const done = () => props.dots.markAnswered({ key: key(), title: subject(), source: actionKind(current.action_type),
      answer: input.outcome === 'succeeded' ? '成功を記録' : input.outcome === 'failed' ? '失敗を記録' : '結果が不明' });
    if (state() === 'uncertain') commit('/reconcile', input, '結果を保存しました。', done);
    else if (manualRun(current) && state() === 'attempting' && attempt())
      commit('/attempts/' + segment(String(attempt()!.id)) + '/complete', input, '結果を保存しました。', done);
  }

  return <Show when={row()} fallback={<ReadState busy={props.query.busy()} error={props.query.error()} retry={() => void props.query.reload()} />}>{current => <>
    <ActionState state={changes} />
    <Show when={props.query.error()}><ReadState busy={props.query.busy()} error={props.query.error()} retry={() => void props.query.reload()} present /></Show>
    <div class={css.kv}>
      <Show when={shown()?.offered}>{text => <div>提示額<b>{text()}</b></div>}</Show>
      <Show when={shown()?.price}>{text => <div>販売価格<b>{text()}</b></div>}</Show>
      <Show when={shown()?.delivery}>{text => <div>納期<b>{text()}</b></div>}</Show>
      <Show when={current().deadline_at}>{at => <div>{current().opportunity_id ? '応募の締切' : '締切'}<b class={current().deadline_passed ? css.bd : undefined}>{dueText(at())}{current().deadline_passed ? '（終了）' : ''}</b></div>}</Show>
      <Show when={shown()?.target}>{text => <div>送信先<b>{text()}</b></div>}</Show>
      <Show when={state() !== 'proposed'}><div>状況<b>{stateName(state())}</b></div></Show>
    </div>
    <Section title={draftText(current())}>
      <Show when={shown()?.title && shown()!.title !== current().title}><p class={css.say}><b>{shown()!.title}</b></p></Show>
      <Show when={shown()?.body}>{text => <p class={[css.box, css.pre]}>{text()}</p>}</Show>
      <Show when={!shown()?.body}><pre class={css.code} style={{ 'margin-top': '8px' }}>{JSON.stringify(current().payload ?? {}, null, 2)}</pre></Show>
    </Section>
    <Show when={props.readOnly}><p class={css.dimt}>閲覧のみ</p></Show>
    <Show when={!props.readOnly && !permitted()}><p role="alert" class={css.wt}>内容と版を照合できないため、返事を送れません。</p></Show>
    <Show when={permitted() && providerRun(current())}>
      <div class={css.opts}><button type="button" class={css.go} onClick={() => props.dots.open('sns', current().content_item_id ? 'item~' + current().content_item_id + '~variants' : undefined)}>SNSで投稿を確認</button></div>
    </Show>
    <Show when={permitted() && ['dlsite', 'fanza'].includes(current().platform || String(current().payload?.platform))}>
      <Package row={current()} />
      <Show when={current().action_type === 'media.release_product' && current().owner_user_id === props.screen.user?.id}>
        <Loading fallback={<p class={css.dimt}>配布物を読み込んでいます…</p>}><Deliverable screen={props.screen} row={current()} /></Loading>
      </Show>
    </Show>
    <Show when={decidable() && state() !== 'approved'}>
      <Pick disabled={disabled()} busy={changes.busy()} answerLabel="修正内容" write={props.dots.desk ? rewrite : undefined}
        choose={value => decide(value === 'yes', value === 'yes' ? '承認' : '見送り')}
        options={[{ value: 'yes', label: state() === 'proposed' ? 'この内容で承認' : 'もう一度承認' },
          ...(state() === 'proposed' ? [{ value: 'no', label: '見送り' }] : [])]} />
    </Show>
    <Show when={permitted() && manualRun(current()) && state() === 'approved' && !running()}>
      <Pick disabled={disabled()} busy={changes.busy()} choose={value => value === 'start' ? start() : decide(false, '見送り')} write={props.dots.desk ? rewrite : undefined}
        answerLabel="修正内容" options={[
          { value: 'start', label: '手動送信の開始を記録' },
          { value: 'no', label: '承認を取り消して見送り' }]} />
    </Show>
    <Show when={permitted() && current().version && (state() === 'uncertain' || manualRun(current()) && state() === 'attempting' && attempt())}>
      <Section title={state() === 'uncertain' ? '結果の照合' : '送信の結果'}>
        <Evidence reconcile={state() === 'uncertain'} disabled={disabled()} submit={finish} screen={props.screen} version={current().version!} />
      </Section>
    </Show>
    <Show when={decidable() && others().length}>
      <details><summary>別の下書きに差し替え</summary>
        <div class={css.fieldset} style={{ 'margin-top': '10px' }}>
          <Labeled name="差し替える下書き">
            <select name="draft_id" value={revision()} onChange={e => setRevision(e.currentTarget.value)}>
              <option value="">選択してください</option>
              <For each={others()}>{draft => <option value={String(draft.id)}>第{String(draft.version ?? '—')}版 · {nonempty(draft.message) ? draft.message.slice(0, 40) : '本文なし'}</option>}</For>
            </select>
          </Labeled>
          <div class={css.opts}><button type="button" class={css.btn} disabled={disabled() || !revision()} onClick={() =>
            commit('/revise', { expected_version: current().version, application_draft_id: revision() }, '下書きを差し替えました。')}>承認を解除して差し替え</button></div>
        </div>
      </details>
    </Show>
  </>}</Show>;
}

/** 確認の右側。募集文か投稿の詳細と、これまでの記録。 */
export function ActionSide(props: { query: ActionQuery; dots: Dots }) {
  const row = () => props.query.data();
  const opportunity = createQuery<Schema['OpportunityDetailResponse']>(() => row()?.opportunity_id ? entity('opportunities', row()!.opportunity_id!) : undefined);
  return <Show when={row()} fallback={<ReadState busy={props.query.busy()} error={props.query.error()} retry={() => void props.query.reload()} />}>{current => <>
    <Show when={current().opportunity_id}>{id => <>
      <ReadState busy={opportunity.busy()} error={opportunity.error()} retry={() => void opportunity.reload()} present={!!opportunity.data()} />
      <Show when={opportunity.data()?.source_text}>{text => <Posting text={text()} />}</Show>
      <div class={css.opts}>
        <button type="button" class={css.lnk} onClick={() => props.dots.open('work', id())}>案件で開く ›</button>
        <Show when={sourceUrl(current().source_url)}>{url => <a class={css.lnk} href={url()} target="_blank" rel="noopener noreferrer">募集ページを開く ↗</a>}</Show>
      </div>
    </>}</Show>
    <Show when={!current().opportunity_id}>
      <Facts rows={[['投稿先', serviceName(current().platform ?? '')], ['作成', date(current().created_at)], ['添付', current().artifact_hashes?.length ? current().artifact_hashes!.length + '件' : '']]} />
      <div class={css.opts}>
        <Show when={current().content_item_id}>{id => <button type="button" class={css.lnk} onClick={() => props.dots.open('sns', 'item~' + id())}>SNSで開く ›</button>}</Show>
        <Show when={sourceUrl(current().source_url)}>{url => <a class={css.lnk} href={url()} target="_blank" rel="noopener noreferrer">対象のページを開く ↗</a>}</Show>
      </div>
    </Show>
    <Show when={current().attempts?.length}>
      <Section title="実行履歴"><For each={current().attempts}>{attempt => <div class={css.item}>
        <b>{stateName(nonempty(attempt.status) ? attempt.status : '')}</b>
        <p>{[date(nonempty(attempt.started_at) ? attempt.started_at : null), attempt.result_summary, attempt.error_message, attempt.evidence_note].filter(nonempty).join(' · ')}</p>
      </div>}</For></Section>
    </Show>
    <Show when={current().receipt}>{receipt => <details><summary>受付の記録</summary><pre class={css.code}>{JSON.stringify(receipt(), null, 2)}</pre></details>}</Show>
    <Show when={current().timeline?.length}>
      <details><summary>操作の履歴</summary><For each={current().timeline}>{event => <p class={css.dimt}>{date(nonempty(event.created_at) ? event.created_at : null)} · {stateName(String(event.event_type ?? ''))}</p>}</For></details>
    </Show>
    <details><summary>版と照合用の値</summary>
      <p class={css.dimt}>記録 {current().version} · 内容 {current().action_version}</p>
      <p class={css.code}>{current().payload_hash}</p>
      <For each={current().artifact_hashes}>{value => <p class={css.code}>添付 {value}</p>}</For>
    </details>
  </>}</Show>;
}
