import { showContextMenu } from '../../shell/layers';
import { createSignal, For, onSettled, Show } from 'solid-js';
import { Modal } from './Controls';
import { address, checkedApi, group, size, when, type Entry, type Source } from './locations';
import css from './files.module.css';

export type Action = { key:string; label:string; run:()=>void };
export type Context = { x:number; y:number; item?:Entry };

export function ItemMenu(props:{context:Context; actions:Action[]; close:()=>void}) {
  let pane!: HTMLDialogElement;
  onSettled(() => {
    const origin = document.activeElement;
    const dismiss = showContextMenu(pane);
    pane.querySelector<HTMLButtonElement>('button')?.focus();
    const position = props.context;
    pane.style.left = Math.max(4,Math.min(position.x,innerWidth - pane.offsetWidth - 8)) + 'px';
    pane.style.top = Math.max(4,Math.min(position.y,innerHeight - pane.offsetHeight - 8)) + 'px';
    return () => {
      dismiss();
      if (origin instanceof HTMLElement && origin.isConnected) origin.focus({preventScroll:true});
    };
  });
  function execute(action:Action) {
    props.close();
    action.run();
  }
  function keys(e:KeyboardEvent) {
    if (e.defaultPrevented || e.isComposing || e.keyCode === 229 || e.ctrlKey || e.altKey || e.metaKey) return;
    const key = e.key.toUpperCase();
    const buttons = Array.from(pane.querySelectorAll('button'));
    const at = buttons.findIndex(item => item === document.activeElement);
    const target = key === 'HOME' ? 0 : key === 'END' ? buttons.length - 1 :
      key === 'ARROWDOWN' ? (at + 1) % buttons.length :
      key === 'ARROWUP' ? (at + buttons.length - 1) % buttons.length : -1;
    if (target >= 0) { e.preventDefault(); buttons[target]?.focus(); return; }
    const action = props.actions.find(item => item.key === key);
    if (action) { e.preventDefault(); if (!e.repeat) execute(action); }
  }
  return <dialog class={css.context} aria-label="ファイル操作" ref={pane} onKeyDown={keys}
    onCancel={event => {event.preventDefault(); props.close();}}>
    <div role="menu" aria-label={props.context.item?.name || 'このフォルダ'}>
      <For each={props.actions}>{action =>
        <button role="menuitem" aria-keyshortcuts={action.key} onClick={() => execute(action)}>
          {action.label}<kbd>{action.key}</kbd>
        </button>}
      </For>
    </div>
  </dialog>;
}

interface Details {created_at?:string; modified_at?:string; size_bytes?:number; item_count?:number; type?:string}
export function Properties(props:{source:Source; item:Entry; close:()=>void}) {
  const [details, setDetails] = createSignal<Details>();
  const [error,setError] = createSignal(false);
  const path = () => props.item.recordTable ? props.item.name : address(props.source,props.item.path);
  onSettled(() => {
    if (!['user','workspace','host'].includes(props.source.kind) || props.item.recordTable) return;
    const controller = new AbortController();
    void checkedApi<Details>('/api/explorer/info?path=' + encodeURIComponent(path()),{signal:controller.signal})
      .then(value => { if (!controller.signal.aborted) setDetails(value); })
      .catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  });
  return <Modal title="プロパティ" close={props.close}>
    <dl class={css.properties}>
      <dt>名前</dt><dd>{props.item.name}</dd><dt>場所</dt><dd>{path()}</dd>
      <dt>種類</dt><dd>{details()?.type || group(props.item)}</dd>
      <dt>{props.item.directory ? '項目数' : 'サイズ'}</dt>
      <dd>{props.item.directory ? details()?.item_count ?? props.item.count ?? '—' : size(details()?.size_bytes ?? props.item.size)}</dd>
      <Show when={details()?.created_at}><dt>作成日時</dt><dd>{when(details()?.created_at)}</dd></Show>
      <dt>更新日時</dt><dd>{when(details()?.modified_at ?? props.item.modified)}</dd>
    </dl>
    <Show when={error()}><p role="alert">最新の情報を取得できません。一覧の情報を表示しています。</p></Show>
  </Modal>;
}
