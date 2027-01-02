import { Show } from 'solid-js';

import { label, problem, terminal } from './domain';
import type { action } from './async';
import styles from '../apps/sns/workspace.module.css';

export function Status(props: { value?: string | null; text?: string | null }) {
  const tone = () => {
    const value = props.value ?? '';
    if (problem(value)) return styles.problem;
    if (['running', 'active', 'ready', 'succeeded'].includes(value)) return styles.positive;
    return terminal(value) ? styles.ended : styles.neutral;
  };
  return <span class={[styles.badge, tone()]}>{props.text || label(props.value)}</span>;
}

export function ReadState(props: {
  busy: boolean; error: string; retry: () => void; present?: boolean; title?: string;
}) {
  return <>
    <Show when={props.busy && !props.present}><p class={styles.info} role="status">{props.title ?? '読み込んでいます…'}</p></Show>
    <Show when={props.error}>
      <div class={styles.alert} role="alert">
        <span>{props.error}</span>
        <button type="button" class="outline" onClick={() => props.retry()} disabled={props.busy}>再取得</button>
      </div>
    </Show>
  </>;
}

export function ActionState(props: { state: ReturnType<typeof action> }) {
  return <>
    <Show when={props.state.error()}><div role="alert" class={styles.alert}>{props.state.error()}</div></Show>
    <Show when={props.state.notice()}><p class={styles.notice} role="status">{props.state.notice()}</p></Show>
  </>;
}
