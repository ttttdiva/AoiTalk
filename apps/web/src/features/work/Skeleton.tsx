import css from './work.module.css';
export function Skeleton() {
  return <div class={css.skeleton} role="status" aria-busy="true">読み込み中…<i/><i/><i/></div>;
}