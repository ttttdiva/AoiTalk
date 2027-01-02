import { createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';

import { MaskingReview } from './MaskingReview';
import { interaction, nonempty, record, responseFor, type Data, type Decision, type Pending } from './protocol';
import styles from './SessionRequests.module.css';

const handled = new Set([
  'external_model_prompt_request', 'external_llm_permission_request', 'tool_permission_request',
  'ask_user_question_request', 'ask_user_question_closed', 'plan_approval_request', 'aoidots.permission_resolved',
]);

/** Shared by Chat and AoiDots. The caller fences onmessage by socket generation,
 * and calls reset on disconnect. An old button can never authorize a replay.
 */
export function createSessionRequests(
  session: () => string | null | undefined,
  send: (payload: Data) => boolean,
) {
  const [queue, setQueue] = createSignal<Pending[]>([]);
  const [warning, setWarning] = createSignal('');
  const pending = new Map<string, Pending>();
  const closed = new Map<string, number>();
  let expiry: number | undefined;

  function sync() {
    clearTimeout(expiry);
    const now = Date.now();
    let next = Infinity;
    for (const [id, req] of pending) {
      if (req.expires === null) continue;
      if (req.expires <= now) {
        closed.set(id, req.revision);
        pending.delete(id);
      } else next = Math.min(next, req.expires);
    }
    if (next !== Infinity) expiry = window.setTimeout(sync, Math.min(next - now, 2_147_483_647));
    setQueue([...pending.values()]);
  }

  function reset() {
    clearTimeout(expiry);
    pending.clear();
    closed.clear();
    setQueue([]);
    setWarning('');
  }

  function transmit(payload: Data) {
    try { return send(payload); } catch { return false; }
  }

  function answer(req: Pending, decision: Decision) {
    if (pending.get(req.id) !== req || req.sessionId !== session() ||
        (req.expires !== null && req.expires <= Date.now())) {
      sync();
      return false;
    }
    const payload = responseFor(req, decision);
    if (!payload) {
      setWarning('回答内容を確認してください。');
      return false;
    }
    if (!transmit(payload)) {
      setWarning('回答を送信できませんでした。');
      return false;
    }
    setWarning('');
    closed.set(req.id, req.revision);
    pending.delete(req.id);
    sync();
    return true;
  }

  function receive(raw: unknown) {
    if (!record(raw) || typeof raw.type !== 'string' || !handled.has(raw.type)) return false;
    const data = raw.data;
    if (!record(data)) return true;
    const id = data.request_id;
    const sessionId = data.session_id ?? raw.session_id;
    if (!nonempty(id) || !nonempty(sessionId) || sessionId !== session() ||
        (raw.session_id != null && raw.session_id !== sessionId)) return true;
    const current = pending.get(id);
    const revision = typeof data.revision === 'number' && Number.isSafeInteger(data.revision) ? data.revision : 0;
    if (raw.type === 'ask_user_question_closed' || raw.type === 'aoidots.permission_resolved') {
      if (raw.type === 'aoidots.permission_resolved' || !current || current.revision === revision) {
        closed.set(id, Math.max(revision, closed.get(id) ?? 0));
        pending.delete(id);
        sync();
      }
      return true;
    }
    if ((closed.get(id) ?? -1) >= revision || (current && current.revision > revision)) return true;
    const item = interaction(raw.type, data);
    const expires = data.expires_at == null ? null :
      typeof data.expires_at === 'string' ? Date.parse(data.expires_at) : NaN;
    if (!item || (expires !== null && (!Number.isFinite(expires) || expires <= Date.now()))) {
      if (!item && raw.type === 'external_model_prompt_request' && nonempty(data.review_nonce) && nonempty(data.binding_digest)) {
        transmit({ type: 'external_model_prompt_response', data: {
          request_id: id, session_id: sessionId, approved: false, final_payload: '',
          contract_version: 2, review_nonce: data.review_nonce, binding_digest: data.binding_digest,
        } });
      }
      if (!item) setWarning('確認内容に不足があるため許可できません。');
      pending.delete(id);
      closed.set(id, revision);
      sync();
      return true;
    }
    if (current && current.revision === revision &&
        JSON.stringify(current.item) === JSON.stringify(item) && current.expires === expires) return true;
    pending.set(id, { id, sessionId, item, revision, expires });
    sync();
    return true;
  }

  onSettled(() => () => {
    clearTimeout(expiry);
    pending.clear();
    closed.clear();
  });
  return { queue, warning, answer, receive, reset, session, dismiss: () => setWarning('') };
}

export type Controller = ReturnType<typeof createSessionRequests>;

export function DecisionBox(props: { request: Pending; answer: Controller['answer'] }) {
  const [draft, setDraft] = createSignal('');
  const [choices, setChoices] = createSignal<string[]>([]);
  const item = () => props.request.item;
  const choice = () => { const value = item(); return value.kind === 'question' && value; };
  const remote = () => { const value = item(); return value.kind === 'review' && value; };
  const tool = () => { const value = item(); return value.kind === 'tool' && value; };
  const plan = () => { const value = item(); return value.kind === 'plan' && value; };
  const send = (decision: Decision) => props.answer(props.request, decision);
  const submit = () => send({ action: 'submit', text: draft(), choices: choices() });
  const cancel = () => send({ action: 'cancel' });
  return (
    <div class={styles.box}>
      <Switch>
        <Match when={tool()}>{v => <>
          <h3>操作の確認 · {v().name}</h3>
          <p>{v().description}</p>
          <Show when={Object.keys(v().args).length}>
            <pre>{JSON.stringify(v().args, null, 2)}</pre>
          </Show>
          <div class={styles.actions}>
            <button type="button" class="outline" onClick={cancel}>許可しない</button>
            <Show when={v().session}>
              <button type="button" class="outline" onClick={() => send({ action: 'session' })}>この会話中は同じ操作を許可</button>
            </Show>
            <Show when={v().once}>
              <button type="button" class="primary" onClick={() => send({ action: 'approve' })}>今回だけ許可</button>
            </Show>
          </div>
        </>}</Match>
        <Match when={remote()}>{v =>
          <MaskingReview item={v()} cancel={cancel}
            send={(text, edits) => send({ action: 'submit', text, choices: [], edits })} />
        }</Match>
        <Match when={choice()}>{v => <>
          <h3>確認事項</h3><p>{v().question}</p>
          <For each={v().choices}>{value =>
            <label class={styles.option}>
              <input type={v().multiple ? 'checkbox' : 'radio'} name={'choice-' + props.request.id}
                checked={choices().includes(value)} onChange={e => {
                  const checked = e.currentTarget.checked;
                  setChoices(old => checked ? v().multiple ? [...old, value] : [value] : old.filter(item => item !== value));
                }} />
              {value}
            </label>}
          </For>
          <Show when={v().free}><label>回答
            <textarea name="answer" rows={2} value={draft()} onInput={e => setDraft(e.currentTarget.value)} />
          </label></Show>
          <div class={styles.actions}>
            <button type="button" class="outline" onClick={cancel}>キャンセル</button>
            <button type="button" class="primary" disabled={!choices().length && !draft().trim()} onClick={submit}>回答を送信</button>
          </div>
        </>}</Match>
        <Match when={plan()}>{v => <>
          <h3>実行計画の確認 · 第{props.request.revision}版</h3>
          <p>{v().summary}</p><pre>{v().plan}</pre>
          <Show when={v().preview} fallback={<p role="alert">承認対象が一致しません。</p>}>
            {preview => <ol><For each={preview().actions}>{action => <li>
              <strong>{action.tool}</strong>
              <pre>{JSON.stringify(action.arguments, null, 2)}</pre>
              <Show when={action.dynamic_fields.length}>実行時に決まる項目　{action.dynamic_fields.join('、')}</Show>
            </li>}</For></ol>}
          </Show>
          <label>修正の希望
            <textarea name="feedback" rows={2} value={draft()} onInput={e => setDraft(e.currentTarget.value)} />
          </label>
          <div class={styles.actions}>
            <button type="button" class="outline" onClick={cancel}>中止</button>
            <button type="button" class="outline" disabled={!draft().trim()} onClick={submit}>修正を依頼</button>
            <button type="button" class="primary" disabled={!v().preview || !!draft().trim()} onClick={() => send({ action: 'approve' })}>この計画を承認</button>
          </div>
        </>}</Match>
      </Switch>
    </div>
  );
}

export function SessionRequests(props: { state: Controller }) {
  return (
    <section class={styles.pending} aria-label="回答待ち" hidden={!props.state.queue().length && !props.state.warning()}>
        <Show when={props.state.warning()}><div role="alert">{props.state.warning()}
          <button type="button" onClick={() => props.state.dismiss()}>閉じる</button>
        </div></Show>
        <For each={props.state.queue()}>{req =>
          <Show when={req.sessionId === props.state.session()}>
            <DecisionBox request={req} answer={props.state.answer} />
          </Show>}
        </For>
    </section>
  );
}
