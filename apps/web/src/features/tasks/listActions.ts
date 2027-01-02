import { createSignal, onSettled } from 'solid-js';
import { api, ApiError, json, message } from '../../platform';
import { showFeedback } from '../../shell/copyFeedback';
import { taskOperation, useGuard, type Anchor, type TaskOperation } from './data';
import { pathId, writable, type Occurrence, type Task, type TaskDetail, type Workspace } from './model';

type Change = Record<string, unknown>;
export interface TaskClip { items: Task[]; cut: boolean }
type Received = Awaited<ReturnType<ReturnType<typeof taskOperation>>>;
type RowStep = { task: Task; write: () => Promise<Received>; inverse?: (result: Received) => RowStep | undefined };

const stale = () => new ApiError(409, '対象が更新されました。一覧を更新してやり直してください。','task_cas_stale');
const active = (task:Task) => task.recurrence?.current_occurrence_start_at || task.recurrence?.next_occurrence_at;
function checkWritable(ctx:Workspace, project:string) {
  if (!writable(ctx,project)) throw new ApiError(403,'変更する権限がありません。');
}
function after(task:Task):Anchor {
  if (!task.updated_at) throw stale();
  return {task_id:task.id,expected_updated_at:task.updated_at};
}

// The compact list deliberately truncates descriptions and tags. Always use
// the full, authorized version for copies and tag edits, never the excerpt.
export async function taskSnapshot(task:Task) {
  const value = await api<TaskDetail>('/api/tasks/' + pathId(task.id), {cache:'no-store'});
  if (value.id !== task.id || value.project_id !== task.project_id ||
      !value.updated_at || value.updated_at !== task.updated_at) throw stale();
  return value;
}

function operation(task:Task, prepare:()=>Promise<TaskOperation>|TaskOperation, inverse?:RowStep['inverse']):RowStep {
  const save = taskOperation();
  let request:TaskOperation | undefined;
  return {task, ...(inverse && {inverse}), write:async () => {
    request ??= await prepare();
    return save(request);
  }};
}

function remove(task:Task):RowStep {
  return operation(task, () => ({action:'delete',...after(task)}), result => {
    const batch = result.deletion_batch_id;
    if (!batch) return;
    return operation(task, () => ({action:'restore',task_id:task.id,deletion_batch_id:batch}));
  });
}

// The selected calendar row may not be the current occurrence of the series.
export function occurrenceStatusWriter(task:Task, changes:Change, selected?:Occurrence) {
  const start = selected ? selected.start_at : active(task);
  let attempted:string | undefined;
  let version:string | undefined;
  return async () => {
    if (Object.keys(changes).length!==1 || typeof changes.status!=='string')
      throw new ApiError(400,'繰り返し予定の状態は単独で変更してください。');
    if (!start || !task.updated_at || (selected && (!selected.id || !selected.updated_at ||
        selected.task_id!==task.id || selected.project_id!==task.project_id ||
        (selected.task_updated_at && selected.task_updated_at!==task.updated_at)))) throw stale();
    const snapshot = await api<TaskDetail>('/api/tasks/' + pathId(task.id), {cache:'no-store'});
    if (snapshot.id !== task.id || snapshot.project_id !== task.project_id || !Array.isArray(snapshot.occurrences)) throw stale();
    const id = attempted ?? selected?.id;
    const candidates = snapshot.occurrences.filter(item => id ? item.id === id :
      item.task_id===task.id && item.source_kind!=='recurrence_skip' && item.start_at===start);
    const row = candidates[0];
    if (candidates.length !== 1 || !row?.id || row.task_id!==task.id || row.start_at!==start ||
        row.source_kind==='recurrence_skip' || row.source_kind==='task' ||
        (row.project_id && row.project_id!==task.project_id)) throw stale();
    // Only a retry of this exact PATCH can reconcile a lost response.
    if (attempted && row.status === changes.status) return {id:task.id};
    if (snapshot.updated_at!==task.updated_at || (selected && selected.updated_at!==row.updated_at) ||
        (attempted && version!==row.updated_at)) throw stale();
    attempted = row.id;
    version = row.updated_at;
    await api('/api/task-occurrences/' + pathId(row.id), json('PATCH',{status:changes.status}));
    return {id:task.id};
  };
}

function change(task:Task, changes:Change, selected?:Occurrence):RowStep {
  if ('status' in changes && (selected || task.recurrence || ('recurrence_rule' in task && task.recurrence_rule))) {
    return {task,write:occurrenceStatusWriter(task,changes,selected)};
  }
  return operation(task, () => ({action:'update',...after(task),changes}), result => {
    if (!result.updated_at || Object.keys(changes).some(key => !['priority','status','start_at','end_at','all_day'].includes(key))) return;
    const previous = Object.fromEntries(Object.keys(changes).map(key => [key,task[key as keyof Task]]));
    return operation(task, () => ({action:'update',task_id:task.id,expected_updated_at:result.updated_at!,changes:previous}));
  });
}

const short = (title:string) => '「' + (title.length > 30 ? title.slice(0,29) + '…' : title) + '」';

// Keep one operation id and frozen payload per row. Progress is advanced only
// on a confirmed response. After a partial failure the retry starts there.
// What happened is told by the app's one floating notice.
export function useListActions(ctx:()=>Workspace, refresh:()=>void, showSchedule?:(id:string)=>void) {
  const [clip,setClip] = createSignal<TaskClip>();
  // The status just chosen, shown until the list brings a newer version of the row.
  // Once saved it also knows that version, so the next change need not wait for the list.
  const [sent,setSent] = createSignal<ReadonlyMap<string,{version?:string|undefined;status:string;saved?:string|undefined}>>(new Map());
  const [busy,setBusy] = createSignal(false);
  const [retry,setRetry] = createSignal(false);
  const [undoCount,setUndoCount] = createSignal(0);
  let pending:RowStep[] = [];
  let inverse:RowStep[] = [];
  let done = 0;
  let uncertain = false;
  let running = false;
  let disposed = false;
  let doing = '';
  let did = '';
  let subject = '';
  let shown:ReturnType<typeof showFeedback> | undefined;
  let consumeCut = false;
  let owner:string | undefined;
  // A notice whose buttons act on this screen leaves with it.
  onSettled(() => () => {disposed = true;if (pending.length || undoCount()) shown?.dismiss();});
  useGuard(ctx, () => !running && !uncertain, () => running || uncertain);
  const locked = () => busy() || retry();
  function tell(...args:Parameters<typeof showFeedback>) { shown?.dismiss();shown = showFeedback(...args); }
  const changeOf = (task:Task) => {
    const row = sent().get(task.id);
    return row?.version === task.updated_at ? row : undefined;
  };
  const statusOf = (task:Task) => changeOf(task)?.status;
  const latest = (task:Task):Task => {
    const row = changeOf(task);
    return row?.saved ? {...task,status:row.status,effective_status:row.status,updated_at:row.saved} : task;
  };

  function copy(items: Task[], cut:boolean) {
    if (!items.length || locked()) return;
    if (cut && items.some(task => !writable(ctx(),task.project_id))) return;
    setClip({items:[...items],cut});
    tell(items.length + (cut ? '件を切り取りました。' : '件をコピーしました。') + '貼り付け先で Ctrl＋V',
      {actions:[{label:'やめる',run:clearClip}]});
    // The rows stay pasteable inside the app even when the device clipboard refuses the titles.
    void navigator.clipboard?.writeText(items.map(item => item.title).join('\n')).catch(() => {});
  }
  function clearClip() { if (!locked()) setClip(undefined); }
  function finish() {
    pending = [];
    setRetry(false);
    if (consumeCut) setClip(undefined);
    setUndoCount(inverse.length);
    if (done) tell((done === 1 && subject ? short(subject) : done + '件') + 'を' + did + '。',
      inverse.length ? {actions:[{label:'元に戻す（Ctrl＋Z）',run:undo}]} : {});
    else shown?.dismiss();
    refresh();
  }
  async function resume() {
    if (running || !pending.length || disposed) return;
    running = true;
    setBusy(true);
    setRetry(false);
    // Most changes are over before anyone could read about their progress.
    let progress:ReturnType<typeof showFeedback> | undefined;
    const slow = window.setTimeout(() => {
      progress = showFeedback(doing + '中…',{persist:true,busy:true});
      if (total() > 1) progress.update(counting());
    },400);
    const total = () => done + pending.length;
    const counting = () => doing + '中… ' + done + ' / ' + total() + '件';
    try {
      while (pending.length && !disposed) {
        const step = pending[0]!;
        if (!ctx().online || ctx().user?.id !== owner) throw new ApiError(409,'本人確認と接続状態を確認してください。');
        if (total() > 1) progress?.update(counting());
        const result = await step.write();
        if (disposed) return;
        uncertain = false;
        pending.shift();
        done++;
        const row = sent().get(step.task.id);
        if (row) setSent(new Map(sent()).set(step.task.id,{...row,saved:result.updated_at}));
        const back = step.inverse?.(result);
        if (back) inverse.unshift(back);
      }
      if (!disposed) finish();
    } catch (reason) {
      if (disposed) return;
      const code = reason instanceof ApiError ? reason.code : '';
      const failed = pending[0]!.task.title;
      setSent(new Map());
      if (code === 'committed_redacted' || code === 'missing_anchor') {
        done++;
        pending.shift();
        finish();
        tell(message(reason),{alert:true});
        return;
      }
      uncertain = code === 'unconfirmed';
      setRetry(true);
      // The rows stay locked until this is settled, so the notice waits too.
      const stale = code === 'task_cas_stale';
      tell(short(failed) + (stale ? 'は別の画面で更新されています。' : '　' + message(reason)) +
        (done ? '（反映済み ' + done + '件、残り ' + pending.length + '件）' : ''),{alert:true,persist:true,actions:[
        ...(stale ? [] : [{label:uncertain ? '結果を確認して続行' : '再試行',run:() => void resume()}]),
        ...(uncertain ? [] : [{label:stale ? '一覧を更新' : done ? '残りを中止' : '中止',run:abandon}]),
      ]});
    } finally {
      clearTimeout(slow);
      progress?.dismiss();
      running = false;
      if (!disposed) setBusy(false);
    }
  }
  function run(action:readonly [doing:string,did:string], items:RowStep[], cut=false) {
    if (locked() || running || !items.length) return;
    [doing,did] = action;
    subject = items.length === 1 ? items[0]!.task.title : '';
    shown?.dismiss();
    setSent(new Map());
    owner = ctx().user?.id;
    pending = items;
    done = 0;
    consumeCut = cut;
    inverse = [];
    setUndoCount(0);
    void resume();
  }
  function abandon() {
    if (uncertain || running) return;
    finish();
  }
  function undo() {
    if (!locked() && inverse.length) run(['取り消し','元に戻しました'],inverse);
  }
  function update(items:Task[], changes:Change, selected?:Occurrence) {
    if (locked() || running || !items.length || !Object.keys(changes).length || items.some(t => !writable(ctx(),t.project_id))) return;
    const listed = new Map(items.map(task => [task.id,task.updated_at]));
    const targets = items.map(latest).filter(item => Object.entries(changes).some(([key,value]) =>
      (key === 'status' && selected ? selected.status : key === 'status' && active(item) ? item.effective_status : item[key as keyof Task]) !== value));
    if (!targets.length) return;
    const {status} = changes;
    run(status === 'closed' ? ['変更','完了にしました'] : ['変更','変更しました'],targets.map(task => change(task,changes,selected)));
    // A repeating task moves on to its next date instead, which only the list can tell.
    if (typeof status === 'string' && !selected) setSent(new Map(targets.filter(task => !task.recurrence)
      .map(task => [task.id,{version:listed.get(task.id),status}])));
  }
  function deleteItems(items:Task[]) {
    if (!items.length || items.some(t => !writable(ctx(),t.project_id))) return;
    if (items.some(task => task.recurrence)) {
      if (items.length === 1 && showSchedule) { showSchedule(items[0]!.id); return; }
      tell('繰り返し予定はタスク詳細の「予定」で削除する範囲を選んでください。',{alert:true});
      return;
    }
    const ids = new Set(items.map(t => t.id));
    const roots = items.map(latest).filter(t => !t.parent_task_id || !ids.has(t.parent_task_id));
    if (!roots.length) return;
    run(['削除','削除しました'],roots.map(remove));
  }
  function insert(items: Task[], cut:boolean, target?:Task, project?:string, before=false, consumeClipboard=false) {
    if (!items.length || locked()) return;
    if (cut && items.some(item => item.id === target?.id || !writable(ctx(),item.project_id))) {
      tell('切り取り元とは別の行を選んでください。',{alert:true});
      return;
    }
    let anchor = target ? after(target) : undefined;
    const duplicate = !target && !project;
    const steps = items.map((task,index) => {
      const dest = target?.project_id ?? project ?? task.project_id;
      const parent = target ? target.parent_task_id ?? null : duplicate ? task.parent_task_id ?? null : null;
      const step = operation(task, async () => {
        checkWritable(ctx(),dest);
        const location = {project_id:dest, parent_task_id:parent};
        const position = anchor ? (before && !index ? {insert_before:anchor} : {insert_after:anchor}) : {};
        if (cut) {
          checkWritable(ctx(),task.project_id);
          const changes:Change = {};
          if (task.project_id !== dest) changes.project_id = dest;
          if ((task.parent_task_id ?? null) !== parent) changes.parent_task_id = parent;
          return {action:'update',...after(task),changes,...position};
        }
        const source = await taskSnapshot(task);
        const payload = {
          ...location,title:(duplicate ? 'コピー: ' : '') + source.title,description:source.description ?? '',
          status:source.status,priority:source.priority,start_at:source.start_at,end_at:source.end_at,
          all_day:source.all_day,auto_close_on_due:source.auto_close_on_due,
          notifications_enabled:source.notifications_enabled,reminder_offsets:source.reminder_offsets,
          estimated_hours:source.estimated_hours,
          ...(source.project_id === dest && {tag_ids:source.tags?.map(tag => tag.id) ?? []}),
        };
        return {action:'create',payload,...position};
      });
      return {task, write:async () => {
        const result = await step.write();
        if (target && index < items.length-1) {
          if (!result.updated_at) throw new ApiError(409,'挿入先の版が取得できません。一覧を更新し残りを確認してください。','missing_anchor');
          anchor = {task_id:result.id,expected_updated_at:result.updated_at};
        }
        return result;
      }};
    });
    run(cut ? ['移動','移動しました'] : ['複製','複製しました'],steps,cut && consumeClipboard);
  }
  function paste(target:Task) {
    const stored = clip();
    if (stored && writable(ctx(),target.project_id)) insert(stored.items,stored.cut,target,undefined,false,true);
  }
  return {
    clip,clearClip,copy,paste,insert,update,deleteItems,busy,locked,retry,statusOf,undoCount,undo,
  };
}
export type ListActions = ReturnType<typeof useListActions>;
