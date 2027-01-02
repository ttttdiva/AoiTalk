import { createEffect, createSignal, For, onSettled, Show, type Accessor } from 'solid-js';
import { showFeedback } from '../../shell/copyFeedback';
import { message } from '../../platform';
import { AppMenu } from '../apps/AppMenu';
import { joined, kinds, saveDismissed, type BoardSource, type Conflict, type Numbered } from './boardData';
import { Badge, ProjectDot, type TaskOpen } from './ProjectFields';
import type { Project, Workspace } from './model';
import css from './ProjectBoard.module.css';

export const drawnLinks = 8;
export type Selection = {on:()=>string; pick:(key:string)=>void};
type LinkProps = {rows:readonly Conflict[]; numbered:Numbered; selection:Selection};
export const linkColumns = (rows:readonly Conflict[]) => Math.min(drawnLinks,rows.length) + (rows.length > drawnLinks ? 1 : 0);
const pressed = (selection:Selection, row:Conflict) => selection.on() === row.key ? 'true' : 'false';

export function LinkHeads(props:LinkProps & {onMore?:()=>void}) {
  return <div class={css.links}>
    <For each={props.rows.slice(0,drawnLinks)} keyed={row => row.key}>{row =>
      <button type="button" tabindex={-1} aria-pressed={pressed(props.selection,row())} title={row().summary}
        aria-label={'バッティング'+props.numbered.of(row())+'：'+row().summary} onClick={() => props.selection.pick(row().key)}>
        <Badge row={row()} numbered={props.numbered}/>
      </button>}
    </For>
    <Show when={props.rows.length > drawnLinks}>
      <button type="button" class={css.rest} title={'ほか'+(props.rows.length - drawnLinks)+'件をバッティング一覧で見る'}
        aria-label={'ほか'+(props.rows.length - drawnLinks)+'件のバッティングを一覧で見る'}
        onClick={() => props.onMore?.()}>ほか{props.rows.length - drawnLinks}</button>
    </Show>
  </div>;
}

/** One column is one conflict. The line joins the rows of the projects that collide. */
export function LinkCells(props:LinkProps & {project:Project; order:readonly string[]}) {
  return <div class={css.links}>
    <For each={props.rows.slice(0,drawnLinks)} keyed={row => row.key}>{row => {
      const place = () => {
        const at = props.order.indexOf(props.project.id);
        const ends = row().members.map(member => props.order.indexOf(member.project_id)).filter(index => index >= 0);
        const low = Math.min(...ends), high = Math.max(...ends);
        return {member:ends.includes(at),line:high > low && at >= low && at <= high,top:at === low,bottom:at === high};
      };
      return <button type="button" tabindex={-1} aria-pressed={pressed(props.selection,row())} data-level={row().level}
        data-in={place().member ? 'true' : undefined} data-line={place().line ? 'true' : undefined}
        title={props.numbered.of(row())+' '+row().summary} aria-label={(place().member ? '関係あり：' : '関係なし：')+row().summary}
        style={{'--from':place().top ? '50%' : '-1px','--to':place().bottom ? '50%' : '-1px'}}
        onClick={() => props.selection.pick(row().key)}/>;
    }}</For>
  </div>;
}

export function useConflictDismiss(ctx:()=>Workspace, board:()=>BoardSource) {
  const [error,setError] = createSignal('');
  let undo:ReturnType<typeof showFeedback> | undefined;
  onSettled(() => () => undo?.dismiss());
  const hidden = () => board().data()?.conflicts.filter(row => row.dismissed) ?? [];
  async function dismiss(rows:readonly Conflict[], value:boolean) {
    if (!ctx().online) return setError('オフラインです。再接続後に操作してください。');
    const keys = rows.map(row => row.key);
    board().dismiss(keys,value);
    setError('');
    undo?.dismiss();
    try {
      await saveDismissed(Object.fromEntries(rows.map(row => [row.key,value ? row.fingerprint : null])));
      board().reload();
      if (value) {
        undo = showFeedback('問題なしにしました。',{actions:[
          {label:'元に戻す',run:() => void dismiss(hidden().filter(row => row.key === keys[0]),false)},
        ]});
      }
    } catch (reason) {
      board().dismiss(keys,!value);
      setError(message(reason));
    }
  }
  return {dismiss,error,hidden};
}

export function ConflictItem(props:{
  ctx:Workspace; row:Conflict; numbered:Numbered;
  dismiss:(rows:readonly Conflict[], value:boolean)=>void;
  open:(project:Project)=>void; openTask:(target:TaskOpen)=>void; spaceName:(id:string)=>string;
  all?:boolean|undefined; selected?:boolean|undefined; onSelect?:(()=>void)|undefined; extra?:boolean|undefined; currentProjectId?:string|undefined;
}) {
  const project = (id:string) => props.ctx.projects.find(row => row.id === id);
  const spaces = () => [...new Set(props.row.members.map(member => project(member.project_id)?.space_id ?? 'none'))];
  const members = () => [...new Set(props.row.members.map(member => member.project_id))].flatMap(id => project(id) ?? []);
  const targets = () => props.currentProjectId ? members().filter(row => row.id !== props.currentProjectId) : members();
  const heading = () => <>
    <Badge row={props.row} numbered={props.numbered}/>
    <strong>{props.row.summary}</strong>
    <span class={css.kind}><b data-level={props.row.level}>{props.row.level === 'act' ? '要対応' : '注意'}</b>{'　'}{kinds[props.row.kind]}
      {props.row.files_pending ? '（変更ファイルは確認中）' : ''}
      {props.row.cross_space ? '　スペースをまたぐ' : props.all ? '　'+props.spaceName(spaces()[0]!) : ''}</span>
  </>;
  return <article class={css.item} data-conflict-key={props.row.key} data-on={props.selected ? 'true' : undefined}
    data-extra={props.extra ? 'true' : undefined} data-selectable={props.onSelect ? 'true' : undefined}
    onClick={event => {
      if (!props.onSelect || event.defaultPrevented || event.button !== 0 || !(event.target instanceof Element) ||
        event.target.closest('button, a, input, dialog')) return;
      props.onSelect();
    }}>
    <Show when={props.onSelect} fallback={<div class={css.body}>{heading()}</div>}>{select =>
      <button type="button" class={css.body} data-conflict-body={props.row.key} aria-pressed={props.selected ? 'true' : 'false'}
        onClick={() => select()()}>{heading()}</button>}
    </Show>
    <ul class={css.conflictMembers}><For each={props.row.members} keyed={member => member.project_id + ':' + (member.task_id ?? '') + ':' + member.title}>{member => {
      const targetProject = () => project(member().project_id);
      const canOpen = () => !!member().task_id && (!targetProject() || joined(targetProject()!));
      const blocked = () => !!member().task_id && !!targetProject() && !joined(targetProject()!);
      return <li>
        <ProjectDot project={targetProject()}/>
        <span>{targetProject()?.name}{'　'}
          <Show when={canOpen()} fallback={<span title={blocked() ? '参加していないプロジェクトのタスクは開けません' : undefined}>{member().title}</span>}>
            <button type="button" class={css.conflictTask} onClick={() => props.openTask({
              id: member().task_id!,
              projectId: member().project_id,
              preview: {
                id: member().task_id!, task_id: member().task_id!, title: member().title,
                project_id: member().project_id, project_name: targetProject()?.name ?? '', status: 'open',
                start_at: null, end_at: null, all_day: false, source_kind: 'task', is_generated: false,
              },
            })}>{member().title}</button>
          </Show>
          <Show when={member().note}><span>{'　'}{member().note}</span></Show>
        </span>
      </li>;
    }}</For></ul>
    <AppMenu wide class={css.itemMenu} title={'バッティング'+props.numbered.of(props.row)+'の操作'} items={[
      {label:'問題なしにする',disabled:!props.ctx.online,run:() => void props.dismiss([props.row],true)},
      ...(props.row.date ? [{label:'カレンダー画面で開く',run:() => props.ctx.navigate('calendar',props.row.date!,
        props.row.cross_space || spaces()[0] === 'none' ? members()[0]?.id : 'space:'+spaces()[0])}] : []),
      ...targets().map(row => ({label:row.name+' を開く',run:() => props.open(row)})),
    ]}>•••</AppMenu>
  </article>;
}

export function ConflictPanel(props:{
  ctx:Workspace; board:BoardSource; numbered:Numbered; own:readonly Conflict[]; cross:readonly Conflict[];
  selection:Selection; compared:number; open:(project:Project)=>void; openTask:(target:TaskOpen)=>void; spaceName:(id:string)=>string; all?:boolean|undefined;
  focusRequest?:Accessor<{key:string; seq:number}|undefined>|undefined;
}) {
  const [more,setMore] = createSignal(false);
  const actions = useConflictDismiss(() => props.ctx,() => props.board);
  let panelEl!:HTMLElement;
  const allItems = () => [...props.own,...props.cross];
  const acts = () => allItems().filter(row => row.level === 'act').length;
  const total = () => allItems().length;
  const expanded = () => more() || !!props.focusRequest?.();
  createEffect(() => props.focusRequest?.(), request => {
    if (!request) return;
    queueMicrotask(() => {
      const target = Array.from(panelEl?.querySelectorAll<HTMLButtonElement>('button[data-conflict-body]') ?? [])
        .find(el => el.dataset.conflictBody === request.key);
      target?.scrollIntoView?.({block:'nearest'});
      target?.focus();
    });
  });
  return <aside ref={panelEl} class={css.panel} data-open={expanded() || total() <= 3 ? 'true' : undefined} aria-label="バッティング">
    <header><h2>バッティング</h2><Show when={total()}>
      <span class={css.quiet}>要対応 {acts()}{'　'}注意 {total() - acts()}</span></Show></header>
    <Show when={actions.error()}><p role="alert" class={css.note}>{actions.error()}</p></Show>
    <Show when={props.board.data()} fallback={<p class={css.note}>{props.board.failed() ? 'バッティングを確認できていません。' : '確認中…'}</p>}>
      <Show when={props.own.length} fallback={<div class={css.clear}><strong>バッティングはありません</strong>
        <p class={css.quiet}>進行中のプロジェクト {props.compared}件</p></div>}>
        <div class={css.items}><For each={props.own} keyed={row => row.key}>{(row,index) =>
          <ConflictItem ctx={props.ctx} row={row()} numbered={props.numbered} dismiss={actions.dismiss}
            open={props.open} openTask={props.openTask} spaceName={props.spaceName} all={props.all}
            selected={props.selection.on() === row().key} onSelect={() => props.selection.pick(row().key)}
            extra={index() > 2}/>}</For></div>
      </Show>
      <Show when={props.cross.length}>
        <p class={[css.note,css.crossNote]}>ほかのスペースとのバッティング</p>
        <div class={css.items}><For each={props.cross} keyed={row => row.key}>{(row,index) =>
          <ConflictItem ctx={props.ctx} row={row()} numbered={props.numbered} dismiss={actions.dismiss}
            open={props.open} openTask={props.openTask} spaceName={props.spaceName} all={props.all}
            selected={props.selection.on() === row().key} onSelect={() => props.selection.pick(row().key)}
            extra={props.own.length + index() > 2}/>}</For></div>
      </Show>
      <Show when={!expanded() && total() > 3}>
        <button type="button" class={css.showMore} onClick={() => setMore(true)}>ほか {total() - 3}件を表示</button>
      </Show>
      <p class={[css.note,css.basis]}>{props.board.data()?.generated_at.slice(11,16)} に確認
        <Show when={actions.hidden().length}>{'　'}<button type="button" class={css.link} disabled={!props.ctx.online}
          onClick={() => void actions.dismiss(actions.hidden(),false)}>問題なしにした {actions.hidden().length}件を戻す</button></Show></p>
    </Show>
  </aside>;
}
