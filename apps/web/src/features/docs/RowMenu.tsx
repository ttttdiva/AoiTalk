import { copyWithFeedback } from '../../shell/copyFeedback';
import { docRef, PointAction } from '../work/side/resourcePoint';
import { showContextMenu } from '../../shell/layers';
import { createMemo, createSignal, onSettled, Show, untrack } from 'solid-js';
import { api, ApiError, json } from '../../platform';
import { browse, idPart, save } from './api';
import type { Edit } from './editor';
import type { Lines } from './inline';
import { allowed, explicitBlank, label, typedBlock, type Branch, type Doc } from './model';
import { checkbox, duplicate, outlineError, presentation } from './outlineActions';
import type { Tree } from './resources';
import s from './docs.module.css';

export type MenuPosition = {node:Doc; trigger:HTMLElement; x:number; y:number};

export function RowMenu(props:{
  position: MenuPosition; tree:Tree; page:Branch; lines:Lines;
  edit:Edit; close:()=>void; online:boolean; sidebar?:boolean; cleaned:(node:Doc,ids:string[],warning?:string)=>void;
}) {
  const [busy,setBusy] = createSignal(false);
  const [issue,setIssue] = createSignal('');
  const [canCleanup,setCanCleanup] = createSignal(false);
  let dialog!:HTMLDialogElement;
  let working = false;
  const controller = new AbortController();
  const node = () => props.position.node;
  const path = createMemo(() => [...props.page.ancestors,...(props.page.parent ? [props.page.parent] : [])]);
  const canWrite = () => props.online && allowed(node(),'title',path());
  const firstTag = () => props.tree.status('')?.page?.supertags?.[0];
  function close() {
    if (!working) props.close();
  }
  async function execute(run:(signal:AbortSignal)=>Promise<unknown>) {
    if (working) return;
    setIssue('');
    working = true;
    setBusy(true);
    try {
      await run(controller.signal);
      if (!controller.signal.aborted) props.close();
    } catch (error) {
      if (!controller.signal.aborted) setIssue(outlineError(error));
    } finally {
      working = false;
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  function edit(type:'move'|'delete'|'add'|'edit'|'aliases') {
    const value = node();
    close();
    if (type === 'move') props.edit({type,node:value,keep:!!props.sidebar});
    else props.edit({type,node:value});
  }
  function openPanel() {
    const id = node().id;
    close();
    props.lines.openPanel(id);
  }
  function cleanupUrl(item:Doc) {
    const key = item.system_key ?? '';
    const project = item.project_id || /^project_information:(?:duplicate:)?([a-zA-Z0-9_-]+)/.exec(key)?.[1];
    return project && (key.startsWith('project_information:') || item.lifecycle?.kind === 'project_information') ?
      '/api/projects/' + idPart(project) + '/information/cleanup' : '';
  }
  function cleanup() {
    const item = node();
    const url = cleanupUrl(item);
    if (!url || !canCleanup() || !window.confirm('「' + label(item) + '」と配下の古い案件情報をクリーンアップしますか？')) return;
    const cleaned = props.cleaned;
    void execute(async signal => {
      const result = await api<{cleaned:boolean;archived_node_ids:string[];task_binding_error?:string|null}>(url,
        {...json('POST',{node_id:item.id,cascade:true,expected_updated_at:item.updated_at}),signal});
      if (!result.cleaned || !Array.isArray(result.archived_node_ids) || !result.archived_node_ids.includes(item.id))
        throw new ApiError(409,'クリーンアップ結果を確認できません。');
      if (!signal.aborted) cleaned(item,result.archived_node_ids,result.task_binding_error || undefined);
    });
  }
  async function exportRows(signal:AbortSignal) {
    const source = node();
    const lines:string[] = [];
    const visited = new Set<string>();
    async function append(item:Doc,depth:number) {
      signal.throwIfAborted();
      if (visited.has(item.id)) throw new ApiError(409,'階層が変更されました。');
      visited.add(item.id);
      const content = typedBlock(item) ? String(item.body_json?.content ?? '') : item.title;
      lines.push((depth ? '  '.repeat(depth)+'- ' : '') + content);
      let cursor:string|null = null;
      do {
        const branch:Branch = await browse(item.id,cursor,signal);
        const parents = new Set(branch.has_children_ids);
        for (const child of branch.nodes) {
          if (parents.has(child.id)) await append(child,depth+1);
          else lines.push('  '.repeat(depth+1) + '- ' + (typedBlock(child) ? String(child.body_json?.content ?? '') : child.title));
        }
        cursor = branch.next_cursor;
      } while (cursor);
    }
    await append(source,0);
    signal.throwIfAborted();
    await copyWithFeedback(lines.join('\n'), '階層をコピーしました');
  }
  function onKey(event:KeyboardEvent) {
    if (event.isComposing || event.keyCode === 229 || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    const buttons = Array.from(dialog.querySelectorAll<HTMLButtonElement>('button[data-key]:enabled'));
    const code = event.key.toUpperCase();
    const target = buttons.find(button => button.dataset.key === code);
    if (target) {
      event.preventDefault();
      if (!event.repeat) target.click();
      return;
    }
    const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      buttons[(index + buttons.length + (event.key === 'ArrowDown' ? 1 : -1))%buttons.length]?.focus();
    }
  }
  onSettled(() => {
    const origin = props.position.trigger;
    const item = untrack(node);
    const url = cleanupUrl(item);
    if (url) {
      void api<{can_cleanup:boolean}>(url + '?node_id=' + encodeURIComponent(item.id),
        {signal:controller.signal,cache:'no-store'})
        .then(result => { if (!controller.signal.aborted) setCanCleanup(result.can_cleanup === true); })
        .catch(() => { /* A missing positive server decision never authorises cleanup. */ });
    }
    const unregister = props.lines.guard(() => !working);
    const dismiss = showContextMenu(dialog);
    // Read both dimensions before positioning to avoid forcing a second layout.
    const width=dialog.offsetWidth;
    const height=dialog.offsetHeight;
    dialog.style.left = Math.max(8,Math.min(props.position.x,window.innerWidth-width-8)) + 'px';
    dialog.style.top = Math.max(8,Math.min(props.position.y,window.innerHeight-height-8)) + 'px';
    dialog.querySelector<HTMLButtonElement>('button[data-key]')?.focus({preventScroll:true});
    return () => {
      unregister();
      controller.abort();
      dismiss();
      if (origin.isConnected) origin.focus({preventScroll:true});
    };
  });
  return <dialog ref={dialog} aria-label={props.sidebar ? 'ページの操作' : '段落の操作'}
    class={s.rowMenu} onKeyDown={onKey}
    onCancel={event => {event.preventDefault();close();}}>
      <Show when={props.sidebar}>
        <button disabled={busy()} data-key="O" onClick={() => {const id=node().id; close(); props.lines.open(id);}}>開く<kbd>O</kbd></button>
        <button disabled={busy()} data-key="S" onClick={openPanel}>右パネルで開く<kbd>S</kbd></button>
        <button disabled={busy()} data-key="L" onClick={() => void execute(() =>
          copyWithFeedback('[[node:' + node().id + '|' + node().title.replaceAll(']','').trim() + ']]', 'チャット用参照をコピーしました'))}>チャット用参照をコピー<kbd>L</kbd></button>
        <Show when={canWrite()}>
          <button disabled={busy()} data-key="R" onClick={() => edit('edit')}>名前の変更<kbd>R</kbd></button>
        </Show>
      </Show>
      <Show when={!props.sidebar && canWrite()}>
        <button disabled={busy()} aria-label="内容と形式を編集" data-key="E" onClick={()=>edit('edit')}>内容と形式を編集<kbd>E</kbd></button>
      </Show>
      <PointAction target={()=>docRef(node())} close={close} disabled={busy()} shortcut="F"/>
      <button disabled={busy()} data-key="C" onClick={() => void execute(() => copyWithFeedback(node().id, 'ノードIDをコピーしました'))}>ノードIDをコピー<kbd>C</kbd></button>
      <Show when={canWrite() && !node().system_key && (props.page.parent ? allowed(props.page.parent, 'child',props.page.ancestors) : props.page.can_create_root === true)}>
        <button disabled={busy()} data-key="U" onClick={() => void execute(signal => duplicate(props.tree,node(),signal))}>複製<kbd>U</kbd></button>
      </Show>
      <Show when={canWrite() && !node().system_key && !explicitBlank(node())}>
        <button disabled={busy()} onClick={() => edit('aliases')}>エイリアス編集</button>
      </Show>
      <Show when={props.online && allowed(node(),'delete',path())}>
        <button class={s.danger} disabled={busy()} data-key="D" onClick={() => edit('delete')}>削除<kbd>D</kbd></button>
      </Show>
      <Show when={props.online && allowed(node(),'move',path())}>
        <button disabled={busy()} data-key="M" onClick={() => edit('move')}>{props.sidebar ? '参照を残して移動' : '別ページへ移動'}<kbd>M</kbd></button>
      </Show>
      <Show when={!props.sidebar && canWrite() && node().node_type === 'node' && !node().system_key && !typedBlock(node()) && !explicitBlank(node())}>
        <button disabled={busy()} data-key="T" onClick={() => void execute(signal => checkbox(props.tree,node(),signal))}>
          {node().body_json?.block_type === 'checkbox' ? 'チェック切替' : 'タスク化'}<kbd>T</kbd>
        </button>
      </Show>
      <Show when={!props.sidebar && props.online && allowed(node(),'tag',path())}>
        <button disabled={busy()} data-key="G" onClick={() => {
          const tag = firstTag();
          if (tag) void execute(signal => save({kind:'add',node:node(),data:{supertag_id:tag.id}},signal));
          else edit('add');
        }}>{firstTag() ? '先頭タグ「' + firstTag()!.name + '」を付与' : 'タグを付ける'}<kbd>G</kbd></button>
      </Show>
      <Show when={props.sidebar} fallback={
        <button disabled={busy()} data-key="O" onClick={openPanel}>右パネルで開く<kbd>O</kbd></button>
      }>
        <button disabled={busy()} data-key="E" onClick={() => void execute(exportRows)}>エクスポート<kbd>E</kbd></button>
        <Show when={canWrite() && !node().system_key}>
          <button disabled={busy()} data-key="P" onClick={() => void execute(signal =>
            presentation(props.tree,node(),{pinned_sidebar:node().display_props?.pinned_sidebar !== true},signal))}>
            {node().display_props?.pinned_sidebar ? 'ピン留め解除' : 'ピン留め'}<kbd>P</kbd></button>
        </Show>
      </Show>
      <Show when={canCleanup()}>
        <button class={s.danger} disabled={busy() || !props.online} data-key="K" onClick={cleanup}>staleをクリーンアップ<kbd>K</kbd></button>
      </Show>
      <Show when={issue()}><p role="alert">{issue()}</p></Show>
  </dialog>;
}
