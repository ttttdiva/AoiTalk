import { Show } from 'solid-js';
import type { Load } from '../tasks/data';

export function Notice(props:{query:Load<unknown>}) {
  return <>
    <Show when={props.query.busy()}><p role="status">読み込み中…</p></Show>
    <Show when={props.query.error()}><p role="alert">{props.query.error()}
      <button onClick={() => props.query.reload()}>再試行</button></p></Show>
  </>;
}
