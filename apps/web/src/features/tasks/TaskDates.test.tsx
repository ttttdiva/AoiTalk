import { captureArtifact, expectNoDiagnostics } from '@solidjs/diagnostics';
import { cleanup, fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush, Show } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { Calendar } from './Calendar';
import { useListActions } from './listActions';
import type { Occurrence, Task, TaskDetail, Workspace } from './model';
import { createListClock, dateTone, effectiveSchedule, SingleDateField, TaskDatePair, TaskDatePicker, TaskRepeatButton, useDateEditor, type DateTarget } from './TaskDates';
import { recurrenceLabel, type RecurrenceDraft } from './TaskRecurrence';

const task:Task={
  id:'t',project_id:'p',project_name:'案件',title:'打ち合わせ',status:'open',priority:'medium',updated_at:'2026-12-01T12:34:56Z',
  start_at:'2026-12-15T13:15:07',end_at:'2026-12-16T17:20:08',all_day:false,
};

test('開始済みは期限超過まで黄色、期限と同時刻はまだ超過しない',()=>{
  const at = new Date(2026,11,16,17,20,8).getTime();
  const tones = (row:Task,now=at) => (['start_at','end_at'] as const).map(field=>dateTone(effectiveSchedule(row),field,now));
  expect(tones(task)).toEqual(['current','current']);
  expect(tones(task,at+1)).toEqual(['overdue','overdue']);
  expect(tones({...task,end_at:null})).toEqual(['current',undefined]);
  expect(tones({...task,end_at:'2026-12-17T00:00'})).toEqual(['current',undefined]);
  expect(tones({...task,start_at:'2026-12-16T23:00',end_at:null})).toEqual(['current',undefined]);
  expect(tones({...task,start_at:'2026-12-17T00:00',end_at:null})).toEqual([undefined,undefined]);
  expect(tones({...task,start_at:null,end_at:null})).toEqual([undefined,undefined]);
  expect(tones({...task,end_at:'2026-12-16T00:00'})).toEqual(['overdue','overdue']);
  expect(tones({...task,end_at:'2026-12-16T00:00',all_day:true})).toEqual(['current','current']);
});

test('開始日〜期限の期間中（両端含む・月末・年跨ぎ含む）は開始日を黄色維持し、他条件は既存仕様を保つ',()=>{
  const tones = (start_at:string|null,end_at:string|null,all_day:boolean,now:Date) =>
    (['start_at','end_at'] as const).map(field=>dateTone({start_at,end_at,all_day},field,now.getTime()));
  const dec30 = new Date(2026,11,30,23,12,0);
  // 昨日〜今日 / 昨日〜明日 / 今日〜今日 / 今日〜明日（終日）
  expect(tones('2026-12-29','2026-12-30',true,dec30)).toEqual(['current','current']);
  expect(tones('2026-12-29','2026-12-31',true,dec30)).toEqual(['current',undefined]);
  expect(tones('2026-12-30','2026-12-30',true,dec30)).toEqual(['current','current']);
  expect(tones('2026-12-30','2026-12-31',true,dec30)).toEqual(['current',undefined]);
  // 翌日（12/31）になっても期間中は黄色を維持し、Due Date も当日として黄色
  expect(tones('2026-12-30','2026-12-31',true,new Date(2026,11,31,0,0,0))).toEqual(['current','current']);
  // 未来開始 / 期限切れ / 期限未設定
  expect(tones('2026-12-31','2027-01-02',true,dec30)).toEqual([undefined,undefined]);
  expect(tones('2026-12-28','2026-12-29',true,dec30)).toEqual(['overdue','overdue']);
  expect(tones('2026-12-30',null,true,dec30)).toEqual(['current',undefined]);
  expect(tones('2026-12-29',null,true,dec30)).toEqual(['current',undefined]);
  // 月末・年跨ぎ（2026-12-30 〜 2027-01-02）
  expect(tones('2026-12-30','2027-01-02',true,new Date(2026,11,31,23,59,59))).toEqual(['current',undefined]);
  expect(tones('2026-12-30','2027-01-02',true,new Date(2027,0,1,0,0,0))).toEqual(['current',undefined]);
  expect(tones('2026-12-30','2027-01-02',true,new Date(2027,0,2,23,59,59))).toEqual(['current','current']);
  expect(tones('2026-12-30','2027-01-02',true,new Date(2027,0,3,0,0,0))).toEqual(['overdue','overdue']);
  // 日時付き（開始日が昨日・期限が明日）
  expect(tones('2026-12-29T09:00:00','2026-12-31T18:00:00',false,dec30)).toEqual(['current',undefined]);
  expect(tones('2026-12-30T09:00:00','2026-12-31T18:00:00',false,dec30)).toEqual(['current',undefined]);
});

test('終日・日付のみ・繰り返しの表示日はローカルの翌日零時から超過する',()=>{
  const midnight = new Date(2027,0,1).getTime();
  for (const row of [
    {...task,all_day:true,end_at:'2026-12-31T00:00:00'},
    {...task,end_at:'2026-12-31'},
    {...task,effective_start_at:'2026-12-31',effective_end_at:'2026-12-31T10:00',effective_all_day:true},
  ]) {
    const schedule = effectiveSchedule(row);
    expect(dateTone(schedule,'end_at',midnight-1)).toBe('current');
    expect(dateTone(schedule,'end_at',midnight)).toBe('overdue');
  }
});

test('一覧を開いたまま期限と翌日零時を越えると表示を更新する',()=>{
  vi.useFakeTimers();
  try {
    vi.setSystemTime(new Date(2026,11,31,23,59,58));
    const row = {...task,start_at:'2026-12-31',end_at:'2026-12-31T23:59:59'};
    const view = render(()=>{
      const clock = createListClock(()=>[row]);
      return <output>{dateTone(row,'end_at',clock())} {new Date(clock()).getDate()}</output>;
    });
    flush();
    vi.advanceTimersByTime(1000); flush();
    expect(view.container).toHaveTextContent('current 31');
    vi.advanceTimersByTime(1); flush();
    expect(view.container).toHaveTextContent('overdue 31');
    vi.advanceTimersByTime(999); flush();
    expect(view.container).toHaveTextContent('overdue 1');
    view.unmount();
  } finally { vi.useRealTimers(); }
});

function workspace():Workspace {
  return {
    projects:[{id:'p',name:'案件',owner_id:'me',is_completed:false}],
    user:{id:'me',role:'user',username:'a',display_name:'A',auth_source:'local'},route:{section:'tasks'},
    navigate:vi.fn(),refreshProjects:vi.fn(),registerGuard:()=>()=>{},online:true,
  };
}

function mount(row=task,rule:Record<string,unknown>|null=null,occurrence?:Occurrence) {
  const reload=vi.fn();
  const ctx=workspace();
  const writes:unknown[]=[];
  const fetcher=vi.fn<typeof fetch>(async(url,init)=>{
    if(String(url).endsWith('/recurrence') && init?.method==='DELETE')return Response.json({success:true});
    if(String(url).endsWith('/recurrence') && !init?.body)return Response.json(rule);
    if(!init?.body)return Response.json({...row,recurrence_rule:rule,occurrences:[{
      id:'occ',task_id:'t',source_kind:'recurrence_override:12',
      start_at:row.effective_start_at??row.start_at,end_at:row.effective_end_at??row.end_at,all_day:row.effective_all_day??row.all_day,
      original_start_at:'2026-12-14T13:15:07',
    }]});
    const data=JSON.parse(String(init.body));
    writes.push(data);
    if(String(url).endsWith('/recurrence'))return Response.json({...data,task_id:row.id});
    return Response.json({operation_id:String(url).split('/').at(-1),committed:true,action:data.action,result:{id:'t'}});
  });
  vi.stubGlobal('fetch',fetcher);
  render(()=>{
    const [dates,setDates]=createSignal<DateTarget>();
    const dateEditing=useDateEditor();
    const actions=useListActions(()=>ctx,reload);
    return <>
      <TaskDatePair editing={dateEditing} task={row} occurrence={occurrence} disabled={false} actions={actions} open={setDates} active={dates()}/>
      <TaskRepeatButton task={{...row,recurrence_rule:rule} as TaskDetail} disabled={false} open={setDates} active={dates()}/>
      <Show when={dates()} keyed>{target=>
        <TaskDatePicker editing={dateEditing} ctx={ctx} target={target} actions={actions} close={()=>setDates()} reload={reload}/>}
      </Show>
    </>;
  });
  return {writes,reload,fetcher};
}

function click(name:string|RegExp) {
  fireEvent.click(screen.getByRole('button',{name}));
  flush();
}
function select(label:string,name:string) {
  click(label);
  fireEvent.click(screen.getByRole('option',{name}));
  flush();
}
function enter(name:string,value:string) {
  const input=screen.getByLabelText(name);
  fireEvent.input(input,{target:{value}});
  flush();
  fireEvent.keyDown(input,{key:'Enter'});
  flush();
}
// 日付が未設定のカレンダーは当月を開くため、選択する日付の月に合わせる。
function useDecemberCalendar() {
  vi.useFakeTimers({toFake:['Date'],now:new Date(2026,11,10,12)});
}
afterEach(()=>{
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test('一覧と詳細の日時編集はモーダルを作らず、開始から期限へ進んで一回で更新する',async()=>{
  const {artifact}=await captureArtifact(async()=>{
    const {writes,reload}=mount();
    click(/^Start Dateを変更/);
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(()=>expect(screen.getByLabelText('Start Date')).toHaveFocus());
    click(/^2026-12-17 /);
    expect(screen.getByLabelText('Due Date')).toHaveFocus();
    expect(writes).toHaveLength(0);
    click(/^2026-12-18 /);
    await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
    expect(writes).toEqual([{action:'update',task_id:'t',expected_updated_at:task.updated_at,
      changes:{start_at:'2026-12-17T13:15',end_at:'2026-12-18T17:20'}}]);
    expect(screen.queryByRole('group',{name:'日時を選択'})).toBeNull();
  });
  expectNoDiagnostics(artifact);
});

test('期限の時刻入力で日付と開始秒を維持し、逆転時は書き込まずEscで元のセルに戻る',async()=>{
  const {writes,reload}=mount();
  click(/^Due Dateを変更/);
  enter('Due Date','2026-12-01');
  expect(screen.getByRole('alert')).toHaveTextContent('Due DateはStart Date以降');
  fireEvent.keyDown(screen.getByLabelText('Due Date'),{key:'Escape'});flush();
  expect(screen.getByRole('button',{name:/^Due Dateを変更/})).toHaveFocus();
  expect(writes).toHaveLength(0);
  click(/^Due Dateを変更/);
  enter('Due Date','20:15');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toEqual([expect.objectContaining({changes:{end_at:'2026-12-16T20:15'}})]);
});

test('繰り返しの移動は現在の発生と元時刻を照合し、明示した範囲で保存する',async()=>{
  const {writes,reload,fetcher}=mount({...task,recurrence:{current_occurrence_start_at:task.start_at}});
  click(/^Due Dateを変更/);
  click(/^2026-12-17 /);
  expect(writes).toHaveLength(0);
  select('日程の変更範囲','この回と以降の予定');
  click('適用');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(fetcher.mock.calls.at(-1)?.[0]).toBe('/api/task-occurrences/occ');
  expect(writes).toEqual([{start_at:'2026-12-15T13:15:07',end_at:'2026-12-17T17:20',all_day:false,
    mode:'future',original_start_at:'2026-12-14T13:15:07'}]);
});

test('作成フォームでは外側クリックで確定し、フォーム送信までAPIに送らない',()=>{
  const ctx = workspace();
  const [sched,setSched]=createSignal<{start_at:string|null;end_at:string|null;all_day:boolean}>({start_at:null,end_at:null,all_day:false});
  const [rule,setRule]=createSignal<RecurrenceDraft|null>(null);
  const [target,setTarget]=createSignal<DateTarget>();
  const editing=useDateEditor();
  let latest:{start_at:string|null;end_at:string|null;all_day:boolean}={start_at:null,end_at:null,all_day:false};
  const update=(next:{start_at:string|null;end_at:string|null;all_day:boolean})=>{ latest=next; setSched(next); };
  const draftTask=()=>({...task,id:'',...sched(),recurrence:rule()?{}:null});
  render(()=><>
    <TaskDatePair editing={editing} task={draftTask()} disabled={false} active={target()} open={setTarget}
      onClear={field=>update({...latest,[field]:null})}/>
    <Show when={target()} keyed>{active=>
      <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={()=>{}}
        draft={{apply:update,rule:rule(),saveRule:setRule}}/>
    }</Show>
  </>);
  click(/^Start Dateを変更/);
  enter('Start Date','2026/12/17');
  fireEvent.pointerDown(document.body);flush();
  expect(latest).toEqual({start_at:'2026-12-17',end_at:null,all_day:true});
  click('Start Dateを解除');
  expect(latest.start_at).toBeNull();
});

test('一覧の日時欄で繰り返しを設定し、詳細画面やダイアログは開かない',async()=>{
  const {artifact}=await captureArtifact(async()=>{
    const {writes,reload}=mount();
    click(/^Start Dateを変更/);
    click('繰り返しを設定');
    await screen.findByLabelText('繰り返し頻度');
    expect(screen.queryByRole('dialog')).toBeNull();
    click('火');
    fireEvent.click(screen.getByLabelText('祝日をスキップ（土日は含まない）'));flush();
    click('保存');
    await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
    expect(writes).toEqual([expect.objectContaining({rrule:'FREQ=WEEKLY;BYDAY=TU',skip_holiday:true,skip_weekend:false})]);
  });
  expectNoDiagnostics(artifact);
});

test('未対応の複合規則を保持したまま繰り返し条件だけ変更する',async()=>{
  const rule={rrule:'FREQ=MONTHLY;BYDAY=MO;BYSETPOS=-1',task_id:'t',updated_at:'v1',skip_mode:'omit'};
  const {writes,reload}=mount({...task,recurrence:{}},rule);
  click(/^Due Dateを変更/);
  fireEvent.click(await screen.findByRole('button',{name:'カスタム'}));flush();
  expect(await screen.findByLabelText('繰り返し規則')).toHaveValue(rule.rrule);
  fireEvent.click(screen.getByLabelText('新しいタスクを作成'));flush();
  click('保存');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toEqual([expect.objectContaining({rrule:rule.rrule,skip_mode:'omit',create_new:true})]);
});

test('終日の切り替えを戻すと時刻が復元され、変更なしでは保存しない',()=>{
  const {writes}=mount();
  click(/^Start Dateを変更/);
  fireEvent.click(screen.getByLabelText('終日'));flush();
  expect(screen.getByLabelText('Start Date')).toHaveValue('2026/12/15');
  fireEvent.click(screen.getByLabelText('終日'));flush();
  expect(screen.getByLabelText('Start Date')).toHaveValue('2026/12/15 13:15');
  click('適用');
  expect(writes).toHaveLength(0);
});

test('同日の期限を日付だけ指定すると深夜開始から1時間後、明示した時刻はそのまま保持する',async()=>{
  const {writes}=mount({...task,all_day:true,start_at:'2026-12-15',end_at:'2026-12-15'});
  click(/^Start Dateを変更/);
  enter('Start Date','2026/12/15 00:00');
  expect(screen.getByLabelText('Due Date')).toHaveValue('2026/12/15 01:00');
  enter('Due Date','2026/12/15 00:00');
  await waitFor(()=>expect(writes).toEqual([expect.objectContaining({
    changes:{start_at:'2026-12-15T00:00',end_at:'2026-12-15T00:00',all_day:false},
  })]));
});

test('編集中にもう一方の欄だけ解除しても外へ出るまで下書きを一括保持する',async()=>{
  const {writes}=mount();
  click(/^Start Dateを変更/);
  enter('Start Date','2026/12/16 10:00');
  const clear=screen.getByRole('button',{name:'Due Dateを解除'});
  fireEvent.pointerDown(clear);
  fireEvent.click(clear);flush();
  expect(writes).toHaveLength(0);
  fireEvent.pointerDown(document.body);flush();
  await waitFor(()=>expect(writes).toEqual([expect.objectContaining({
    changes:{start_at:'2026-12-16T10:00',end_at:null},
  })]));
});

test('繰り返し編集からEscapeで日時、元のセルの順に戻る',async()=>{
  const {writes}=mount();
  click(/^Due Dateを変更/);
  click('繰り返しを設定');
  await screen.findByLabelText('繰り返し頻度');
  expect(screen.getByTitle('日時に戻る')).toHaveFocus();
  fireEvent.keyDown(document.activeElement!,{key:'Escape'});flush();
  expect(screen.getByLabelText('Due Date')).toHaveFocus();
  fireEvent.keyDown(document.activeElement!,{key:'Escape'});flush();
  expect(screen.getByRole('button',{name:/^Due Dateを変更/})).toHaveFocus();
  expect(writes).toHaveLength(0);
});

test('日付入力が不正なら新規フォームの確定を止め、修正した日程だけを受け取る',()=>{
  const ctx = workspace();
  const [sched,setSched]=createSignal<{start_at:string|null;end_at:string|null;all_day:boolean}>({start_at:'2026-12-15',end_at:'2026-12-16',all_day:true});
  const [rule,setRule]=createSignal<RecurrenceDraft|null>(null);
  const [target,setTarget]=createSignal<DateTarget>();
  const editing=useDateEditor();
  let latest:{start_at:string|null;end_at:string|null;all_day:boolean}={start_at:'2026-12-15',end_at:'2026-12-16',all_day:true};
  const update=(next:{start_at:string|null;end_at:string|null;all_day:boolean})=>{ latest=next; setSched(next); };
  const draftTask=()=>({...task,id:'',...sched(),recurrence:rule()?{}:null});
  render(()=><>
    <TaskDatePair editing={editing} task={draftTask()} disabled={false} active={target()} open={setTarget}
      onClear={field=>update({...latest,[field]:null})}/>
    <Show when={target()} keyed>{active=>
      <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={()=>{}}
        draft={{apply:update,rule:rule(),saveRule:setRule}}/>
    }</Show>
  </>);
  click(/^Due Dateを変更/);
  enter('Due Date','2026-02-30');
  expect(latest.end_at).toBe('2026-12-16');
  enter('Due Date','2026/12/20');
  expect(latest.end_at).toBe('2026-12-20');
});

test.each([true,false])('移動確認は案件を離れたら解除し、同じ案件のみ保存する（切替 %s）',async change=>{
  const row={...task,id:'occ',task_id:task.id,end_at:'2026-12-15T15:20:08',source_kind:'recurrence',
    original_start_at:'2026-12-14T13:15:07'};
  const writes:unknown[]=[];
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async(url,init)=>{
    const path=new URL(String(url),location.origin).pathname;
    if(path==='/api/spaces')return Response.json({spaces:[]});
    if(path==='/api/tasks')return Response.json([]);
    if(path==='/api/task-occurrences')return Response.json([row]);
    if(path==='/api/task-occurrences/occ' && init?.method==='PATCH') {
      writes.push(JSON.parse(String(init.body)));
      return Response.json(row);
    }
    throw new Error(path);
  }));
  const [scope,setScope]=createSignal('p');
  const ctx:Workspace={...workspace(),get route(){return {section:'calendar',id:'2026-12-15',sub:scope()};}};
  render(()=><Calendar ctx={ctx}/>);
  const card=await screen.findByRole('button',{name:/打ち合わせ/});
  fireEvent.dragStart(card);
  fireEvent.drop(screen.getByRole('button',{name:/^2026\/12\/19 /}));
  flush();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByRole('form',{name:'移動する予定'})).toBeVisible();
  expect(card).toBeVisible();
  expect(writes).toHaveLength(0);
  if(change) {
    setScope('other'); flush();
    expect(screen.queryByRole('form',{name:'移動する予定'})).toBeNull();
    setScope('p'); flush();
    expect(screen.queryByRole('form',{name:'移動する予定'})).toBeNull();
    expect(writes).toHaveLength(0);
    return;
  }
  select('日程の変更範囲','この回と以降の予定');
  click('変更を保存');
  await waitFor(()=>expect(writes).toEqual([{
    start_at:'2026-12-19T13:15:07',end_at:'2026-12-19T15:20:08',all_day:false,mode:'future',
    original_start_at:row.original_start_at,
  }]));
});

const complex='FREQ=MONTHLY;BYDAY=MO;BYSETPOS=-1';
test.each([
  {start:';COUNT=3',count:'',until:'',expected:'',forever:true},
  {start:'',count:'5',until:'',expected:';COUNT=5',forever:false},
  {start:';COUNT=3',count:'',until:'2027-01-31',expected:';UNTIL=20270131T235959',forever:false},
  {start:';UNTIL=20270131T235959',count:'8',until:'',expected:';COUNT=8',forever:false},
])('複合規則の終了条件だけを変更する $start → $expected',async({start,count,until,expected,forever})=>{
  const rule={rrule:complex+start,task_id:'t',updated_at:'v1'};
  const {writes,reload}=mount({...task,recurrence:{}},rule);
  click(/^Due Dateを変更/);
  fireEvent.click(await screen.findByRole('button',{name:'カスタム'}));flush();
  const toggle=await screen.findByLabelText('永続的に繰り返す') as HTMLInputElement;
  if(toggle.checked!==forever) {fireEvent.click(toggle);flush();}
  if(!forever) {
    fireEvent.input(screen.getByLabelText('回数'),{target:{value:count}});flush();
    if (until) {
      click(/^終了日を変更/);
      enter('終了日', until);
    } else if (screen.queryByRole('button',{name:'終了日を解除'})) {
      click('終了日を解除');
    }
  }
  click('保存');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toEqual([expect.objectContaining({
    rrule:complex+expected,recur_forever:forever,end_count:Number(count)||null,end_date:until?until+'T23:59:59':null,
  })]);
});

test.each([true,false])('終了回数と終了日は片方を入れるともう片方が空になる（既存設定 $0）',async(existing)=>{
  const rule={rrule:complex+';COUNT=3',task_id:'t',updated_at:'v1'};
  const {writes}=existing?mount({...task,recurrence:{}},rule):mount();
  click(/^Due Dateを変更/);
  fireEvent.click(await screen.findByRole('button',{name:existing?'カスタム':'繰り返しを設定'}));flush();
  const toggle=await screen.findByLabelText('永続的に繰り返す') as HTMLInputElement;
  if(toggle.checked) {fireEvent.click(toggle);flush();}
  const countInput=screen.getByLabelText('回数') as HTMLInputElement;
  fireEvent.input(countInput,{target:{value:'3'}});flush();
  expect(countInput).toHaveValue(3);
  click(/^終了日を変更/);
  enter('終了日','2027-01-31');
  expect(countInput).toHaveValue(null);
  fireEvent.input(countInput,{target:{value:'4'}});flush();
  expect(countInput).toHaveValue(4);
  expect(screen.queryByRole('button',{name:'終了日を解除'})).toBeNull();
  expect(writes).toHaveLength(0);
});

test('カスタム入力で終了条件を直書きした場合も二重指定を防ぎ、修正後は終了回数を同期する',async()=>{
  const rule={rrule:complex,task_id:'t',updated_at:'v1'};
  const {writes,reload}=mount({...task,recurrence:{}},rule);
  click(/^Start Dateを変更/);
  fireEvent.click(await screen.findByRole('button',{name:'カスタム'}));flush();
  await screen.findByLabelText('繰り返し頻度');
  const input=screen.getByLabelText('繰り返し規則');
  fireEvent.input(input,{target:{value:complex+';COUNT=3;UNTIL=20270131T235959'}});flush();
  click('保存');
  expect(await screen.findByRole('alert')).toHaveTextContent('どちらか一方');
  expect(writes).toHaveLength(0);
  fireEvent.input(input,{target:{value:complex+';COUNT=4'}});flush();
  click('保存');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toEqual([expect.objectContaining({rrule:complex+';COUNT=4',recur_forever:false,end_count:4,end_date:null})]);
});

test('繰り返し一覧の期限は系列初回でなく表示中の次回を基準に更新する',async()=>{
  const start='2027-01-12T10:00:37',end='2027-01-12T11:00:56';
  const next={...task,all_day:true,recurrence:{next_occurrence_at:start}};
  expect(effectiveSchedule(next).end_at).toBeNull();
  const {writes,reload}=mount({...next,effective_start_at:start,effective_end_at:end,effective_all_day:false});
  click(/^Due Dateを変更 2027\/01\/12 11:00/);
  expect(screen.getByLabelText('Start Date')).toHaveValue('2027/01/12 10:00');
  expect(screen.getByLabelText('Due Date')).toHaveValue('2027/01/12 11:00');
  enter('Due Date','12:30');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toEqual([{start_at:start,end_at:'2027-01-12T12:30',mode:'single',all_day:false,
    original_start_at:'2026-12-14T13:15:07'}]);
});

test('タスク詳細に有効日時がない場合は対象の予定で開始・期限・終日を揃える',()=>{
  const start='2027-01-12T10:00:37',end='2027-01-12T11:00:56';
  const detail={...task,all_day:true,recurrence:{current_occurrence_start_at:start},occurrences:[
    {task_id:task.id,source_kind:'recurrence_skip',start_at:start,end_at:task.end_at,all_day:true},
    {task_id:task.id,source_kind:'recurrence',start_at:start,end_at:end,all_day:false},
  ]};
  expect(effectiveSchedule(detail)).toEqual({start_at:start,end_at:end,all_day:false});
});

test('複合規則の終了条件を変更しなければ元の句順と時刻を保持する',async()=>{
  const rule={rrule:'FREQ=MONTHLY;UNTIL=20270301T120000;BYDAY=MO;BYSETPOS=-1',task_id:'t',updated_at:'v1'};
  const {writes,reload}=mount({...task,recurrence:{}},rule);
  click(/^Due Dateを変更/);
  fireEvent.click(await screen.findByRole('button',{name:'カスタム'}));flush();
  fireEvent.click(await screen.findByLabelText('祝日をスキップ（土日は含まない）'));flush();
  click('保存');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes[0]).toMatchObject({rrule:rule.rrule,skip_holiday:true});
  expect(writes[0]).not.toHaveProperty('end_date');
});

test.each(['t','tom','tomorrow'])('日付候補 %s を確定しても同じ欄で時刻入力を続ける',async input=>{
  const {writes}=mount();
  click(/^Start Dateを変更/);
  const field=screen.getByLabelText('Start Date');
  await waitFor(()=>expect(field).toHaveFocus());
  fireEvent.input(field,{target:{value:input}});flush();
  if(input==='t') {fireEvent.keyDown(field,{key:'ArrowDown'});flush();}
  expect(screen.getByRole('option',{name:'Tomorrow'})).toHaveAttribute('aria-selected','true');
  fireEvent.keyDown(field,{key:'Enter',isComposing:true});flush();
  expect(field).toHaveValue(input);
  fireEvent.keyDown(field,{key:'Enter'});flush();
  expect(field).toHaveValue('Tomorrow ');
  expect(field).toHaveFocus();
  expect(screen.queryByRole('listbox')).toBeNull();
  expect(writes).toHaveLength(0);
  enter('Start Date','Tomorrow 13:30');
  expect(screen.getByLabelText('Due Date')).toHaveFocus();
});

test('時刻の候補をクリックしても確定せず、曜日入力の途中でも候補を表示する',async()=>{
  const {writes}=mount();
  click(/^Start Dateを変更/);
  const field=screen.getByLabelText('Start Date');
  await waitFor(()=>expect(field).toHaveFocus());
  fireEvent.input(field,{target:{value:'fr'}});flush();
  expect(screen.getByRole('option',{name:'Friday'})).toHaveAttribute('aria-selected','true');
  fireEvent.input(field,{target:{value:'next f'}});flush();
  expect(screen.getByRole('option',{name:'Next Friday'})).toBeVisible();
  fireEvent.input(field,{target:{value:'mon'}});flush();
  expect(screen.getByRole('option',{name:'Monday'})).toBeVisible();
  fireEvent.input(field,{target:{value:'14:'}});flush();
  fireEvent.click(screen.getByRole('option',{name:'Today 14:15'}));flush();
  expect(field).toHaveValue('Today 14:15');
  expect(field).toHaveFocus();
  expect(writes).toHaveLength(0);
});

test('詳細で繰り返しの値を直接開き、階層ごとにEscapeで戻れる',async()=>{
  const {writes}=mount({...task,recurrence:{}},{rrule:'FREQ=WEEKLY;INTERVAL=2;BYDAY=TH,TU',task_id:'t',updated_at:'v1'});
  const trigger=screen.getByRole('button',{name:'系列の繰り返しを変更 2週ごと 火・木'});
  fireEvent.click(trigger);flush();
  await screen.findByLabelText('繰り返し頻度');
  expect(screen.getByLabelText('Start Date')).toBeVisible();
  expect(screen.queryByRole('button',{name:/^Start Dateを変更/})).toBeNull();
  click('繰り返し頻度');
  fireEvent.keyDown(screen.getByRole('listbox'),{key:'Escape'});flush();
  expect(screen.getByLabelText('繰り返し頻度')).toHaveFocus();
  fireEvent.keyDown(document.activeElement!,{key:'Escape'});flush();
  expect(trigger).toHaveFocus();
  expect(screen.queryByLabelText('Start Date')).toBeNull();
  fireEvent.click(trigger);flush();
  await screen.findByLabelText('繰り返し頻度');
  fireEvent.pointerDown(trigger);
  fireEvent.click(trigger);flush();
  expect(screen.queryByLabelText('繰り返し頻度')).toBeNull();
  expect(writes).toHaveLength(0);
});

test('詳細の繰り返しから設定した頻度と次回の状態だけを系列へ保存する',async()=>{
  const {writes,reload}=mount();
  click('系列の繰り返しを変更 なし');
  await screen.findByLabelText('繰り返し頻度');
  select('繰り返し頻度','毎月');
  select('次回の状態','オープン');
  click('保存');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toEqual([expect.objectContaining({rrule:'FREQ=MONTHLY',trigger_status:'closed',reset_status_to:'open'})]);
});

test('詳細は設定済みの値のみを表示し、時刻指定から終日へ一括変更する',async()=>{
  const {writes,reload}=mount();
  expect(screen.getByRole('button',{name:/^Start Dateを変更 2026\/12\/15 13:15/})).toHaveTextContent(/^2026\/12\/15 13:15$/);
  expect(screen.getByRole('button',{name:/^Due Dateを変更 2026\/12\/16 17:20/})).toHaveTextContent(/^2026\/12\/16 17:20$/);
  expect(screen.getByRole('button',{name:'系列の繰り返しを変更 なし'})).toHaveTextContent('繰り返しを設定');
  expect(screen.queryByRole('button',{name:/終日|時刻指定/})).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:/^Start Dateを変更/}));flush();
  const toggle=screen.getByRole('checkbox',{name:'終日'});
  fireEvent.click(toggle);flush();
  click('適用');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toEqual([{action:'update',task_id:'t',expected_updated_at:task.updated_at,
    changes:{all_day:true,start_at:'2026-12-15',end_at:'2026-12-16'}}]);
});

test('詳細の頻度だけを変えても終了時刻・タイムゾーン・発生回に触れない',async()=>{
  const rule={rrule:'FREQ=DAILY;UNTIL=20270301T120000Z',task_id:'t',updated_at:'v1',timezone:'Europe/London'};
  const {writes,reload}=mount({...task,recurrence:{}},rule);
  click('系列の繰り返しを変更 毎日');
  await screen.findByLabelText('繰り返し頻度');
  select('繰り返し頻度','毎月');
  click('保存');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({rrule:'FREQ=MONTHLY;UNTIL=20270301T120000Z'});
  for(const key of ['timezone','end_date','start_at','end_at','all_day','occurrences'])
    expect(writes[0]).not.toHaveProperty(key);
});

test('詳細で解除を取り消せる。確定時は繰り返しだけを削除する',async()=>{
  const rule={rrule:'FREQ=WEEKLY',task_id:'t',updated_at:'v1'};
  const {writes,reload,fetcher}=mount({...task,recurrence:{}},rule);
  click('系列の繰り返しを変更 毎週');
  await screen.findByLabelText('繰り返し頻度');
  click('解除');
  click('取消');
  expect(fetcher.mock.calls.some(([,init])=>init?.method==='DELETE')).toBe(false);
  click('解除');
  click('解除する');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  const deleted=fetcher.mock.calls.filter(([,init])=>init?.method==='DELETE');
  expect(deleted).toHaveLength(1);
  expect(String(deleted[0]?.[0])).toMatch(/\/api\/tasks\/t\/recurrence$/);
  expect(writes).toHaveLength(0);
});

test('日程のないタスクでも繰り返し画面からカレンダーで開始日を選んで一括保存できる',async()=>{
  useDecemberCalendar();
  const {writes,reload}=mount({...task,start_at:null,end_at:null,all_day:true});
  click('系列の繰り返しを変更 なし');
  await screen.findByLabelText('繰り返し頻度');
  click('保存');
  expect(await screen.findByRole('alert')).toHaveTextContent('カレンダーでStart Dateを選んでください');
  expect(screen.getByLabelText('Start Date')).toHaveFocus();
  expect(writes).toHaveLength(0);
  click(/^2026-12-18 /);
  expect(screen.getByLabelText('繰り返し頻度')).toBeVisible();
  click('保存');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toHaveLength(2);
  expect(writes[0]).toEqual({
    action:'update',task_id:'t',expected_updated_at:task.updated_at,
    changes:{start_at:'2026-12-18',end_at:'2026-12-18'},
  });
  expect(writes[1]).toMatchObject({rrule:'FREQ=WEEKLY'});
});

test('occurrence指定時はTaskDatePairで繰り返し発生回を直接更新する',async()=>{
  const occ:Occurrence={
    id:'occ-direct',task_id:'t',title:task.title,project_id:'p',project_name:'案件',
    start_at:'2026-12-20T09:00:00',end_at:'2026-12-20T10:00:00',all_day:false,
    original_start_at:'2026-12-19T09:00:00',status:'open',source_kind:'recurrence',is_generated:false,
  };
  const {writes,reload,fetcher}=mount({...task,recurrence:{}},null,occ);
  expect(screen.getByRole('button',{name:'Start Dateを変更 2026/12/20 09:00'})).toHaveTextContent(/^2026\/12\/20 09:00$/);
  expect(screen.queryByRole('button',{name:'Start Dateを解除'})).toBeNull();
  click(/^Due Dateを変更 2026\/12\/20 10:00/);
  fireEvent.input(screen.getByLabelText('Due Date'),{target:{value:'2026/12/20 11:30'}});flush();
  select('日程の変更範囲','この回と以降の予定');
  click('適用');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(fetcher.mock.calls.at(-1)?.[0]).toBe('/api/task-occurrences/occ-direct');
  expect(writes).toEqual([{
    start_at:occ.start_at,end_at:'2026-12-20T11:30',all_day:false,
    mode:'future',original_start_at:occ.original_start_at,
  }]);
});

test.each([
  {label:'両方設定済み（終日）',start_at:'2026-11-28',end_at:'2026-11-29',all_day:true,
    startText:'2026/11/28',dueText:'2026/11/29',startFilled:'yes',dueFilled:'yes'},
  {label:'両方設定済み（時刻付き）',start_at:'2026-11-28T09:30:00',end_at:'2026-11-28T18:00:00',all_day:false,
    startText:'2026/11/28 09:30',dueText:'2026/11/28 18:00',startFilled:'yes',dueFilled:'yes'},
  {label:'開始のみ設定済み',start_at:'2026-11-28',end_at:null,all_day:true,
    startText:'2026/11/28',dueText:'Due Date',startFilled:'yes',dueFilled:'no'},
  {label:'期限のみ設定済み',start_at:null,end_at:'2026-11-28T15:00:00',all_day:false,
    startText:'Start Date',dueText:'2026/11/28 15:00',startFilled:'no',dueFilled:'yes'},
  {label:'両方未設定',start_at:null,end_at:null,all_day:false,
    startText:'Start Date',dueText:'Due Date',startFilled:'no',dueFilled:'no'},
])('TaskDatePairは設定有無を個別に判定し設定済みは値のみ・未設定はプレースホルダーを表示する（$label）',({
  start_at,end_at,all_day,startText,dueText,startFilled,dueFilled,
})=>{
  mount({...task,start_at,end_at,all_day});
  const startButton=screen.getByRole('button',{name:/^Start Dateを変更/});
  const dueButton=screen.getByRole('button',{name:/^Due Dateを変更/});
  expect(startButton).toHaveTextContent(new RegExp('^'+startText.replaceAll('/','\\/')+'$'));
  expect(dueButton).toHaveTextContent(new RegExp('^'+dueText.replaceAll('/','\\/')+'$'));
  expect(startButton.closest('[data-task-date="start_at"]')).toHaveAttribute('data-filled',startFilled);
  expect(dueButton.closest('[data-task-date="end_at"]')).toHaveAttribute('data-filled',dueFilled);
  fireEvent.click(startButton);flush();
  const startInput=screen.getByLabelText('Start Date');
  const dueInput=screen.getByLabelText('Due Date');
  expect(startInput).toHaveAttribute('placeholder','Start Date');
  expect(dueInput).toHaveAttribute('placeholder','Due Date');
  expect(startInput).toHaveValue(startFilled==='yes'?startText:'');
  expect(dueInput).toHaveValue(dueFilled==='yes'?dueText:'');
});

test('SingleDateFieldはYYYY/MM/DDで表示し、カレンダー選択・入力・解除・Escを即時反映する',async()=>{
  const changes:string[]=[];
  render(()=>{
    const [value,setValue]=createSignal('2026-12-15');
    return <SingleDateField label="Start Date" value={value()} onChange={next=>{changes.push(next);setValue(next);}}/>;
  });
  expect(screen.getByRole('button',{name:'Start Dateを変更 2026/12/15'})).toHaveTextContent('2026/12/15');
  click('Start Dateを変更 2026/12/15');
  await waitFor(()=>expect(screen.getByLabelText('Start Date')).toHaveFocus());
  expect(screen.getByLabelText('Start Date')).toHaveValue('2026/12/15');
  click(/^2026-12-18 /);
  expect(changes).toEqual(['2026-12-18']);
  expect(screen.getByRole('button',{name:'Start Dateを変更 2026/12/18'})).toHaveTextContent('2026/12/18');

  click('Start Dateを変更 2026/12/18');
  enter('Start Date','2026/12/22');
  expect(changes).toEqual(['2026-12-18','2026-12-22']);
  expect(screen.getByRole('button',{name:'Start Dateを変更 2026/12/22'})).toHaveTextContent('2026/12/22');

  click('Start Dateを変更 2026/12/22');
  fireEvent.keyDown(screen.getByLabelText('Start Date'),{key:'Escape'});flush();
  expect(screen.queryByRole('group',{name:'Start Dateを選択'})).toBeNull();

  click('Start Dateを解除');
  expect(changes).toEqual(['2026-12-18','2026-12-22','']);
  expect(screen.getByRole('button',{name:'Start Dateを変更 未設定'})).toHaveTextContent('Start Date');
});

test('recurrenceLabelは月〜日順のラベルと間隔を整形する',()=>{
  expect(recurrenceLabel(undefined,false)).toBe('なし');
  expect(recurrenceLabel(undefined,true)).toBe('設定あり');
  expect(recurrenceLabel('FREQ=DAILY',true)).toBe('毎日');
  expect(recurrenceLabel('FREQ=WEEKLY;BYDAY=WE,MO',true)).toBe('毎週 月・水');
  expect(recurrenceLabel('FREQ=WEEKLY;INTERVAL=2;BYDAY=TH,TU',true)).toBe('2週ごと 火・木');
  expect(recurrenceLabel('FREQ=MONTHLY',true)).toBe('毎月');
  expect(recurrenceLabel('FREQ=MONTHLY;BYDAY=MO;BYSETPOS=-1',true)).toBe('カスタム');
});

test('繰り返し画面では左列のみ入れ替わり、カレンダーのプレビュー印と凡例が設定変更に追従する',async()=>{
  vi.useFakeTimers({toFake:['Date']});
  vi.setSystemTime(new Date(2026,11,10,12,0));
  try {
    const {writes}=mount({...task,all_day:true,start_at:'2026-12-15',end_at:'2026-12-15'});
    click(/^Start Dateを変更/);
    expect(screen.getByRole('button',{name:'適用'})).toBeVisible();
    click('繰り返しを設定');
    await screen.findByLabelText('繰り返し頻度');
    // Top inputs and MonthCalendar remain visible; bottom apply bar is hidden
    expect(screen.getByLabelText('Start Date')).toBeVisible();
    expect(screen.getByLabelText('Due Date')).toBeVisible();
    expect(screen.queryByRole('button',{name:'適用'})).toBeNull();
    expect(screen.getByText('次回作成日')).toBeVisible();
    expect(screen.getByText('以降の予定')).toBeVisible();
    // Weekly default from 2026-12-15 (Tue): next is 2026-12-22, later is 2026-12-29
    expect(screen.getByRole('button',{name:/^2026-12-22 .*次回作成日/})).toHaveAttribute('data-mark','next');
    expect(screen.getByRole('button',{name:/^2026-12-29 .*以降の予定/})).toHaveAttribute('data-mark','later');
    // Selecting Friday updates preview immediately without saving
    click('金');
    expect(screen.getByRole('button',{name:/^2026-12-18 .*次回作成日/})).toHaveAttribute('data-mark','next');
    expect(screen.getByRole('button',{name:/^2026-12-25 .*以降の予定/})).toHaveAttribute('data-mark','later');
    expect(writes).toHaveLength(0);
  } finally {
    vi.useRealTimers();
  }
});

test('日時ピッカーが開いている間にTaskRepeatButtonを押すと閉じずに繰り返し列へ切り替える',async()=>{
  const {writes}=mount();
  click(/^Start Dateを変更/);
  expect(screen.getByRole('button',{name:'適用'})).toBeVisible();
  const trigger=screen.getByRole('button',{name:'系列の繰り返しを変更 なし'});
  fireEvent.pointerDown(trigger);
  fireEvent.click(trigger);flush();
  await screen.findByLabelText('繰り返し頻度');
  expect(screen.queryByRole('button',{name:'適用'})).toBeNull();
  expect(writes).toHaveLength(0);
});

test('日程保存後に繰り返しPUTが失敗しても再試行ではPUTのみを送る',async()=>{
  useDecemberCalendar();
  const writes:Array<{url:string;method:string;body:unknown}>=[];
  const reload=vi.fn();
  let updatedAt=task.updated_at;
  let putAttempts=0;
  const fetcher=vi.fn<typeof fetch>(async(url,init)=>{
    const u=String(url);
    const method=init?.method??'GET';
    if(method==='GET' && u.endsWith('/recurrence')) return Response.json(null);
    if(method==='GET') return Response.json({...task,start_at:null,end_at:null,all_day:true,updated_at:updatedAt,occurrences:[],recurrence_rule:null});
    const body=init?.body?JSON.parse(String(init.body)):undefined;
    writes.push({url:u,method,body});
    if(u.includes('/api/tasks/operations')){
      updatedAt='2026-12-01T12:35:00Z';
      const opId=u.split('/').at(-1);
      return Response.json({operation_id:opId,committed:true,action:(body as Record<string,unknown>)?.action??'update',result:{id:'t'},updated_at:updatedAt});
    }
    putAttempts+=1;
    if(putAttempts===1){
      return new Response(JSON.stringify({detail:'temporary error'}),{status:500,headers:{'Content-Type':'application/json'}});
    }
    return Response.json({task_id:task.id,rrule:(body as Record<string,unknown>).rrule,updated_at:'r1'});
  });
  vi.stubGlobal('fetch',fetcher);
  const ctx=workspace();
  const [target,setTarget]=createSignal<DateTarget>();
  const editing=useDateEditor();
  const noDateTask={...task,start_at:null,end_at:null,all_day:true};
  render(()=><>
    <TaskDatePair editing={editing} task={noDateTask} disabled={false} active={target()} open={setTarget}
      repeat={{rule:null}}/>
    <Show when={target()} keyed>{active=>
      <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={reload}/>
    }</Show>
  </>);
  click('系列の繰り返しを変更 なし');
  await screen.findByLabelText('繰り返し頻度');
  click(/^2026-12-18 /);
  click('保存');
  expect(await screen.findByRole('alert')).toHaveTextContent('日程は保存しました。繰り返しは保存できませんでした。');
  expect(writes.map(w=>w.method+':'+w.url.replace(/\/operations\/[^/]+$/,'/operations'))).toEqual([
    'PUT:/api/tasks/operations',
    'PUT:/api/tasks/t/recurrence',
  ]);
  click('保存');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes.map(w=>w.method+':'+w.url.replace(/\/operations\/[^/]+$/,'/operations'))).toEqual([
    'PUT:/api/tasks/operations',
    'PUT:/api/tasks/t/recurrence',
    'PUT:/api/tasks/t/recurrence',
  ]);
});

test('既存の繰り返しタスクで繰り返し画面から期限を変更すると自動送信せず変更範囲を出して両方保存する',async()=>{
  const rule={rrule:'FREQ=WEEKLY',task_id:'t',updated_at:'v1'};
  const occ:Occurrence={
    id:'occ-1',task_id:'t',title:task.title,project_id:'p',project_name:'案件',
    start_at:'2026-12-15T13:15:07',end_at:'2026-12-16T17:20:08',all_day:false,
    original_start_at:'2026-12-15T13:15:07',status:'open',source_kind:'recurrence',is_generated:false,
  };
  const writes:unknown[]=[];
  const reload=vi.fn();
  const fetcher=vi.fn<typeof fetch>(async(url,init)=>{
    const u=String(url);
    if(!init?.body && u.endsWith('/recurrence')) return Response.json(rule);
    if(!init?.body) return Response.json({...task,recurrence:{},recurrence_rule:rule,occurrences:[occ]});
    const data=JSON.parse(String(init.body));
    writes.push(data);
    if(u.endsWith('/recurrence')) return Response.json({...data,task_id:task.id});
    return Response.json({ok:true});
  });
  vi.stubGlobal('fetch',fetcher);
  const ctx=workspace();
  const [target,setTarget]=createSignal<DateTarget>();
  const editing=useDateEditor();
  render(()=><>
    <TaskDatePair editing={editing} task={{...task,recurrence:{}}} occurrence={occ} disabled={false}
      active={target()} open={setTarget} repeat={{rule}}/>
    <Show when={target()} keyed>{active=>
      <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={reload}/>
    }</Show>
  </>);
  click('系列の繰り返しを変更 毎週');
  await screen.findByLabelText('繰り返し頻度');
  // Focus 期限 and pick 2026-12-18: should NOT auto-close or submit
  fireEvent.focus(screen.getByLabelText('Due Date'));flush();
  click(/^2026-12-18 /);
  expect(screen.getByLabelText('繰り返し頻度')).toBeVisible();
  expect(writes).toHaveLength(0);
  // Schedule scope selector appears
  expect(screen.getByRole('button',{name:'日程の変更範囲'})).toBeVisible();
  select('日程の変更範囲','この回と以降の予定');
  click('保存');
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toHaveLength(2);
  expect(writes[0]).toMatchObject({end_at:'2026-12-18T17:20',mode:'future',original_start_at:occ.original_start_at});
  expect(writes[1]).toMatchObject({rrule:'FREQ=WEEKLY'});
});

test('サーバー側で繰り返し規則が更新されていた場合は保存を止めて競合エラーを出す',async()=>{
  const rule={rrule:'FREQ=WEEKLY',task_id:'t',updated_at:'v1'};
  const writes:unknown[]=[];
  const fetcher=vi.fn<typeof fetch>(async(url,init)=>{
    const u=String(url);
    const method=init?.method??'GET';
    if(method==='GET' && u.endsWith('/recurrence')) return Response.json(rule);
    if(method==='GET') return Response.json({...task,occurrences:[],recurrence_rule:{...rule,updated_at:'v2'}});
    writes.push(init?.body?JSON.parse(String(init.body)):undefined);
    return Response.json({task_id:task.id,rrule:'FREQ=DAILY',updated_at:'v3'});
  });
  vi.stubGlobal('fetch',fetcher);
  const ctx=workspace();
  const [target,setTarget]=createSignal<DateTarget>();
  const editing=useDateEditor();
  render(()=><>
    <TaskDatePair editing={editing} task={{...task,recurrence:{}}} disabled={false} active={target()} open={setTarget}
      repeat={{rule}}/>
    <Show when={target()} keyed>{active=>
      <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={()=>{}}/>
    }</Show>
  </>);
  click('系列の繰り返しを変更 毎週');
  await screen.findByLabelText('繰り返し頻度');
  select('繰り返し頻度','毎日');
  click('保存');
  expect(await screen.findByRole('alert')).toHaveTextContent('繰り返し設定が更新されました');
  expect(writes).toHaveLength(0);
});

test('繰り返し画面で開始日を選んで期限欄に移っても開始日の選択塗りが残り、別の期限日も識別できる',async()=>{
  useDecemberCalendar();
  mount({...task,start_at:null,end_at:null,all_day:true});
  click('系列の繰り返しを変更 なし');
  await screen.findByLabelText('繰り返し頻度');
  fireEvent.focus(screen.getByLabelText('Start Date'));flush();
  click(/^2026-12-14 /);
  expect(screen.getByLabelText('Due Date')).toHaveFocus();
  expect(screen.getByRole('button',{name:/^2026-12-14 /})).toHaveAttribute('aria-pressed','true');
  click(/^2026-12-16 /);
  expect(screen.getByRole('button',{name:/^2026-12-14 /})).toHaveAttribute('aria-pressed','true');
  expect(screen.getByRole('button',{name:/^2026-12-16 /})).toHaveAttribute('data-due','yes');
});

test('一覧行などoccurrencesを持たない繰り返しタスクでは詳細取得完了まで印を出さず、取得後に実予定を反映する',async()=>{
  vi.useFakeTimers({toFake:['Date']});
  vi.setSystemTime(new Date(2026,11,10,12,0));
  try {
    const rule={rrule:'FREQ=WEEKLY',task_id:'t',updated_at:'v1'};
    let resolveDetail!:(value:Response)=>void;
    const detailPromise=new Promise<Response>(resolve=>{resolveDetail=resolve;});
    const fetcher=vi.fn<typeof fetch>(async(url,init)=>{
      const u=String(url);
      if(!init?.body && u.endsWith('/recurrence')) return Response.json(rule);
      if(!init?.body && u.endsWith('/api/tasks/t')) return detailPromise;
      return Response.json({});
    });
    vi.stubGlobal('fetch',fetcher);
    const ctx=workspace();
    const [target,setTarget]=createSignal<DateTarget>();
    const editing=useDateEditor();
    const compactTask:Task={
      ...task,
      start_at:'2026-12-15',
      end_at:'2026-12-15',
      all_day:true,
      effective_start_at:'2026-12-15',
      effective_end_at:'2026-12-15',
      effective_all_day:true,
      recurrence:{current_occurrence_start_at:'2026-12-15',next_occurrence_at:'2026-12-22'},
    };
    render(()=><>
      <TaskDatePair editing={editing} task={compactTask} disabled={false} active={target()} open={setTarget} repeat={{rule}}/>
      <Show when={target()} keyed>{active=>
        <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={()=>{}}/>
      }</Show>
    </>);
    click('系列の繰り返しを変更 毎週');
    await screen.findByLabelText('繰り返し頻度');
    // 詳細取得前は誤った印を出さず、凡例に読み込み中を表示する
    expect(document.querySelectorAll('[data-mark]')).toHaveLength(0);
    expect(screen.getByText('予定を読み込み中…')).toBeVisible();
    expect(screen.queryByText('次回作成日')).toBeNull();
    // 2026-12-22 を 2026-12-24 に個別移動した詳細を返す
    const movedOcc:Occurrence={
      id:'occ-moved',task_id:'t',title:task.title,project_id:'p',project_name:'案件',
      start_at:'2026-12-24',end_at:'2026-12-24',all_day:true,
      original_start_at:'2026-12-22',status:'open',source_kind:'recurrence_override:2026-12-22',is_generated:false,
    };
    resolveDetail(Response.json({...compactTask,start_at:'2026-12-08',recurrence_rule:rule,occurrences:[movedOcc]}));
    await waitFor(()=>{
      expect(screen.getByRole('button',{name:/^2026-12-24 .*次回作成日/})).toHaveAttribute('data-mark','next');
    });
    expect(screen.queryByText('予定を読み込み中…')).toBeNull();
    expect(screen.getByText('次回作成日')).toBeVisible();
    expect(screen.getByRole('button',{name:/^2026-12-22 /})).not.toHaveAttribute('data-mark');
  } finally {
    vi.useRealTimers();
  }
});

test('回を直接開いていない繰り返しタスクでもずれた回のoriginal_start_atで日程変更プレビューを計算する',async()=>{
  vi.useFakeTimers({toFake:['Date']});
  vi.setSystemTime(new Date(2026,10,10,12,0));
  try {
    const rule={rrule:'FREQ=WEEKLY',task_id:'t',updated_at:'v1',skip_holiday:true,skip_mode:'shift_forward'};
    // 2026-11-16(月) 開始の毎週月曜。2026-11-23(勤労感謝の日)の回が 2026-11-24 にずれている（original_start_at='2026-11-23'）
    const activeOcc:Occurrence={
      id:'occ-shifted',task_id:'t',title:task.title,project_id:'p',project_name:'案件',
      start_at:'2026-11-24',end_at:'2026-11-24',all_day:true,
      original_start_at:'2026-11-23',status:'open',source_kind:'recurrence',is_generated:false,
    };
    const detailTask={
      ...task,
      start_at:'2026-11-16',end_at:'2026-11-16',all_day:true,
      effective_start_at:'2026-11-24',effective_end_at:'2026-11-24',effective_all_day:true,
      recurrence:{current_occurrence_start_at:'2026-11-24'},
      recurrence_rule:rule,
      occurrences:[activeOcc],
    } as unknown as TaskDetail;
    const fetcher=vi.fn<typeof fetch>(async(url)=>
      String(url).endsWith('/recurrence') ? Response.json(rule) : Response.json(detailTask));
    vi.stubGlobal('fetch',fetcher);
    const ctx=workspace();
    const [target,setTarget]=createSignal<DateTarget>();
    const editing=useDateEditor();
    render(()=><>
      <TaskDatePair editing={editing} task={detailTask} disabled={false} active={target()} open={setTarget} repeat={{rule}}/>
      <Show when={target()} keyed>{active=>
        <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={()=>{}}/>
      }</Show>
    </>);
    click('系列の繰り返しを変更 毎週');
    await screen.findByLabelText('繰り返し頻度');
    // 2026-11-24 を 2026-11-25 に単回変更 → 祝日シフト元の2026-11-23(=実2026-11-24)が置換され印が消え、2026-11-30が次回になる
    fireEvent.focus(screen.getByLabelText('Start Date'));flush();
    click(/^2026-11-25 /);
    expect(screen.getByRole('button',{name:/^2026-11-24 /})).not.toHaveAttribute('data-mark');
    expect(screen.getByRole('button',{name:/^2026-11-30 .*次回作成日/})).toHaveAttribute('data-mark','next');
  } finally {
    vi.useRealTimers();
  }
});

test('計算できないカスタム規則にUNTILが含まれていても未変更時は保存済みと一致させ実予定を表示する',async()=>{
  vi.useFakeTimers({toFake:['Date']});
  vi.setSystemTime(new Date(2026,11,10,12,0));
  try {
    const rule={
      rrule:'FREQ=MONTHLY;BYMONTH=1,12;UNTIL=20270301T120000Z',
      task_id:'t',updated_at:'v1',recur_forever:true,end_count:null,end_date:null,
    };
    const nextOcc:Occurrence={
      id:'occ-custom-1',task_id:'t',title:task.title,project_id:'p',project_name:'案件',
      start_at:'2026-12-25',end_at:'2026-12-25',all_day:true,
      original_start_at:'2026-12-25',status:'open',source_kind:'recurrence',is_generated:false,
    };
    const detailTask={
      ...task,
      start_at:'2026-12-15',end_at:'2026-12-15',all_day:true,
      recurrence:{current_occurrence_start_at:'2026-12-15'},
      recurrence_rule:rule,
      occurrences:[nextOcc],
    } as unknown as TaskDetail;
    const fetcher=vi.fn<typeof fetch>(async(url)=>
      String(url).endsWith('/recurrence') ? Response.json(rule) : Response.json(detailTask));
    vi.stubGlobal('fetch',fetcher);
    const ctx=workspace();
    const [target,setTarget]=createSignal<DateTarget>();
    const editing=useDateEditor();
    render(()=><>
      <TaskDatePair editing={editing} task={detailTask} disabled={false} active={target()} open={setTarget} repeat={{rule}}/>
      <Show when={target()} keyed>{active=>
        <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={()=>{}}/>
      }</Show>
    </>);
    click('系列の繰り返しを変更 カスタム');
    await screen.findByLabelText('繰り返し頻度');
    expect(screen.queryByText('この規則の予定日は、保存後に表示されます')).toBeNull();
    expect(screen.getByRole('button',{name:/^2026-12-25 .*次回作成日/})).toHaveAttribute('data-mark','next');
  } finally {
    vi.useRealTimers();
  }
});

test('曜日は押した順ではなく月〜日の順でRRULEに入り、未変更時は元の表記を保つ',async()=>{
  const first=mount({...task,all_day:true,start_at:'2026-12-15',end_at:'2026-12-15'});
  click('系列の繰り返しを変更 なし');
  await screen.findByLabelText('繰り返し頻度');
  click('日');
  click('水');
  click('月');
  click('保存');
  await waitFor(()=>expect(first.reload).toHaveBeenCalledOnce());
  expect(first.writes[0]).toMatchObject({rrule:'FREQ=WEEKLY;BYDAY=MO,WE,SU'});

  cleanup();
  const existingRule={rrule:'FREQ=WEEKLY;BYDAY=FR,MO',task_id:'t',updated_at:'v1'};
  const second=mount({...task,all_day:true,start_at:'2026-12-15',end_at:'2026-12-15',recurrence:{}},existingRule);
  click('系列の繰り返しを変更 毎週 月・金');
  await screen.findByLabelText('繰り返し頻度');
  click('保存');
  await waitFor(()=>expect(second.reload).toHaveBeenCalledOnce());
  expect(second.writes[0]).toMatchObject({rrule:'FREQ=WEEKLY;BYDAY=FR,MO'});
});

test('パネル内のチェック文字・見出し・余白や終了日カレンダーの操作で閉じずにチェックが切り替わる',async()=>{
  useDecemberCalendar();
  const {writes}=mount();
  // <dialog> 等のフォーカス可能な親要素を模す
  const host=document.createElement('div');
  host.tabIndex=-1;
  document.body.append(host);
  while(document.body.firstChild && document.body.firstChild!==host) host.append(document.body.firstChild);

  function pressNonFocusable(el:Element) {
    fireEvent.pointerDown(el);
    // ブラウザは非フォーカス要素の押下で最も近い focusable 祖先へフォーカスを移す
    const focusTarget=el.closest<HTMLElement>('[tabindex], button, input, select, textarea, a[href]');
    focusTarget?.focus();
    fireEvent.click(el);
    flush();
  }

  try {
    // 日時モード: 候補列の「終日」文字と余白・カレンダー余白を押しても閉じず保存もされない
    click(/^Start Dateを変更/);
    await waitFor(()=>expect(screen.getByLabelText('Start Date')).toHaveFocus());
    const allDayCheck=screen.getByLabelText('終日') as HTMLInputElement;
    expect(allDayCheck.checked).toBe(false);
    pressNonFocusable(screen.getByText('終日'));
    expect(screen.getByRole('group',{name:'日時を選択'})).toBeVisible();
    expect(allDayCheck.checked).toBe(true);
    expect(writes).toHaveLength(0);
    pressNonFocusable(screen.getByText('日'));
    expect(screen.getByRole('group',{name:'日時を選択'})).toBeVisible();
    expect(writes).toHaveLength(0);

    // 繰り返しモード: チェック文字・見出し「トリガー」・余白を押しても閉じずチェックが変わる
    click('繰り返しを設定');
    await screen.findByLabelText('繰り返し頻度');
    const holidayCheck=screen.getByLabelText('祝日をスキップ（土日は含まない）') as HTMLInputElement;
    expect(holidayCheck.checked).toBe(false);
    pressNonFocusable(screen.getByText('祝日をスキップ（土日は含まない）'));
    expect(screen.getByRole('group',{name:'繰り返しを選択'})).toBeVisible();
    expect(holidayCheck.checked).toBe(true);

    pressNonFocusable(screen.getByText('トリガー'));
    expect(screen.getByRole('group',{name:'繰り返しを選択'})).toBeVisible();

    const repeatPanel=screen.getByRole('group',{name:'繰り返しを選択'});
    pressNonFocusable(repeatPanel);
    expect(screen.getByRole('group',{name:'繰り返しを選択'})).toBeVisible();

    // 「永続的に繰り返す」を文字クリックで外し、終了日のカレンダーで余白押し→日付選択しても外側が閉じない
    const foreverCheck=screen.getByLabelText('永続的に繰り返す') as HTMLInputElement;
    expect(foreverCheck.checked).toBe(true);
    pressNonFocusable(screen.getByText('永続的に繰り返す'));
    expect(foreverCheck.checked).toBe(false);
    click(/^終了日を変更/);
    const untilPanel=screen.getByRole('group',{name:'終了日を選択'});
    expect(untilPanel).toBeVisible();
    const untilSunday=Array.from(untilPanel.querySelectorAll('span')).find(s=>s.textContent==='日')!;
    pressNonFocusable(untilSunday);
    expect(screen.getByRole('group',{name:'終了日を選択'})).toBeVisible();
    expect(screen.getByRole('group',{name:'繰り返しを選択'})).toBeVisible();
    fireEvent.click(untilPanel.querySelector('[data-day="2026-12-25"]')!);
    flush();
    expect(screen.queryByRole('group',{name:'終了日を選択'})).toBeNull();
    expect(screen.getByRole('group',{name:'繰り返しを選択'})).toBeVisible();
    expect(screen.getByRole('button',{name:'終了日を変更 2026/12/25'})).toBeVisible();

    // パネル外を押したら閉じる
    fireEvent.pointerDown(host);
    flush();
    expect(screen.queryByRole('group',{name:'繰り返しを選択'})).toBeNull();
  } finally {
    host.remove();
  }
});

test('繰り返しタスクのピッカーを開いた時点で詳細を読み始め、繰り返し画面へ切り替えた時に印が出る',async()=>{
  vi.useFakeTimers({toFake:['Date']});
  vi.setSystemTime(new Date(2026,11,28,12,0));
  try {
    const rule={rrule:'FREQ=WEEKLY;BYDAY=MO,WE',task_id:'t',updated_at:'v1'};
    const detailCalls:string[]=[];
    const compactTask:Task={
      ...task,
      start_at:'2026-12-28',
      end_at:'2026-12-28',
      all_day:true,
      effective_start_at:'2026-12-28',
      effective_end_at:'2026-12-28',
      effective_all_day:true,
      recurrence:{current_occurrence_start_at:'2026-12-28'},
    };
    const nextOcc:Occurrence={
      id:'occ-next',task_id:'t',title:task.title,project_id:'p',project_name:'案件',
      start_at:'2026-12-30',end_at:'2026-12-30',all_day:true,
      original_start_at:'2026-12-30',status:'open',source_kind:'recurrence',is_generated:true,
    };
    const fetcher=vi.fn<typeof fetch>(async(url)=>{
      const u=String(url);
      if(u.endsWith('/recurrence')) return Response.json(rule);
      if(u.endsWith('/api/tasks/t')) {
        detailCalls.push(u);
        return Response.json({...compactTask,recurrence_rule:rule,occurrences:[nextOcc]});
      }
      return Response.json({});
    });
    vi.stubGlobal('fetch',fetcher);
    const ctx=workspace();
    const [target,setTarget]=createSignal<DateTarget>();
    const editing=useDateEditor();
    render(()=><>
      <TaskDatePair editing={editing} task={compactTask} disabled={false} active={target()} open={setTarget}/>
      <Show when={target()} keyed>{active=>
        <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={()=>{}}/>
      }</Show>
    </>);
    // 日付ピッカー（日時モード）を開いた時点で /api/tasks/t が読み始められる
    click(/^Start Dateを変更/);
    await waitFor(()=>expect(detailCalls).toHaveLength(1));
    const repeatSwitch=await screen.findByRole('button',{name:'毎週 月・水'});
    fireEvent.click(repeatSwitch);
    flush();
    await screen.findByLabelText('繰り返し頻度');
    // すでに取得済みなので再取得せず即座に印が出る
    expect(detailCalls).toHaveLength(1);
    expect(screen.getByRole('button',{name:/^2026-12-30 .*次回作成日/})).toHaveAttribute('data-mark','next');
  } finally {
    vi.useRealTimers();
  }
});

test('一覧行の詳細取得に失敗した時は黙らず失敗の案内と再試行を出し、再試行成功で印を表示する',async()=>{
  vi.useFakeTimers({toFake:['Date']});
  vi.setSystemTime(new Date(2026,11,28,12,0));
  try {
    const rule={rrule:'FREQ=WEEKLY;BYDAY=MO,WE',task_id:'t',updated_at:'v1'};
    const compactTask:Task={
      ...task,
      start_at:'2026-12-28',
      end_at:'2026-12-28',
      all_day:true,
      effective_start_at:'2026-12-28',
      effective_end_at:'2026-12-28',
      effective_all_day:true,
      recurrence:{current_occurrence_start_at:'2026-12-28'},
    };
    const nextOcc:Occurrence={
      id:'occ-next',task_id:'t',title:task.title,project_id:'p',project_name:'案件',
      start_at:'2026-12-30',end_at:'2026-12-30',all_day:true,
      original_start_at:'2026-12-30',status:'open',source_kind:'recurrence',is_generated:true,
    };
    let attempt=0;
    let resolveRetry!:(value:Response)=>void;
    const retryPromise=new Promise<Response>(resolve=>{resolveRetry=resolve;});
    const fetcher=vi.fn<typeof fetch>(async(url)=>{
      const u=String(url);
      if(u.endsWith('/recurrence')) return Response.json(rule);
      if(u.endsWith('/api/tasks/t')) {
        attempt+=1;
        if(attempt===1) return Response.json({detail:'temporary error'},{status:500});
        return retryPromise;
      }
      return Response.json({});
    });
    vi.stubGlobal('fetch',fetcher);
    const ctx=workspace();
    const [target,setTarget]=createSignal<DateTarget>();
    const editing=useDateEditor();
    render(()=><>
      <TaskDatePair editing={editing} task={compactTask} disabled={false} active={target()} open={setTarget} repeat={{rule}}/>
      <Show when={target()} keyed>{active=>
        <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={()=>{}}/>
      }</Show>
    </>);
    click('系列の繰り返しを変更 毎週 月・水');
    await screen.findByLabelText('繰り返し頻度');
    const alert=await screen.findByRole('alert');
    expect(alert).toHaveTextContent('予定を読み込めませんでした');
    expect(screen.queryByText('予定を読み込み中…')).toBeNull();
    expect(document.querySelectorAll('[data-mark]')).toHaveLength(0);

    // 再試行で読み込み中になり、完了後に印が出る
    click('再試行');
    expect(screen.getByText('予定を読み込み中…')).toBeVisible();
    resolveRetry(Response.json({...compactTask,recurrence_rule:rule,occurrences:[nextOcc]}));
    await waitFor(()=>{
      expect(screen.getByRole('button',{name:/^2026-12-30 .*次回作成日/})).toHaveAttribute('data-mark','next');
    });
    expect(screen.queryByText('予定を読み込めませんでした')).toBeNull();
    expect(screen.getByText('次回作成日')).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

test('繰り返し規則の取得中と取得失敗時も凡例に状態を表示し空の予定に見せない',async()=>{
  const detailTask={
    ...task,
    start_at:'2026-12-28',
    end_at:'2026-12-28',
    all_day:true,
    recurrence:{current_occurrence_start_at:'2026-12-28'},
    occurrences:[],
  } as unknown as TaskDetail;
  let resolveRule!:(value:Response)=>void;
  const rulePromise=new Promise<Response>(resolve=>{resolveRule=resolve;});
  const fetcher=vi.fn<typeof fetch>(async(url)=>{
    if(String(url).endsWith('/recurrence')) return rulePromise;
    return Response.json(detailTask);
  });
  vi.stubGlobal('fetch',fetcher);
  const ctx=workspace();
  const [target,setTarget]=createSignal<DateTarget>();
  const editing=useDateEditor();
  render(()=><>
    <TaskDatePair editing={editing} task={detailTask} disabled={false} active={target()} open={setTarget} repeat/>
    <Show when={target()} keyed>{active=>
      <TaskDatePicker editing={editing} ctx={ctx} target={active} close={()=>setTarget()} reload={()=>{}}/>
    }</Show>
  </>);
  click(/^系列の繰り返しを変更/);
  expect(screen.getByText('予定を読み込み中…')).toBeVisible();
  expect(screen.queryByText('次回作成日')).toBeNull();
  resolveRule(Response.json({detail:'rule load error'},{status:500}));
  await waitFor(()=>{
    expect(screen.getByText('予定を読み込めませんでした')).toBeVisible();
  });
  expect(screen.queryByText('次回作成日')).toBeNull();
});

const recurringOcc:Occurrence={
  id:'occ-outside',task_id:'t',title:task.title,project_id:'p',project_name:'案件',
  start_at:'2026-12-20T09:00:00',end_at:'2026-12-20T10:00:00',all_day:false,
  original_start_at:'2026-12-19T09:00:00',status:'open',source_kind:'recurrence',is_generated:false,
};

test('繰り返しの回で日付を変えて外を押すと mode=single と元の original_start_at で1回だけ送られる',async()=>{
  const {writes,reload,fetcher}=mount({...task,recurrence:{}},null,recurringOcc);
  click(/^Due Dateを変更 2026\/12\/20 10:00/);
  fireEvent.input(screen.getByLabelText('Due Date'),{target:{value:'2026/12/20 11:30'}});flush();
  fireEvent.pointerDown(document.body);flush();
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(fetcher.mock.calls.filter(([,init])=>init?.method==='PATCH')).toHaveLength(1);
  expect(writes).toEqual([{
    start_at:recurringOcc.start_at,end_at:'2026-12-20T11:30',all_day:false,
    mode:'single',original_start_at:recurringOcc.original_start_at,
  }]);
});

test('繰り返しの回で「この回と以降の予定」を選んでから外を押すと mode=future で送られる',async()=>{
  const {writes,reload}=mount({...task,recurrence:{}},null,recurringOcc);
  click(/^Due Dateを変更 2026\/12\/20 10:00/);
  fireEvent.input(screen.getByLabelText('Due Date'),{target:{value:'2026/12/20 11:30'}});flush();
  select('日程の変更範囲','この回と以降の予定');
  expect(writes).toHaveLength(0);
  fireEvent.pointerDown(document.body);flush();
  await waitFor(()=>expect(reload).toHaveBeenCalledOnce());
  expect(writes).toEqual([{
    start_at:recurringOcc.start_at,end_at:'2026-12-20T11:30',all_day:false,
    mode:'future',original_start_at:recurringOcc.original_start_at,
  }]);
});

test('繰り返しの回で範囲の候補を開いて選んでも途中で送られない',()=>{
  const {writes}=mount({...task,recurrence:{}},null,recurringOcc);
  click(/^Due Dateを変更 2026\/12\/20 10:00/);
  fireEvent.input(screen.getByLabelText('Due Date'),{target:{value:'2026/12/20 11:30'}});flush();
  const trigger=screen.getByRole('button',{name:'日程の変更範囲'});
  fireEvent.pointerDown(trigger);
  fireEvent.click(trigger);flush();
  const option=screen.getByRole('option',{name:'この回と以降の予定'});
  expect(writes).toHaveLength(0);
  fireEvent.pointerDown(option);
  fireEvent.click(option);flush();
  expect(writes).toHaveLength(0);
  expect(screen.getByRole('group',{name:'日時を選択'})).toBeVisible();
});

test('繰り返しの回で変更なしで外を押すと送られず閉じる',()=>{
  const {writes}=mount({...task,recurrence:{}},null,recurringOcc);
  click(/^Due Dateを変更 2026\/12\/20 10:00/);
  fireEvent.pointerDown(document.body);flush();
  expect(screen.queryByRole('group',{name:'日時を選択'})).toBeNull();
  expect(writes).toHaveLength(0);
});

test('繰り返しの回で日付を変えてEscを押すと送られず閉じる',()=>{
  const {writes}=mount({...task,recurrence:{}},null,recurringOcc);
  click(/^Due Dateを変更 2026\/12\/20 10:00/);
  fireEvent.input(screen.getByLabelText('Due Date'),{target:{value:'2026/12/20 11:30'}});flush();
  fireEvent.keyDown(screen.getByLabelText('Due Date'),{key:'Escape'});flush();
  expect(screen.queryByRole('group',{name:'日時を選択'})).toBeNull();
  expect(writes).toHaveLength(0);
});

