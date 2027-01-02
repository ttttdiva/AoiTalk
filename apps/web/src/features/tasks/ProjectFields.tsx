import { createEffect, createSignal, For, onSettled, Show, untrack } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { Icon } from '../../Icon';
import { ApiError, message } from '../../platform';
import { AppMenu } from '../apps/AppMenu';
import { createAutosave } from '../settings/autosave';
import {
  boardDay, isWaiting, joined, kinds, orderConflicts, saveProject, taskWhen,
  type BoardSource, type BoardTask, type Conflict, type Numbered, type ProjectPatcher,
} from './boardData';
import { schedulePage, taskOperation, useCommand, useGuard, useLoad } from './data';
import { DescriptionEditor } from './DescriptionEditor';
import { MessageBody } from '../chat/MessageBody';
import { allowed, resourceColor, statusLabel, type Occurrence, type Project, type Task, type Workspace } from './model';
import css from './ProjectBoard.module.css';

type FieldProps = {ctx:Workspace; project:Project; board:BoardSource};
export type TaskOpen = {id:string; projectId?:string|undefined; preview?:Task|Occurrence|undefined};

export function ProjectDot(props:{project:Project|undefined}) {
  return <span class={css.dot} aria-hidden="true"
    style={{'background-color':resourceColor(props.project?.color ?? props.project?.metadata?.color)}}/>;
}
export function Badge(props:{row:Conflict; numbered:Numbered; title?:string|undefined}) {
  return <span class={css.n} data-level={props.row.level} title={props.title}>{props.numbered.of(props.row)}</span>;
}

export function BadgeList(props:{rows:readonly Conflict[]; numbered:Numbered; max?:number}) {
  const max = () => props.max ?? 2;
  const sorted = () => orderConflicts(props.rows,props.numbered);
  const shown = () => sorted().slice(0,max());
  const extra = () => Math.max(0,sorted().length - max());
  const allTitle = () => sorted().map(row => props.numbered.of(row) + ' ' + kinds[row.kind] + '：' + row.summary).join('\n');
  return <Show when={sorted().length}>
    <For each={shown()} keyed={row => row.key}>{row =>
      <Badge row={row()} numbered={props.numbered} title={extra() ? allTitle() : kinds[row().kind] + '：' + row().summary}/>}
    </For>
    <Show when={extra()}><span class={css.nMore} title={allTitle()}>+{extra()}</span></Show>
  </Show>;
}

export const manages = (ctx:Workspace, project:Project) => allowed(project,ctx.user,'manage_settings');

/** One text edited where it is shown. Refreshed data never replaces what is being typed. */
function useField(options:{
  ctx:()=>Workspace; target:()=>string; value:()=>string; clean:(text:string)=>string;
  send:(text:string,original:boolean,targetId:string)=>Promise<void>; begin?:()=>void; whole?:boolean;
}) {
  const [draft,setDraft] = createSignal<string>();
  // 送る先と内容は部品を作った時／入力開始時に固定し、破棄時の flush でも別プロジェクトへ送らない。
  let targetId = untrack(options.target);
  let typed:string|undefined, base = '', sent:string|undefined = '', isFocused = false, isComposing = false;
  function type(text?:string) { typed = text; setDraft(text); }
  function begin() {
    if (typed !== undefined) return;
    base = sent = untrack(options.value);
    targetId = untrack(options.target);
    options.begin?.();
  }
  const save = createAutosave(async () => {
    const snapshot = typed;
    const text = options.clean(snapshot ?? base);
    const id = targetId;
    if (text === sent) {
      if (!isFocused && typed === snapshot) type();
      return;
    }
    try {
      await options.send(text,text === base,id);
    } catch (reason) {
      // 同じ内容を送り直しても結果は変わらないので、接続が戻ればそのまま再試行できる。
      if (!(reason instanceof ApiError) || !reason.status) sent = undefined;
      else if ([403,409].includes(reason.status)) throw reason;
      throw new ApiError(400,message(reason));
    }
    sent = text;
    if (!isFocused && typed === snapshot) type();
  });
  function edit(text:string) {
    begin();
    type(text);
    if (!options.whole) save.change();
  }
  function commit() {
    if (options.whole && typed !== undefined && (options.clean(typed) !== sent || save.pending())) save.change(true);
    else void save.flush();
  }
  useGuard(options.ctx,() => {
    if (save.error()) return window.confirm('保存できていない入力があります。破棄して移動しますか？');
    commit();
    return !save.error() || window.confirm('保存できていない入力があります。破棄して移動しますか？');
  },() => save.pending() || !!save.error() || (!!options.whole && typed !== undefined && options.clean(typed) !== sent));
  onSettled(() => () => {
    // whole 欄（名前など）は入力中に自動保存しないため、route 切替等で直接破棄される時だけ元の id へ送る。
    if (!options.whole || isComposing || save.pending() || save.error() || typed === undefined) return;
    const text = options.clean(typed);
    if (text === sent) return;
    sent = text;
    void options.send(text,text === base,targetId).catch(() => {});
  });
  return {
    text:() => draft() ?? options.value(), save, edit,
    focus() {
      begin();
      isFocused = true;
    },
    blur() {
      isFocused = false;
      commit();
      if (!save.pending() && !save.error()) type();
    },
    composing() {
      isComposing = true;
      save.onCompositionStart();
    },
    composed(text:string) {
      isComposing = false;
      begin();
      type(text);
      save.onCompositionEnd();
    },
    key(event:KeyboardEvent & {currentTarget:HTMLElement}) {
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Enter') { event.preventDefault(); event.currentTarget.blur(); }
      if (event.key === 'Escape' && typed !== undefined && (typed !== base || save.pending())) {
        event.preventDefault();
        event.stopPropagation();
        type(base);
        save.reset();
        if (save.pending() || sent !== base) save.change(true);
      }
    },
  };
}
type Field = ReturnType<typeof useField>;

function SaveStatus(props:{field:Field}) {
  const state = () => props.field.save.state();
  const status = () => state() === '✓' ? '保存済み' : state();
  return <Show when={!props.field.save.error() && status()}>
    <span class={css.headStatus} role="status">{status()}</span>
  </Show>;
}

function SaveError(props:{field:Field}) {
  return <Show when={props.field.save.error()}>{text =>
    <span class={css.from}>
      <span role="alert">{text()} <Show when={!props.field.save.blocked()}>
        <button type="button" class={css.link} onClick={() => props.field.save.retry()}>再試行</button></Show></span>
    </span>}
  </Show>;
}

function SaveNote(props:{field:Field; floating?:boolean}) {
  const state = () => props.field.save.state();
  const status = () => state() === '✓' ? '保存済み' : state();
  const error = () => props.field.save.error();
  const visible = () => !!(error() || status());
  return <Show when={visible()}>
    <span class={css.from} data-floating={props.floating && !error() ? 'true' : undefined}>
      <Show when={error()} fallback={<span role="status">{status()}</span>}>{text =>
        <span role="alert">{text()} <Show when={!props.field.save.blocked()}>
          <button type="button" class={css.link} onClick={() => props.field.save.retry()}>再試行</button></Show></span>}
      </Show>
    </span>
  </Show>;
}

export function PurposeField(props:FieldProps & {compact?:boolean; heading?:JSX.Element}) {
  const projectId = untrack(() => props.project.id);
  const purpose = () => {
    const known = props.board.project(projectId)?.purpose;
    if (known) return known;
    const text = props.project.metadata?.purpose;
    return text ? {text,source:'manual' as const} : undefined;
  };
  const editable = () => manages(props.ctx,props.project);
  const missing = () => purpose() ? 'プロジェクトの目的' : props.board.failed() ? '目的を確認できませんでした' : '読み込み中…';
  let manual = false;
  const field = useField({
    ctx:() => props.ctx, target:() => projectId, value:() => purpose()?.text ?? '',
    clean:text => text.replace(/\s*\n\s*/g,' ').trim(),
    begin() { manual = purpose()?.source === 'manual'; },
    async send(text,original,id) {
      const value = !text || (original && !manual) ? null : text;
      await saveProject(id,{project_metadata:{purpose:value}});
      props.board.patch(id,row => ({...row,purpose:{text,source:value ? 'manual' : text ? 'description' : 'none'}}));
      if (props.board.data()) props.board.reload();
      else props.ctx.refreshProjects();
    },
  });
  const kind = () => {
    const source = purpose()?.source;
    if (field.text() !== (purpose()?.text ?? '')) return field.text() ? 'manual' : 'none';
    return source ?? 'loading';
  };
  return <div class={css.goal} data-kind={kind()} data-compact={props.compact ? 'true' : undefined}>
    <Show when={props.heading}>
      <div class={css.fieldHead}>
        <h3>{props.heading}</h3>
        <SaveStatus field={field}/>
      </div>
    </Show>
    <Show when={editable()} fallback={<p class={css.goalText}>
      {purpose()?.text || (purpose() ? '目的は未記入です' : props.board.failed() ? missing() : '…')}</p>}>
      <textarea rows={1} maxlength={120} aria-label={props.project.name+'の目的'} readonly={!props.ctx.online || !purpose()}
        placeholder={missing()}
        value={field.text()} onFocus={field.focus} onBlur={field.blur} onKeyDown={field.key}
        onInput={event => field.edit(event.currentTarget.value)}
        onCompositionStart={field.composing} onCompositionEnd={event => field.composed(event.currentTarget.value)}/>
    </Show>
    <Show when={props.heading} fallback={<SaveNote field={field} floating={!!props.compact}/>}>
      <SaveError field={field}/>
    </Show>
  </div>;
}

export function NameField(props:FieldProps & {onPatched?:ProjectPatcher|undefined}) {
  const projectId = untrack(() => props.project.id);
  const field = useField({
    ctx:() => props.ctx, target:() => projectId, value:() => props.project.name, clean:text => text.trim(), whole:true,
    async send(name,_original,id) {
      if (!name) throw new ApiError(400,'プロジェクト名を入力してください。');
      const saved = await saveProject(id,{name});
      props.onPatched?.(id,'name',typeof saved.name === 'string' ? saved.name : name,saved.updated_at);
      props.ctx.refreshProjects();
      props.ctx.refreshScopes?.();
    },
  });
  return <div class={css.nameField}>
    <h2>
      <input aria-label="プロジェクト名" maxlength={255} value={field.text()} title={props.project.name}
        readonly={!props.ctx.online} onFocus={field.focus} onBlur={field.blur} onKeyDown={field.key}
        onInput={event => field.edit(event.currentTarget.value)}
        onCompositionStart={field.composing} onCompositionEnd={event => field.composed(event.currentTarget.value)}/>
      <span class={css.editHint} aria-hidden="true"><Icon name="edit"/></span>
    </h2>
    <SaveNote field={field} floating/>
  </div>;
}

export function DescriptionField(props:FieldProps & {heading?:JSX.Element; onPatched?:ProjectPatcher|undefined}) {
  const projectId = untrack(() => props.project.id);
  const field = useField({
    ctx:() => props.ctx, target:() => projectId, value:() => props.project.description ?? '', clean:text => text.trimEnd(),
    async send(description,_original,id) {
      const saved = await saveProject(id,{description});
      const next = 'description' in saved ? (saved.description ?? '') : description;
      props.onPatched?.(id,'description',next,saved.updated_at);
      props.ctx.refreshProjects();
      props.board.reload();
    },
  });
  return <>
    <Show when={props.heading}>
      <div class={css.fieldHead}>
        <h3>{props.heading}</h3>
        <SaveStatus field={field}/>
      </div>
    </Show>
    <Show when={manages(props.ctx,props.project)} fallback={
      <Show when={props.project.description} fallback={<p class="muted">説明はありません。</p>}>{text => <MessageBody text={text()}/>}</Show>}>
      <DescriptionEditor label="プロジェクトの説明" value={field.text()} locked={!props.ctx.online} focus={field.focus}
        change={field.edit} compose={field.composing} composed={field.composed} blur={field.blur}
        key={() => {}} images={() => {}}/>
      <Show when={props.heading} fallback={<SaveNote field={field}/>}>
        <SaveError field={field}/>
      </Show>
    </Show>
  </>;
}

function TaskLine(props:{ctx:Workspace; project:Project; board:BoardSource; task:BoardTask; numbered:Numbered; first?:boolean; openTask?:(target:TaskOpen)=>void}) {
  const mark = () => props.task.card ? {tone:'run',sign:'▶',label:props.task.card === 'running' ? 'チャットで作業中' : '統合待ち'} :
    isWaiting(props.task) ? {tone:'wait',sign:'❚❚',label:statusLabel(props.task.status)} :
    ['in_progress','review'].includes(props.task.status) ? {tone:'run',sign:'●',label:statusLabel(props.task.status)} :
    {tone:'todo',sign:'○',label:statusLabel(props.task.status)};
  const when = () => taskWhen(props.task,boardDay(props.board.data()),props.board.data()?.generated_at.slice(0,19) ?? '');
  function open() {
    if (props.openTask) {
      props.openTask({
        id: props.task.task_id,
        projectId: props.project.id,
        preview: {
          id: props.task.task_id, task_id: props.task.task_id, title: props.task.title,
          project_id: props.project.id, project_name: props.project.name, status: props.task.status,
          start_at: props.task.start_at ?? null, end_at: props.task.end_at ?? null,
          all_day: props.task.all_day ?? false, source_kind: 'task', is_generated: false,
        },
      });
    } else {
      props.ctx.navigate('tasks',props.task.task_id,props.project.id);
    }
  }
  const disabled = () => !joined(props.project);
  const lateDate = () => when().late && when().text.startsWith('期限切れ ') ? when().text.slice(5) : undefined;
  return <button type="button" class={css.task} data-first={props.first ? 'true' : undefined} disabled={disabled()}
    title={disabled() ? '参加していないプロジェクトのタスクは開けません' : mark().label+'：'+props.task.title} onClick={open}>
    <span class={css.state} data-tone={mark().tone} role="img" aria-label={mark().label}>{mark().sign}</span>
    <span class={css.taskTitle}>
      <BadgeList rows={props.numbered.task(props.task.task_id)} numbered={props.numbered}/>
      {props.task.title}
    </span>
    <span class={css.when} data-late={when().late ? 'true' : undefined}>
      <Show when={lateDate()} fallback={when().text}>{date =>
        <><span class={css.whenLate}>期限切れ</span>{' '}<span class={css.whenDate}>{date()}</span></>
      }</Show>
    </span>
  </button>;
}

export function NextWork(props:FieldProps & {numbered:Numbered; openTask?:(target:TaskOpen)=>void}) {
  const projectId = untrack(() => props.project.id);
  const row = () => props.board.project(projectId);
  const command = useCommand(() => props.ctx);
  const [opened,setOpened] = createSignal(false);
  const [title,setTitle] = createSignal('');
  const candidates = useLoad(() => opened() ? '/api/tasks?'+new URLSearchParams({
    project_id:projectId,projection:'compact',unfinished:'true'}) : '',schedulePage);
  const create = taskOperation();
  let area!:HTMLDivElement;
  let follow = false;
  // 追加で入力欄が作業の行に置き換わったら、フォーカスもその行へ移す。
  createEffect(() => row()?.next[0]?.task_id,id => {
    if (!id || !follow) return;
    follow = false;
    if (document.activeElement === document.body) area.querySelector('button')?.focus({preventScroll:true});
  });
  const chosen = () => row()?.focus_source === 'manual' ? row()?.next[0]?.task_id : undefined;
  function focus(id:string|null) {
    void command.createRequest(() => saveProject(projectId,{project_metadata:{focus_task_id:id}}),() => props.board.reload());
  }
  function add() {
    const name = title().trim();
    if (!name) return;
    void command.createRequest(() => create({action:'create',payload:{project_id:projectId,title:name,status:'open'}}),() => {
      setTitle('');
      follow = area.contains(document.activeElement);
      props.board.reload();
      if (props.project.space_id) return;
      // 未所属のプロジェクトは、最初のタスクを作るとサーバーがスペースを割り当てる。行き先の画面へ移る。
      props.ctx.refreshProjects();
      props.ctx.refreshScopes?.();
      props.ctx.navigate('projects',projectId);
    });
  }
  const menu = () => [
    {head:candidates.busy() ? '直近として見せるタスク（読み込み中…）' : candidates.error() || '直近として見せるタスク'},
    {label:'自動で選ぶ',group:true,checked:!chosen(),disabled:command.busy(),run:() => focus(null)},
    ...(candidates.data()?.tasks ?? row()?.next.map(task => ({id:task.task_id,title:task.title})) ?? [])
      .map(task => ({label:task.title,group:true,checked:task.id === chosen(),disabled:command.busy(),run:() => focus(task.id)})),
  ];
  return <div class={css.now} ref={area}>
    <Show when={!props.project.is_completed} fallback={<p class={css.quiet}>完了済み</p>}>
      <Show when={row()} fallback={<p class={css.quiet}>…</p>}>{view =>
        <Show when={view().next[0]} fallback={<>
          <p class={css.undecided}>次にやることが決まっていません</p>
          <Show when={joined(props.project) && allowed(props.project,props.ctx.user)}>
            <input class={css.addTask} aria-label={props.project.name+'の次にやること'} placeholder="次のタスク名"
              maxlength={500} value={title()} readonly={command.busy()} disabled={!props.ctx.online}
              onInput={event => setTitle(event.currentTarget.value)} onKeyDown={event => {
                if (event.key !== 'Enter' || event.repeat || event.isComposing || event.keyCode === 229) return;
                event.preventDefault();
                add();
              }}/>
          </Show>
        </>}>{first => <>
          <div class={css.lead}>
            <TaskLine {...props} task={first()} first/>
            <Show when={manages(props.ctx,props.project)}>
              <AppMenu wide class={css.pick} title={props.project.name+'の直近を選び直す'} items={menu()}
                disabled={!props.ctx.online} opened={() => { if (opened()) candidates.reload(); setOpened(true); }}>▾</AppMenu>
            </Show>
          </div>
          <For each={view().next.slice(1)} keyed={task => task.task_id}>{task => <TaskLine {...props} task={task()}/>}</For>
        </>}</Show>}
      </Show>
      <Show when={command.error()}><p role="alert">{command.error()}</p></Show>
    </Show>
  </div>;
}
