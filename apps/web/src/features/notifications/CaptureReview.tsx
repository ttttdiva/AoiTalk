import { createSignal, For, onSettled, Show } from 'solid-js';
import { ApiError, message, type ScreenProps } from '../../platform';
import { Dialog } from '../../shell/Tools';
import {
  loadReview, readOpenedReview, submitReview, validId, type Advice,
  type CaptureAction, type Exchange, type Review,
} from './capture';
import styles from './notifications.module.css';

const descriptions: [string,string][] = [
  ['problem','課題'],['preconditions','前提'],['symptoms','症状'],['root_cause','原因'],
  ['resolution','解決策'],['procedure','手順'],['verification','確認方法'],['pitfalls','注意事項'],
  ['environment_constraints','環境の制約'],['known_uncertainty','未確認の点'],
];

function line(value:unknown): string {
  if (typeof value === 'string') return value;
  if (!value || typeof value !== 'object') return '';
  const row = value as Record<string,unknown>;
  return ['title','text','description','action','expected','result','command','note','avoidance']
    .map(key => row[key]).filter(text => typeof text === 'string').join(' · ');
}

function preview(value:unknown) {
  return (Array.isArray(value) ? value : [value]).map(line).filter(Boolean).join('\n');
}

export function CaptureReview(props: {screen:ScreenProps; id:string; close:()=>void}) {
  const [review, setReview] = createSignal<Review|null>(null);
  const [text, setText] = createSignal('');
  const [advice,setAdvice] = createSignal<Advice|null>(null);
  const [pending,setPending] = createSignal(false);
  const [blocked,setBlocked] = createSignal(false);
  const [failure,setFailure] = createSignal('');
  const [done,setDone] = createSignal('');
  const [owner] = createSignal(() => props.screen.user?.id ?? '');
  const controller = new AbortController();
  const {signal} = controller;
  let thread:Exchange[] = [];
  let closed = false;
  let generation = 0;
  const permitted = () => props.screen.online && owner() === props.screen.user?.id && !signal.aborted;
  const canLeave = () => closed || (!pending() &&
    (!text().trim() || window.confirm('入力中の内容を破棄して候補の確認を終了しますか？')));
  function close() {
    if (!canLeave()) return;
    closed = true;
    controller.abort();
    props.close();
  }
  async function load() {
    const ticket = ++generation;
    setFailure('');
    setReview(null);
    setBlocked(true);
    setAdvice(null);
    thread = [];
    try {
      const current = await loadReview(props.id, owner(),signal);
      if (!permitted() || ticket !== generation) return;
      setReview(current);
      setBlocked(false);
    } catch (error) {
      if (!signal.aborted && ticket === generation) setFailure(message(error));
    }
  }
  function opened(item: Review) {
    // Entered only once the authoritative, version-matched review is mounted.
    onSettled(() => {
      if (!permitted() || item !== review()) return;
      void readOpenedReview(item,owner(),signal).catch(() => {
        if (!signal.aborted && item === review()) setFailure('既読の反映を確認できません。');
      });
    });
  }
  onSettled(() => {
    const removeGuard = props.screen.registerGuard(canLeave);
    void load();
    return () => { controller.abort(); removeGuard(); };
  });
  const ready = () => permitted() && !pending() && !blocked();
  async function commit(action:CaptureAction, option?:string) {
    const item = review();
    if (!item || !ready()) return;
    if (action === 'publish' && !window.confirm('この候補をプロジェクトのDocsに反映しますか？')) return;
    if (action === 'dismiss' && !window.confirm('この候補を見送りますか？')) return;
    if (option && text().trim() && !window.confirm('入力中の文章を使わず、選択肢で回答しますか？')) return;
    setPending(true);
    setFailure('');
    try {
      const result = await submitReview(item, owner(), signal, action, text(), option, thread);
      if (!permitted()) return;
      if ('response' in result) {
        thread = result.thread;
        setAdvice(result.response);
      } else {
        setReview(null);
        setDone(result.confirmation);
      }
      setText('');
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ApiError && [401,403,404,409,412].includes(error.status)) {
        setReview(null);
        setText('');
        setAdvice(null);
        thread = [];
        setFailure('状態または権限が変わりました。');
      } else {
        setFailure('操作の結果を確認できません。');
      }
      setBlocked(true);
    } finally {
      if (!signal.aborted) setPending(false);
    }
  }
  return <Dialog name="ナレッジ候補の確認" close={close}>
    <div class={styles.review}>
      <Show when={failure()}><p role="alert">{failure()}</p></Show>
      <Show when={blocked() && failure()}>
        <button class="outline" disabled={!permitted() || pending()} onClick={() => { void load(); }}>最新の状態を取得</button>
      </Show>
      <Show when={!review() && !failure() && !done()}>
        <p role="status">{permitted() ? '通知と候補の状態を確認中…' : '未接続'}</p>
      </Show>
      <Show when={done()}>
        <p role="status">{done()}</p>
        <button class="primary" onClick={close}>通知に戻る</button>
      </Show>
      <Show keyed when={review()}>{item => {
        opened(item);
        const {detail,question} = item;
        const context = detail.review_context;
        const target = context?.publication_target;
        const source = context?.source_task;
        return <>
          <h3>{question?.title || line(detail.draft?.title) || 'Docsへの反映候補'}</h3>
          <Show when={context?.review_reason}><p>{context?.review_reason}</p></Show>
          <Show when={question?.message && question.message !== context?.review_reason}>
            <p>{question?.message}</p>
          </Show>
          <Show when={detail.draft}>
            <dl>
              <For each={descriptions}>{([key,label]) => (
                <Show when={preview(detail.draft?.[key])}>{value => <>
                  <dt>{label}</dt><dd>{value()}</dd>
                </>}</Show>
              )}</For>
            </dl>
          </Show>
          <Show when={target}>
            <p>反映先　{target?.action === 'create' ? '新規ノード' :
              target?.action === 'update' ? '既存ノードを更新' : '変更なし'}　{target?.title}</p>
          </Show>
          <Show when={detail.sources?.length || context?.chat_sessions?.length || source}>
            <details><summary>参照した資料と会話</summary>
              <Show when={source && validId(source.id)}>
                <button class="outline" onClick={() => props.screen.navigate('tasks',String(source?.id))}>
                  {line(source?.title) || '元のタスクを開く'}
                </button>
              </Show>
              <For each={context?.chat_sessions}>{chat => (
                <Show when={validId(chat.id)}>
                  <button class="outline" onClick={() => props.screen.navigate('chat',chat.id)}>
                    {chat.title || '参照した会話を開く'}
                  </button>
                </Show>
              )}</For>
              <For each={detail.sources}>{source => (
                <div><strong>{source.title || source.kind}</strong><p>{source.summary}</p></div>
              )}</For>
            </details>
          </Show>
          <Show when={detail.can_write === true} fallback={<p class="muted">閲覧のみ</p>}>
            <div class={styles.row}>
              <For each={question?.options}>{choice => (
                <Show when={choice.id && choice.label}>
                  <button class="outline" disabled={!ready()} onClick={() => { void commit('answer',choice.id); }}>
                    {choice.label}
                  </button>
                </Show>
              )}</For>
            </div>
          </Show>
          <label>{question && detail.can_write ? '回答またはAIへの質問' : 'AIへの質問'}
            <textarea rows={3} maxlength={2000} value={text()} disabled={!ready()}
              onInput={e => setText(e.currentTarget.value)} />
          </label>
          <Show when={advice()}>{reply => <div role="status">
            <strong>AIの回答</strong>
            <p>{reply().reply}</p>
            <Show when={reply().rephrased_question}><p>{reply().rephrased_question}</p></Show>
            <Show when={reply().action === 'discard_candidate'}>
              <p>AIの提案　見送り（未実行）</p>
            </Show>
          </div>}</Show>
          <Show when={pending()}><p role="status">処理中…</p></Show>
          <div class={styles.row}>
            <Show when={question && detail.can_write === true}>
              <button class="primary" disabled={!ready() || !text().trim()}
                onClick={() => { void commit('answer'); }}>回答を保存</button>
            </Show>
            <Show when={!question && detail.can_publish === true && detail.can_write === true}>
              <button class="primary" disabled={!ready()} onClick={() => { void commit('publish'); }}>Docsに反映</button>
            </Show>
            <button class="outline" disabled={!ready() || !text().trim()}
              onClick={() => { void commit('review'); }}>AIに確認</button>
            <Show when={detail.can_write === true}>
              <button disabled={!ready()} onClick={() => { void commit('dismiss'); }}>見送る</button>
            </Show>
          </div>
        </>;
      }}</Show>
    </div>
  </Dialog>;
}
