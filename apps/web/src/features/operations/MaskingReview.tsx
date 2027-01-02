import { createSignal, For, onSettled, Show } from 'solid-js';

import { showModal } from '../../shell/layers';
import {
  addMask, categoryLabel, editsOf, fieldLabel, highlight, isWireKey, leaves, maskAgain, restore, rewrite,
  type Edits, type Leaf, type Redaction, type State,
} from './maskingDraft';
import styles from './MaskingReview.module.css';

export type ReviewItem = {
  destination: string; provider: string; description: string; warning: string; risk: string;
  original: string; candidate: string; masked: boolean; findings: string[];
  redactions: Redaction[]; manualStart: number;
};

/** クラウドへ送る前に、原文と伏せた後を並べて確かめる画面。 */
export function MaskingReview(props: {
  item: ReviewItem;
  send: (text: string, edits?: Edits) => void;
  cancel: () => void;
}) {
  const [state, setState] = createSignal<State>(() => ({ draft: props.item.candidate, added: [], restored: [] }));
  const [open, setOpen] = createSignal(true);
  const [word, setWord] = createSignal('');
  const [problem, setProblem] = createSignal('');

  const original = () => leaves(props.item.original);
  const draft = () => leaves(state().draft);
  const originalAt = (path: string) => original().find(row => row.path === path)?.value ?? '';
  const rows = (): Redaction[] => [
    ...props.item.redactions,
    ...state().added.filter(item => !props.item.redactions.some(row => row.placeholder === item.placeholder))
      .map(item => ({ placeholder: item.placeholder, original: item.value, category: 'MANUAL', restorable: true })),
  ];
  const hidden = () => rows().filter(row => !state().restored.includes(row.placeholder)).map(row => row.original);
  const content = (leaf: Leaf) => !isWireKey(leaf.key) || originalAt(leaf.path) !== leaf.value;
  const fields = () => draft().map((leaf, index) => ({ leaf, index })).filter(row => content(row.leaf));
  const others = () => draft().filter(leaf => !content(leaf));
  const count = () => rows().length - state().restored.length;
  const ready = () => !!state().draft.trim();
  const submit = () => { if (ready()) props.send(state().draft, editsOf(state())); };

  function change(next: State | string) {
    if (typeof next === 'string') return setProblem(next);
    setProblem('');
    setState(next);
  }

  function add() {
    const next = addMask(state(), word(), props.item.original, rows(), props.item.manualStart);
    change(next);
    if (typeof next !== 'string') setWord('');
  }

  /** 原文で文字を選んだら、伏せる語の欄へ入れる。 */
  function pick() {
    const selected = window.getSelection()?.toString().trim();
    if (selected && !selected.includes('\n')) setWord(selected);
  }

  function Dialog() {
    let panel!: HTMLDialogElement;
    onSettled(() => {
      if (!panel.open) showModal(panel);
    });
    return (
      <dialog ref={panel} class={styles.dialog} aria-label="外部送信の確認"
        onCancel={event => { event.preventDefault(); setOpen(false); }}>
        <header class={styles.header}>
          <div>
            <h2>外部送信の確認 · {props.item.destination}</h2>
            <p>{props.item.provider}</p>
          </div>
          <button type="button" class="outline" onClick={() => setOpen(false)}>あとで確認</button>
        </header>
        <div class={styles.body}>
          <Show when={props.item.description}><p>{props.item.description}</p></Show>
          <Show when={props.item.warning}><p role="alert">{props.item.warning}</p></Show>
          <div class={styles.columns}>
            <section aria-label="伏せた語" class={styles.masks}>
              <h3>伏せた語（{count()}件）</h3>
              <form class={styles.add} onSubmit={event => { event.preventDefault(); add(); }}>
                <label>追加で伏せる語
                  <input value={word()} autocomplete="off"
                    onInput={event => setWord(event.currentTarget.value)} />
                </label>
                <button type="submit" class="outline" disabled={!word().trim()}>伏せる</button>
              </form>
              <Show when={problem()}><p role="alert">{problem()}</p></Show>
              <Show when={rows().length} fallback={
                <Show when={props.item.findings.length} fallback={<p>伏せた語はありません。</p>}>
                  <For each={props.item.findings}>{finding => <p>{finding}</p>}</For>
                </Show>}>
                <ul>
                  <For each={rows()} keyed={row => row.placeholder}>{row => {
                    const off = () => state().restored.includes(row().placeholder);
                    return (
                      <li data-off={off() || undefined}>
                        <span>{categoryLabel(row().category)}</span>
                        <strong>{row().original}</strong>
                        <code>{off() ? 'そのまま送る' : row().placeholder}</code>
                        <Show when={row().restorable} fallback={<span>戻せません</span>}>
                          <button type="button" class="outline"
                            aria-label={row().original + (off() ? 'を伏せる' : 'の伏せ字を戻す')}
                            onClick={() => change(off() ? maskAgain(state(), row()) : restore(state(), row()))}>
                            {off() ? '伏せる' : '戻す'}
                          </button>
                        </Show>
                      </li>
                    );
                  }}</For>
                </ul>
              </Show>
            </section>
            <div class={styles.main}>
              <div class={styles.heads} aria-hidden="true"><span>原文</span><span>送信する内容</span></div>
              <For each={fields()} keyed={row => row.index}>{row => {
                const label = () => fieldLabel(row().leaf, draft());
                return (
                  <section class={styles.field} aria-label={label()}
                    data-same={originalAt(row().leaf.path) === row().leaf.value || undefined}>
                    <h3>{label()}
                      <Show when={originalAt(row().leaf.path) === row().leaf.value}><small>変更なし</small></Show>
                    </h3>
                    <div class={styles.pair}>
                      <pre class={styles.text} aria-label={'原文 ' + label()} onPointerUp={pick} onKeyUp={pick} tabindex={0}>
                        <For each={highlight(originalAt(row().leaf.path), hidden())}>{part =>
                          part.marked ? <mark>{part.text}</mark> : part.text}</For>
                      </pre>
                      <textarea class={styles.text} autocomplete="off" spellcheck="false"
                        aria-label={row().leaf.path ? '実際に送信する内容 ' + label() : '実際に送信する内容'}
                        aria-keyshortcuts="Control+Enter Meta+Enter"
                        value={row().leaf.value}
                        onInput={event => {
                          const text = event.currentTarget.value;
                          const index = row().index;
                          change({ ...state(), draft: rewrite(state().draft, (value, at) => at === index ? text : value) });
                        }}
                        onKeyDown={event => {
                          if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.shiftKey ||
                              event.altKey || !(event.ctrlKey || event.metaKey) || event.key !== 'Enter') return;
                          event.preventDefault();
                          event.stopPropagation();
                          if (!event.repeat) submit();
                        }} />
                    </div>
                  </section>
                );
              }}</For>
              <Show when={others().length}>
                <details><summary>その他の送信項目（{others().length}件）</summary>
                  <dl class={styles.others}><For each={others()}>{leaf => <><dt>{leaf.path}</dt><dd>{leaf.value}</dd></>}</For></dl>
                </details>
              </Show>
            </div>
          </div>
        </div>
        <footer class={styles.actions}>
          <button type="button" class="outline" onClick={() => props.cancel()}>送信を拒否</button>
          <button type="button" class="primary" onClick={submit} disabled={!ready()}>この内容を送信</button>
        </footer>
      </dialog>
    );
  }

  return (
    <>
      <h3>外部送信の確認 · {props.item.destination}</h3>
      <p>伏せた語　{props.item.masked ? count() : 0}件</p>
      <div class={styles.inline}>
        <button type="button" class="outline" onClick={() => props.cancel()}>送らない</button>
        <button type="button" class="primary" onClick={() => setOpen(true)}>原文と比べて確認</button>
      </div>
      <Show when={open()}><Dialog /></Show>
    </>
  );
}
