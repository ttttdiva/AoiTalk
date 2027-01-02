import { createMemo, createSignal, For, Show } from 'solid-js';
import { SingleDateField } from '../../DateField';
import { ComboBox } from '../../shell/ComboBox';
import { ApiError, api, json } from '../../platform';
import { FetchState, FormDialog } from './Controls';
import { schedulePage, taskOperation, taskUrl, useCommand, useLoad } from './data';
import { duration, field, pad, pathId, writable, type Space, type Task, type TaskDetail, type Workspace } from './model';
import { canChange, dateTime, type Interval, type ReportEntry } from './reportTime';
import css from './Reports.module.css';
import s from './tasks.module.css';

export type ReportDraft = Interval & {entry?: ReportEntry; moveTask?:boolean};

export function editDraft(entry: ReportEntry): ReportDraft {
  return {entry, start: Date.parse(entry.started_at), end: entry.ended_at ? Date.parse(entry.ended_at) : Date.now()};
}

export function durationSeconds(input: string) {
  const match = /^(\d+)(?::([0-5]?\d)(?::([0-5]?\d))?)?$/.exec(input.trim());
  if (!match) return;
  const seconds = match[2] === undefined ? Number(match[1]) * 60 :
    Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3] ?? 0);
  return Number.isSafeInteger(seconds) && seconds > 0 ? seconds : undefined;
}

function localInput(instant: number) {
  const date = new Date(instant);
  return dateTime(instant) + (date.getSeconds() ? ':' + pad(date.getSeconds()) : '');
}

// Leave unchanged instants untouched. A browser-local input has neither
// a UTC offset nor sub-second precision, unlike the stored timer record.
function readTime(value: string, original: number) {
  if (value === localInput(original)) return original;
  const ms = Date.parse(value);
  if (!Number.isFinite(ms) || dateTime(ms) !== value.slice(0,16)) {
    throw new ApiError(400,'有効な日時を指定してください。');
  }
  return ms;
}

type EditorProps = {
  ctx: Workspace; draft: ReportDraft; scope: string; close: () => void; saved: () => void;
};

export function ReportEditor(props:EditorProps) {
  return <Show when={props.draft.moveTask && props.draft.entry} fallback={<EntryForm {...props}/>}>
    {row=><MoveTask {...props} entry={row()}/>}
  </Show>;
}

function MoveTask(props:EditorProps & {entry:ReportEntry}) {
  const command=useCommand(()=>props.ctx);
  const move=taskOperation();
  const task=useLoad<TaskDetail>(()=>'/api/tasks/'+pathId(props.entry.task_id)+'?projection=panel');
  const spaces=useLoad<{spaces:Space[]}>(()=>'/api/spaces');
  const [space,setSpace]=createSignal('');
  const [destination,setDestination]=createSignal('');
  const allowed=createMemo(()=>props.ctx.projects.filter(p=>p.id!==props.entry.project_id && !p.is_completed &&
    p.is_participating!==false && writable(props.ctx,p.id)));
  const choices=createMemo(()=>allowed().filter(p=>!space() || p.space_id===space()));
  const disabled=()=>{
    const snapshot=task.data();
    return !snapshot?.updated_at || snapshot.id!==props.entry.task_id || snapshot.project_id!==props.entry.project_id ||
      !canChange(props.ctx,props.entry) || !choices().some(p=>p.id===destination());
  };
  function submit(_:FormData,committed:()=>void) {
    if (disabled()) return;
    const snapshot=task.data()!;
    const changes={project_id:destination(),...(snapshot.parent_task_id && {parent_task_id:null})};
    void command.createRequest(()=>move({
      action:'update',task_id:snapshot.id,expected_updated_at:snapshot.updated_at,changes,
    }),()=>{committed();props.close();props.saved();window.dispatchEvent(new Event('aoitalk-task-created'));});
  }
  return <div class={css.editor}>
    <FormDialog inline ctx={props.ctx} title="タスクと全作業記録の移動" submit="タスクを移動"
      busy={command.busy()} disabled={disabled()} error={command.error()} close={props.close} save={submit}>
      <FetchState query={task}/>
      <div class={s.row}>
        <strong>{props.entry.task_title}</strong><span class={s.meta}>移動元　{props.entry.project_name}</span>
      </div>
      <div class={css.picker}>
        <div class="comboField"><ComboBox showLabel label="移動先のスペース" value={space()}
          change={id=>{setDestination('');setSpace(id);}}
          options={[{value:'',label:'すべてのスペース'},...(spaces.data()?.spaces ?? [])
            .filter(item=>allowed().some(p=>p.space_id===item.id)).map(item=>({value:item.id,label:item.name}))]}/></div>
        <div class="comboField"><ComboBox showLabel label="移動先のプロジェクト" value={destination()}
          placeholder={choices().length?'移動先を選択':'移動できるプロジェクトがありません'} change={id=>setDestination(id)}
          options={choices().map(p=>({value:p.id,label:p.name,detail:spaces.data()?.spaces.find(space=>space.id===p.space_id)?.name ?? ''}))}/></div>
      </div>
    </FormDialog>
  </div>;
}

function EntryForm(props: EditorProps) {
  const command = useCommand(() => props.ctx);
  const create = taskOperation();
  const entry = () => props.draft.entry;
  const running = () => !!entry() && !entry()?.ended_at;
  const projects = createMemo(() => props.ctx.projects.filter(project =>
    !project.is_completed && project.is_participating !== false && writable(props.ctx,project.id) &&
    (!props.scope || props.scope === project.id || props.scope === 'space:' + project.space_id)));
  const [project, setProject] = createSignal(() =>
    projects().find(p => p.id === props.ctx.projectId)?.id ?? (projects().length === 1 ? projects()[0]!.id : ''));
  const [name,setName] = createSignal('');
  const [selected,setSelected] = createSignal<Task>();
  const [created,setCreated] = createSignal('');
  const candidates = useLoad(() => !entry() && project() && !created() ? taskUrl(project(), '', '', 0) : '', schedulePage);
  const tasks = createMemo(() => {
    const query = name().normalize('NFKC').trim().toLocaleLowerCase();
    return (candidates.data()?.tasks ?? []).filter(task => task.project_id === project() && !task.parent_task_id &&
      task.title.normalize('NFKC').toLocaleLowerCase().includes(query)).slice(0,6);
  });
  const present = () => {
    const row = entry();
    return row ? canChange(props.ctx,row) : projects().some(p => p.id === project());
  };
  const [startVal, setStartVal] = createSignal(() => localInput(props.draft.start));
  const [endVal, setEndVal] = createSignal(() => localInput(props.draft.end));
  let length!: HTMLInputElement;
  function updateLength(fromText = startVal(), toText = endVal()) {
    if (running()) return;
    const delta = Date.parse(toText) - Date.parse(fromText);
    length.value = delta > 0 ? duration(delta/1000) : '';
  }
  function setLength() {
    const seconds = durationSeconds(length.value);
    const ms = Date.parse(startVal()) + (seconds ?? 0)*1000;
    if (!seconds || !Number.isFinite(new Date(ms).getTime())) {
      length.setCustomValidity('作業時間は分数または 時:分:秒 で入力してください。');
      return;
    }
    setEndVal(localInput(ms));
    length.value = duration(seconds);
    length.setCustomValidity('');
  }
  function revert(row: ReportEntry) {
    if (!row.original_started_at || !row.original_ended_at) return;
    const nextStart = localInput(Date.parse(row.original_started_at));
    const nextEnd = localInput(Date.parse(row.original_ended_at));
    setStartVal(nextStart);
    setEndVal(nextEnd);
    updateLength(nextStart, nextEnd);
  }
  function submit(data: FormData, committed: () => void) {
    if (!present()) return;
    const row = entry();
    void command.createRequest(async () => {
      const from = readTime(field(data,'start'),props.draft.start);
      const to = running() ? undefined : readTime(field(data,'end'),props.draft.end);
      if (to !== undefined && from >= to) throw new ApiError(400,'終了時刻を開始時刻より後にしてください。');
      const note = String(data.get('note') ?? '').replace(/\r\n?/g,'\n');
      const values:Record<string,string> = {};
      if (!row || note !== (row.note ?? '').replace(/\r\n?/g,'\n')) values.note = note;
      if (!row || from !== props.draft.start) values.started_at = new Date(from).toISOString();
      if (to !== undefined && (!row || to !== props.draft.end)) values.ended_at = new Date(to).toISOString();
      if (row) {
        if (!Object.keys(values).length) return;
        return api('/api/time-entries/' + pathId(row.id),json('PATCH',values));
      }

      let taskId = created() || selected()?.id;
      if (!taskId) {
        const title = name().trim();
        if (!title) throw new ApiError(400,'タスク名を入力するか、既存のタスクを選択してください。');
        const result = await create({action:'create',payload:{project_id:project(),title,status:'open',priority:'medium'}});
        // If logging fails, retry only that step, never recreate the Task.
        taskId = result.id;
        setCreated(taskId);
        window.dispatchEvent(new Event('aoitalk-task-created'));
      }
      if (!present()) throw new ApiError(403,'作業時間を記録する権限がありません。');
      return api('/api/time-entries/log',json('POST',{task_id:taskId,...values}));
    }, () => { committed(); props.close(); props.saved(); });
  }
  return <div class={css.editor}>
    <FormDialog inline ctx={props.ctx} title={entry() ? '作業記録を編集' : '作業時間を記録'}
      submit={entry() || selected() || created() ? '記録を保存' : 'タスクを作成して記録'}
      disabled={!present() || !entry() && !name().trim()} busy={command.busy()} error={command.error()}
      save={submit} close={props.close}>
      <Show when={entry()} fallback={<>
        <div class={css.picker}>
          <div class="comboField"><ComboBox showLabel label="プロジェクト" value={project()} disabled={!!created()}
            placeholder="作成先を選択" change={id=>{setProject(id);setName('');setSelected();}}
            options={projects().map(p=>({value:p.id,label:p.name}))}/></div>
          <label>タスク名<input autocomplete="off" maxlength={255} required value={name()} disabled={!!created()}
            placeholder="タスクの検索・作成" onInput={e => { setSelected(); setName(e.currentTarget.value); }}/></label>
        </div>
        <Show when={created()}><p role="status">タスク作成済み</p></Show>
        <FetchState query={candidates}/>
        <Show when={tasks().length}><div class={s.row} role="group" aria-label="既存タスク">
          <For each={tasks()}>{task =>
            <button type="button" aria-pressed={selected()?.id === task.id ? 'true' : 'false'}
              onClick={() => {setSelected(task);setName(task.title);}}>{task.title}</button>}
          </For>
        </div></Show>
      </>}>{value => <div class={s.row}>
        <strong>{value().task_title}</strong><span class={s.meta}>{value().project_name}</span>
        <Show when={value().original_started_at && value().original_ended_at && !running()}>
          <button type="button" class={s.link} onClick={() => revert(value())}>元の時刻に戻す</button>
        </Show>
      </div>}</Show>
      <div class={css.inputs} onKeyDown={e=>{
        if(e.key!=='Enter' || e.shiftKey || e.altKey || e.defaultPrevented)return;
        e.preventDefault();
        if(e.isComposing || e.keyCode===229 || e.repeat)return;
        if(e.target===length)setLength();
        e.currentTarget.closest('form')?.requestSubmit();
      }}>
        <label>作業開始<SingleDateField label="作業開始" name="start" withTime includeSeconds required
          value={startVal()} onChange={next => { setStartVal(next); length?.setCustomValidity(''); updateLength(next, endVal()); }} /></label>
        <Show when={!running()} fallback={<span>計測中</span>}>
          <label>作業終了<SingleDateField label="作業終了" name="end" withTime includeSeconds required
            value={endVal()} onChange={next => { setEndVal(next); length?.setCustomValidity(''); updateLength(startVal(), next); }} /></label>
          <label>作業時間<input ref={length} defaultValue={duration((props.draft.end - props.draft.start)/1000)}
            onInput={e=>e.currentTarget.setCustomValidity('')} onBlur={setLength}
          /></label>
        </Show>
        <label>メモ<textarea aria-label="メモ" name="note" rows={2} defaultValue={entry()?.note ?? ''}/></label>
      </div>
    </FormDialog>
  </div>;
}
