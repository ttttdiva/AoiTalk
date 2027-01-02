import { createMemo, createSignal, onSettled, Show } from 'solid-js';
import { api, ApiError, json } from '../../platform';
import { showFeedback, useFeedback } from '../../shell/copyFeedback';
import { TaskCommand, TaskMenu } from './TaskActions';
import { useCommand, useLoad } from './data';
import { useListActions, type ListActions } from './listActions';
import { pathId, writable, type Occurrence, type Task, type TaskDetail, type TimeEntry, type Workspace } from './model';
import s from './tasks.module.css';

type Target = {row:Occurrence; x:number; y:number};
type Command = {row:Occurrence; task:Task};

export function useCalendarActions(ctx:()=>Workspace, scope:()=>string, blocked:()=>boolean,
                                    open:(row:Occurrence)=>void, reload:()=>void) {
  const [menu,setMenu]=createSignal<Target|undefined>(()=>{scope(); return undefined;});
  const [slash,setSlash]=createSignal<Command|undefined>(()=>{scope(); return undefined;});
  const [failure,setFailure]=createSignal('');
  const operation = useCommand(ctx);
  useFeedback(() => {
    const text = operation.error() || failure();
    return text && {text,alert:true};
  });
  let selected:Occurrence | undefined;
  const actions = useListActions(ctx,reload,id=>{
    if (selected?.task_id===id) open(selected);
  });
  const locked = () => actions.locked() || operation.busy();
  const details = useLoad<TaskDetail>(() => {
    const target = menu();
    return target ? '/api/tasks/'+pathId(target.row.task_id)+'?projection=panel' : '';
  });
  const active = createMemo(() => {
    const target=menu(), task=details.data();
    if (!target || !task || target.row.task_id!==task.id || target.row.project_id!==task.project_id ||
        !task.updated_at || target.row.task_updated_at && target.row.task_updated_at!==task.updated_at) return;
    const row=target.row;
    const subject:Task = row.source_kind==='task' ? task :
      {...task,status:row.status,effective_status:row.status,recurrence:{current_occurrence_start_at:row.start_at}};
    return {task:subject,x:target.x,y:target.y};
  });
  const write = (row:Occurrence) => !blocked() && !locked() && !row.docsNodeId && ctx().online && writable(ctx(),row.project_id);
  function show(row:Occurrence,element:HTMLElement,x?:number,y?:number) {
    if (!write(row) || slash()) return;
    const rect=element.getBoundingClientRect();
    element.focus({preventScroll:true});
    selected=row;
    setFailure('');
    setMenu({row,x:x ?? rect.left,y:y ?? rect.bottom});
  }
  function timer(row:Occurrence) {
    if (!write(row)) return;
    void operation.createRequest(async () => {
      const current=await api<TimeEntry|null>('/api/time-entries/active',{cache:'no-store'});
      if (current && (current.user_id!==ctx().user?.id || current.ended_at)) throw new ApiError(409,'計測状態を再確認してください。');
      if (current?.task_id===row.task_id) {
        await api('/api/time-entries/stop',json('POST',{time_entry_id:current.id}));
        return '計測を停止しました。';
      }
      if (current && !window.confirm('「'+current.task_title+'」の計測を停止して切り替えますか？')) return '';
      await api('/api/time-entries/start',json('POST',{task_id:row.task_id}));
      return '計測を開始しました。';
    },text=>{
      if (!text) return;
      showFeedback(text);
      window.dispatchEvent(new Event('aoitalk-timer-updated'));
    });
  }

  // The list's "current occurrence" can be a different day. Apply status to
  // the exact clicked row, leaving the template and other occurrences alone.
  function forRow(row:Occurrence): ListActions {
    if (row.source_kind==='task') return actions;
    return {...actions,update(items,changes) {
      if (!changes.status) { actions.update(items,changes); return; }
      if (!write(row) || items.length!==1 || items[0]?.id!==row.task_id) return;
      if (Object.keys(changes).length!==1 || !row.id) {
        setFailure('繰り返し予定の状態は単独で変更してください。');
        return;
      }
      if (changes.status===row.status) return;
      void operation.createRequest(()=>api('/api/task-occurrences/'+pathId(row.id),json('PATCH',{status:changes.status})),reload);
    }};
  }
  onSettled(()=>{
    const controller=new AbortController();
    const {signal}=controller;
    window.addEventListener('keydown',e=>{
      if (e.isComposing || e.keyCode===229 || e.defaultPrevented) return;
      if (menu() && !active() && e.key==='Escape') {e.preventDefault();setMenu();return;}
      if (menu() || slash() || blocked() || locked() || document.querySelector('dialog[open]') ||
          e.target instanceof Element && e.target.closest('input,textarea,select,[contenteditable]')) return;
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase()==='z' && actions.undoCount()) {
        e.preventDefault();
        if (!e.repeat) actions.undo();
      }
    },{signal});
    window.addEventListener('pointerdown',()=>{if (menu() && details.busy()) setMenu();},{signal,capture:true});
    return () => controller.abort();
  });
  function Controls() {
    return <>
      <Show when={menu()} keyed>{target =>
        <Show when={active()} fallback={
          <Show when={!details.busy()}>
            <div class={s.notice} role="alert">{details.error() || '予定が変更されています。もう一度読み込んでください。'}
              <button onClick={()=>{setMenu();reload();}}>再取得</button><button onClick={()=>setMenu()}>閉じる</button>
            </div>
          </Show>}>
          {anchor => <TaskMenu ctx={ctx()} anchor={anchor()} actions={forRow(target.row)}
            timer={()=>timer(target.row)} open={()=>open(target.row)}
            slash={()=>setSlash({row:target.row,task:anchor().task})} close={()=>setMenu()}/>}
        </Show>}
      </Show>
      <Show when={slash()} keyed>{command =>
        <TaskCommand ctx={ctx()} task={command.task} actions={forRow(command.row)} close={()=>setSlash()}/>}
      </Show>
    </>;
  }
  return {show,locked,Controls,open:()=>!!menu() || !!slash()};
}
