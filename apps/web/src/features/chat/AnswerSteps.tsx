import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { phaseNames, stepLines, took, type Phase, type Step } from './steps';
import css from './AnswerSteps.module.css';

// The server's sentences are shown as they are when they are written for the reader.
const readable = /[\u3040-\u30ff\u4e00-\u9fff]/u;

/** What an answer has done and is doing. It stands where the answer will be; once there is text it folds into one line. */
export function AnswerSteps(props: {
  steps: readonly Step[];
  started: number;
  ended?: number | undefined;
  running: boolean;
  phase?: Phase | undefined;
  detail?: string | undefined;
  /** The answer's own text has begun. */
  folded: boolean;
}) {
  const [now, setNow] = createSignal(Date.now());
  const [open, setOpen] = createSignal(false);
  createEffect(() => props.running, running => {
    setNow(Date.now());
    if (!running) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  });
  const lines = createMemo(() => stepLines(props.steps));
  const busy = createMemo(() => lines().some(line => line.state === 'running'));
  const thinking = createMemo(() => props.running && !busy() && !props.folded);
  /** Between two tools the clock starts over: it shows that this moment is moving. */
  const since = createMemo(() => props.steps.reduce((last, step) => Math.max(last, step.ended ?? 0), props.started));
  const total = createMemo(() => took((props.running ? now() : props.ended ?? props.started) - props.started));
  const shown = createMemo(() => !props.folded || open());
  return <Show when={lines().length || thinking()}>
    <div class={css.steps} data-folded={props.folded ? '' : undefined}>
      <Show when={props.folded}>
        <button type="button" class={css.fold} aria-expanded={open() ? 'true' : 'false'} onClick={() => setOpen(value => !value)}>
          <Icon name="chevron" />{lines().length}手順・{total()}</button>
      </Show>
      <Show when={shown()}>
        <ol class={css.list}>
          <For each={lines()} keyed={line => line.id}>{line =>
            <li class={css.line} data-state={line().state}>
              <span class={css.mark}><Icon name={line().state === 'failed' ? 'close' : line().icon} />
                <Show when={line().state === 'running'}><i data-motion="spin" aria-hidden="true" /></Show></span>
              <span class={css.label}>{line().label}</span>
              <Show when={line().target}><span class={css.target} title={line().target}>{line().target}</span></Show>
              <span class={css.fact}>{[line().times > 1 && line().times + '回', line().count !== undefined && line().count + '件',
                line().state === 'failed' && 'できませんでした',
                (line().state === 'running' || (line().ended ?? 0) - line().started >= 2000) &&
                  took((line().ended ?? now()) - line().started)].filter(Boolean).join('・')}</span>
            </li>}
          </For>
          <Show when={thinking()}>
            <li class={css.line} data-state="running">
              <span class={css.mark}><i data-motion="spin" aria-hidden="true" /></span>
              <span class={css.label} role="status">{props.detail && readable.test(props.detail) ? props.detail : phaseNames[props.phase ?? 'thinking']}</span>
              <span class={css.fact}>{took(now() - since())}</span>
            </li>
          </Show>
        </ol>
      </Show>
    </div>
  </Show>;
}
