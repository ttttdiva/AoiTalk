import type { ParentProps } from 'solid-js';
export function Empty(props:ParentProps) {
  return <p class="centered" role="status">{props.children}</p>;
}