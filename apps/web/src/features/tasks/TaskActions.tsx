import { ComboBox } from '../../shell/ComboBox';
import { showContextMenu } from '../../shell/layers';
import { copyWithFeedback } from '../../shell/copyFeedback';
import { menuExit, reducedMotion } from '../../shell/motion';
import { Choice } from '../../Choice';
import { Icon } from '../../Icon';
import { priorityOptions, projectOptions, statusOptions } from './taskChoices';
import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';
import { activeRules, emptyRules, FilterRules, type Conditions } from './FilterRules';
import { FetchState } from './Controls';
import { useLoad, useCommand, type TaskFilter } from './data';
import { allowed, pathId, writable, type Space, type Occurrence, type Tag, type Task, type Workspace } from './model';
import { type ListActions } from './listActions';
import { createTaskCompletion } from './TaskCompletion';
import { commandChanges } from './commands';
import s from './tasks.module.css';

export const emptyFilter: TaskFilter = { showClosed: false, showFuture: false, overdue: false };
export function TaskFilters(props: {
  value: TaskFilter; apply: (value: TaskFilter, conditions: Conditions) => void; mine: boolean;
  ctx: Workspace; conditions: Conditions; spaces?: Space[] | undefined;
  setMine: (value: boolean) => void;
}) {
  const count = createMemo(() => Object.values(props.value).filter(Boolean).length + Number(props.mine) + activeRules(props.conditions).length);
  const updateFilter = (patch: Partial<TaskFilter>) => props.apply({ ...props.value, ...patch }, props.conditions);
  let menu!: HTMLDetailsElement;
  return <details data-dropdown="" class={s.filterBox} ref={menu}>
    <summary title="フィルタ"><svg aria-hidden="true" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M3 4h18v2l-7 7v7l-4-2v-5L3 6z"/></svg>絞り込み{count() ? '（' + count() + '）' : ''}</summary>
    <div class={s.filterPanel}>
      <label class={s.inline}><input type="checkbox" checked={props.value.overdue}
        onChange={e => updateFilter({ overdue: e.currentTarget.checked })}/>期限超過のみ</label>
      <label class={s.inline}><input type="checkbox" checked={props.value.showClosed}
        onChange={e => updateFilter({ showClosed: e.currentTarget.checked })}/>完了済みを表示</label>
      <label class={s.inline}><input type="checkbox" checked={props.value.showFuture}
        onChange={e => updateFilter({ showFuture: e.currentTarget.checked })}/>未来のタスクを表示</label>
      <label class={s.inline}><input type="checkbox" checked={props.mine}
        onChange={e => props.setMine(e.currentTarget.checked)}/>自分が担当のタスクのみ</label>
      <FilterRules projects={props.ctx.projects} spaces={props.spaces} value={props.conditions}
        change={conditions => props.apply(props.value, conditions)}/>
      <div class={s.row}>
        <button type="button" onClick={() => { props.setMine(false); props.apply(emptyFilter, emptyRules); }}>条件を解除</button>
      </div>
    </div>
  </details>;
}

type ActionProps = { ctx:Workspace; actions: ListActions };
export function projectDestinations(ctx:Workspace,spaces?:Space[]) {
  return projectOptions(ctx.projects.filter(p => !p.is_completed && p.is_participating !== false && allowed(p,ctx.user)),spaces);
}
export function BulkBar(props:ActionProps & {items:Task[];spaces:Space[];clear:()=>void;copyNames:()=>void}) {
  const writableSelection = createMemo(() => props.items.every(item => writable(props.ctx,item.project_id)));
  const disabled = () => !props.ctx.online || props.actions.locked();
  const targets = createMemo(() => projectDestinations(props.ctx,props.spaces));
  function apply(name:'status'|'priority'|'project_id',value:string) {
    if (!value || disabled() || !writableSelection()) return;
    if (name === 'project_id') {
      const project = targets().find(p => p.value === value);
      if (!project || !window.confirm(props.items.length + '件を「' + project.label + '」へ移動しますか？')) return;
      props.actions.insert(props.items,true,undefined,value);
    } else props.actions.update(props.items,{[name]:value});
  }
  return <div role="group" aria-label="選択中のタスクの操作" class={s.bulk}>
    <button disabled={props.actions.locked()} onClick={() => props.clear()}>{props.items.length}件の選択を解除</button>
    <button onClick={() => props.copyNames()}>タイトルをコピー</button>
    <button disabled={props.actions.locked()} onClick={() => props.actions.copy(props.items,false)}>コピー</button>
    <Show when={writableSelection()}>
      <button disabled={disabled()} onClick={() => props.actions.copy(props.items,true)}>切り取り</button>
      <Choice label="一括ステータス変更" value="" placeholder="ステータス変更" disabled={disabled()}
        options={statusOptions} onChange={value => apply('status',value)}/>
      <Choice label="一括優先度変更" value="" placeholder="優先度変更" disabled={disabled()}
        options={priorityOptions} onChange={value => apply('priority',value)}/>
      <ComboBox label="移動先のプロジェクト" value="" placeholder="プロジェクト移動" disabled={disabled()}
        options={targets()} change={value => apply('project_id',value)}/>
      <button disabled={disabled()} onClick={() => props.actions.insert(props.items,false)}>複製</button>
      <button class={s.remove} disabled={disabled()} onClick={() => props.actions.deleteItems(props.items)}>選択を削除</button>
    </Show>
  </div>;
}

export interface MenuAnchor {task:Task; x:number; y:number; initial?:'status'|'priority'}
type Sub = 'status'|'priority';
type Option = {field?:Sub; label:string; key:string; action:()=>void; danger?:boolean};
export function TaskMenu(props:ActionProps & {
  anchor:MenuAnchor;close:()=>void; timer:()=>void; slash:()=>void; open:()=>void;
}) {
  let dialog!:HTMLDialogElement;
  const task = () => props.anchor.task;
  const [sub,setSub] = createSignal<'status'|'priority'|undefined>(() => props.anchor.initial);
  function visibleButtons() {
    return Array.from(dialog.querySelectorAll<HTMLButtonElement>(sub() ? '[data-sub] button' : '[data-main] button'));
  }
  function focus(edge?:number) {
    const buttons = visibleButtons();
    const current = edge === undefined ? buttons.find(button => button.getAttribute('aria-pressed') === 'true') : undefined;
    (current ?? buttons[edge === -1 ? buttons.length - 1 : (edge ?? 0)])?.focus();
  }
  function position() {
    dialog.style.left = Math.max(8, Math.min(props.anchor.x, innerWidth - dialog.offsetWidth - 8)) + 'px';
    const top = Math.max(8, Math.min(props.anchor.y, innerHeight - dialog.offsetHeight - 8));
    dialog.style.top = top + 'px';
    dialog.style.setProperty('--menu-origin', 'left ' + (props.anchor.y - top) + 'px');
  }
  function show(child?:Sub, keyboard=true) {
    const previous = sub();
    setSub(child);
    onSettled(() => {
      position();
      const flyout = dialog.querySelector<HTMLElement>('[data-sub]');
      const trigger = dialog.querySelector<HTMLButtonElement>('[data-field="' + (child ?? previous) + '"]');
      if (flyout && trigger) {
        const rect = trigger.getBoundingClientRect();
        const x = rect.right + flyout.offsetWidth < innerWidth - 8 ? rect.right : rect.left - flyout.offsetWidth;
        flyout.style.left = Math.max(6,x) + 'px';
        flyout.style.top = Math.max(6,Math.min(rect.top,innerHeight-flyout.offsetHeight-6)) + 'px';
      }
      if (keyboard) {
        if (!child && trigger) trigger.focus();
        else focus();
      }
    });
  }
  // Release focus and outside-click handlers immediately, even during the exit animation.
  let release:()=>void;
  let leaving:Animation | undefined;
  function close() {
    if (leaving) return;
    if (!props.anchor.initial || !dialog.animate || reducedMotion()) {
      props.close();
      return;
    }
    dialog.inert = true;
    dialog.style.display = 'block';
    release();
    leaving = dialog.animate(...menuExit);
    leaving.onfinish = props.close;
  }
  function run(action:()=>void) {
    close();
    action();
  }
  const copyId = () => void copyWithFeedback(task().id,'タスクIDをコピーしました。','タスクIDをコピーできませんでした。');
  const children = createMemo(() => {
    const field = sub();
    if (!field || !writable(props.ctx,task().project_id) || !props.ctx.online) return [];
    const item = task(), actions = props.actions;
    const choices = field === 'status' ? statusOptions : priorityOptions;
    return choices.map(({value,label,color,shortcut}) => ({
      label, value, color, key:shortcut ?? '', action:()=>run(() => actions.update([item],{[field]:value})),
    }));
  });
  const options = createMemo<Option[]>(() => {
    const {actions} = props;
    const item = task();
    const edit = writable(props.ctx,item.project_id) && props.ctx.online;
    const list:Option[] = [{label:'開く',key:'O',action:()=>run(props.open)}];
    if (edit) list.push(
      {field:'status',label:'ステータス変更',key:'S',action:()=>show('status')},
      {field:'priority',label:'優先度変更',key:'P',action:()=>show('priority')},
      {label:'タスクコマンド',key:'/',action:()=>run(props.slash)},
      {label:'タイマー開始・停止',key:'T',action:()=>run(props.timer)},
      {label:'複製',key:'U',action:()=>run(() => actions.insert([item],false))},
    );
    list.push({label:'タスクIDをコピー',key:'C',action:()=>run(copyId)},
      {label:'コピー',key:'Ctrl+C',action:()=>run(() => actions.copy([item],false))});
    if (edit) {
      list.push({label:'切り取り',key:'Ctrl+X',action:()=>run(() => actions.copy([item],true))});
      if (actions.clip()) list.push({label:'直後に貼り付け',key:'Ctrl+V',action:()=>run(() => actions.paste(item))});
      list.push({label:'削除',key:'D',action:()=>run(() => actions.deleteItems([item])),danger:true});
    }
    return list;
  });
  function keys(e:KeyboardEvent) {
    if (e.isComposing || e.defaultPrevented || e.keyCode === 229 || e.altKey) return;
    if (e.key === 'Escape' || e.key === 'ArrowLeft') {
      e.preventDefault();
      if (sub() && !props.anchor.initial) show();
      else close();
      return;
    }
    const buttons = visibleButtons();
    const index = buttons.findIndex(b => b === document.activeElement);
    if (e.key === 'ArrowRight' && !sub() && ['P','S'].includes(options()[index]?.key ?? '')) {
      e.preventDefault(); buttons[index]?.click(); return;
    }
    if (['ArrowUp','ArrowDown','Home','End'].includes(e.key)) {
      e.preventDefault();
      focus(e.key === 'Home' ? 0 : e.key === 'End' ? -1 :
        (index + buttons.length + (e.key === 'ArrowUp' ? -1 : 1)) % buttons.length);
      return;
    }
    const key = (e.ctrlKey || e.metaKey ? 'Ctrl+' : '') + e.key.toUpperCase();
    const option = (sub() ? children() : options()).find(o => o.key === key);
    if (option) { e.preventDefault(); if (!e.repeat) option.action(); }
  }
  onSettled(() => {
    const before = document.activeElement;
    const dismiss = showContextMenu(dialog);
    release = () => {
      dismiss();
      if (before instanceof HTMLElement && before.isConnected) before.focus({preventScroll:true});
    };
    position();
    focus();
    window.addEventListener('resize',position);
    return () => {
      window.removeEventListener('resize',position);
      if (leaving) {
        leaving.onfinish = null;
        leaving.cancel();
      } else release();
    };
  });
  return <dialog ref={dialog} class={s.actionMenu} data-initial={props.anchor.initial} aria-label={task().title + ' の操作'}
    onKeyDown={keys} onCancel={e => { e.preventDefault(); close(); }}>
    <Show when={!props.anchor.initial}>
      <div data-main>
        <For each={options()}>{option =>
          <button class={option.danger ? s.remove : ''} aria-label={option.label} data-field={option.field}
            aria-expanded={option.field ? option.field === sub() ? 'true' : 'false' : undefined}
            onPointerEnter={event => {
              if (event.pointerType === 'mouse' && option.field !== sub()) show(option.field,false);
            }} onClick={option.action}>
            {option.label}<kbd>{option.key}{option.field ? '　›' : ''}</kbd>
          </button>}
        </For>
      </div>
    </Show>
    <Show when={sub()}>
      <div data-sub class={props.anchor.initial ? undefined : s.flyout}>
        <For each={children()}>{option =>
          <button onClick={option.action} aria-label={option.label} data-status={sub() === 'status' ? option.value : undefined}
            style={{'--choice-color':option.color}}
            aria-pressed={(sub() === 'status' ? task().effective_status ?? task().status : task().priority) === option.value ? 'true' : 'false'}>
            <span class={s.choiceLabel}>
              <Show when={sub() === 'priority'}><Icon name="flag"/></Show>
              {option.label}
            </span>
            <kbd>{option.key}</kbd>
          </button>}
        </For>
      </div>
    </Show>
  </dialog>;
}

export function TaskCommand(props:ActionProps & {task:Task;occurrence?:Occurrence|undefined;close:()=>void}) {
  const [value,setValue] = createSignal('/');
  const command = useCommand(() => props.ctx);
  const tags = useLoad<Tag[]>(() => /(?:^|\s)\/t\s/i.test(value()) ?
    '/api/projects/' + pathId(props.task.project_id) + '/tags' : '');
  let input!: HTMLInputElement;
  let composing = false;
  const completion = createTaskCompletion({
    ctx:()=>props.ctx, project:()=>props.task.project_id, selected:()=>props.task.tags?.map(t=>t.id) ?? [],
    tags:()=>tags.data() ?? [], accept:apply,
  });
  function apply(text:string) {
    if (composing || disabled()) return;
    completion.close();
    void command.createRequest(() => commandChanges(text,props.task,props.ctx,tags.data() ?? []), changes => {
      props.actions.update([props.task],changes,props.occurrence);
      props.close();
    });
  }
  const disabled = () => command.busy() || tags.busy() || !props.ctx.online || props.actions.locked() ||
    !writable(props.ctx,props.task.project_id);
  onSettled(() => {
    const origin = document.activeElement;
    input.focus();
    input.setSelectionRange(input.value.length,input.value.length);
    return () => { if (origin instanceof HTMLElement && origin.isConnected) origin.focus({preventScroll:true}); };
  });
  return <form class={s.commandLine} aria-label="タスクコマンド"
    onKeyDown={e => {
      if (e.key === 'Escape' && !e.repeat && !composing && !e.isComposing && e.keyCode !== 229 && !e.defaultPrevented) {
        e.preventDefault(); e.stopPropagation();
        if (!command.busy()) props.close();
      }
    }}
    onSubmit={e => {
      e.preventDefault();
      apply(value());
    }}>
    <label>コマンド<input disabled={command.busy()} ref={input} value={value()} autocomplete="off"
      onFocus={e => completion.input(e.currentTarget)}
      onCompositionStart={() => { composing=true; completion.close(); }}
      onCompositionEnd={e => {
        composing=false;
        setValue(e.currentTarget.value);
        if (document.activeElement === e.currentTarget) completion.input(e.currentTarget);
      }}
      onInput={e => {
        setValue(e.currentTarget.value);
        if (!composing) completion.input(e.currentTarget);
      }}
      onBlur={() => { composing=false; completion.close(); }}
      onKeyDown={event => {
        if (composing || event.isComposing || event.keyCode === 229 || event.repeat) {
          if (event.key === 'Enter' || event.repeat && event.key === 'Tab') event.preventDefault();
          return;
        }
        if (event.defaultPrevented || completion.key(event)) return;
        if (event.key === 'Enter') {
          event.preventDefault();
          event.stopPropagation();
          apply(input.value);
        }
      }}/></label>
    <button type="submit" class="primary" disabled={disabled()}>適用</button>
    <button type="button" disabled={command.busy()} onClick={() => props.close()}>取消</button>
    <Show when={command.error()}><p role="alert">{command.error()}</p></Show>
    <FetchState query={tags}/>
    {completion.menu()}
  </form>;
}
