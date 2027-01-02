import { createMemo, createSignal, onSettled, Show, untrack } from 'solid-js';
import { useFeedback, type Feedback } from '../../shell/copyFeedback';
import { Icon } from '../../Icon';
import { FetchState } from './Controls';
import { useCommand, useLoad, pageSize, taskOperation, taskPage, taskUrl, taskCountsUrl, sameTasks, type TaskCounts, type TaskPage, schedulePage } from './data';
import { defaultTaskProject, pathId, type Space, type Task, type TaskDetail, type TaskDraft, type Workspace } from './model';
import { emptyRules, matchesRules, serverFilter } from './FilterRules';
import { emptyFilter, TaskFilters } from './TaskActions';
import { useListActions } from './listActions';
import { ColumnSettings, TaskSidebar, useLayout } from './TaskLayout';
import { TaskRows } from './TaskRows';
import { TaskCreateWindow } from './TaskCreate';
import { TaskWindow } from './TaskDetail';
import ScheduleView from './ScheduleView';
import s from './tasks.module.css';

export function createListFilters() {
  const [text,setText] = createSignal('');
  const [mine,setMine] = createSignal(false);
  const [filter,setFilter] = createSignal(emptyFilter);
  const [rules,setRules] = createSignal(emptyRules);
  return {text,setText,mine,setMine,filter,setFilter,rules,setRules};
}

export function Tasks(props: {ctx: Workspace; projectsReady?: boolean; filters?: ReturnType<typeof createListFilters>}) {
  const scope = () => props.ctx.route.sub ?? '';
  const spaces = useLoad<{spaces:Space[]}>(() => '/api/spaces');
  const {text,setText,mine,setMine,filter,setFilter,rules,setRules} = untrack(() => props.filters) ?? createListFilters();
  const [query, setQuery] = createSignal(untrack(text).trim());
  // A new project must start at its own first page, including switches
  // from the global header and history traversal.
  const [page, setPage] = createSignal(() => { scope(); return 0; });
  const ready = () => props.projectsReady !== false;
  const layout = useLayout(() => props.ctx.user, scope, ready);
  const schedule = () => layout.prefs().viewMode === 'schedule';
  const [sidebar,setSidebar] = createSignal(() => { scope(); return false; });
  let canCloseSchedule: (() => boolean) | undefined;
  let sidebarToggle!: HTMLButtonElement;
  function closeSidebar() {
    if (sidebar()) {
      setSidebar(false);
      sidebarToggle.focus({preventScroll:true});
    }
  }
  let searchTimer:number|undefined;
  let composing = false;
  function search(value:string, immediate=false) {
    clearTimeout(searchTimer);
    setText(value);
    const apply = () => {
      if (query()!==value.trim() && canCloseSchedule && !canCloseSchedule()) {
        setText(query());
        return;
      }
      setQuery(value.trim());
      setPage(0);
    };
    if (immediate || !value) apply();
    else searchTimer = window.setTimeout(apply,160);
  }
  function selectProject(value:string) {
    setPage(0);
    closeSidebar();
    props.ctx.navigate('tasks',undefined,value || undefined);
  }
  const [scheduleTarget,setScheduleTarget] = createSignal('');
  function openSchedule(taskId:string) {
    setScheduleTarget(taskId);
    open(taskId);
  }
  const actions = useListActions(() => props.ctx, reload, openSchedule);
  const [draft, setDraft] = createSignal<TaskDraft>();
  const [undo, setUndo] = createSignal<{id: string; batch: string}>();
  const [notice, setNotice] = createSignal<Feedback>();
  const submit = useCommand(() => props.ctx);
  useFeedback(notice);
  useFeedback(() => submit.error() && {text:submit.error(),alert:true});
  const restore = taskOperation();
  const assignee = () => mine() ? props.ctx.user?.id ?? '' : '';
  const filterPlan = createMemo(() => serverFilter(rules()));
  const counts = useLoad<TaskCounts>(() => ready() && props.ctx.user?.id
    ? taskCountsUrl(query(), assignee(), filter(), rules()) : '');
  function reloadList() {
    list.reload();
    counts.reload();
  }
  const list = useLoad(() => {
    const wide = schedule() || filterPlan().clientOnly;
    const url = taskUrl(scope(), query(), assignee(), wide ? 0 : page(), filter(), rules()) + '&filter_fields=true';
    return wide ? url + (schedule() ? '#schedule' : '#filter') : url;
  }, (url,signal) => url.includes('#') ? schedulePage(url,signal) : taskPage(url,signal));
  // A refresh leaves the rows it did not change alone, so they are not drawn again.
  const received = createMemo<TaskPage | undefined>(previous => {
    const data = list.data();
    return data && {...data,tasks:sameTasks(previous?.tasks,data.tasks)};
  });
  const current = createMemo(() => {
    if (!ready()) return;
    const data = received();
    if (!data || !filterPlan().clientOnly) return data;
    const conditions = rules();
    const items = data.tasks.filter(task => matchesRules(task,conditions));
    if (schedule()) return {tasks:items,more:false};
    const start = page()*pageSize;
    return {tasks:items.slice(start,start + pageSize),more:items.length > start + pageSize};
  });
  const id = () => props.ctx.route.id;
  const detail = useLoad<TaskDetail>(() => id() ? '/api/tasks/' + pathId(id() ?? '') + '?projection=panel' : '');
  const createProject = createMemo(() => defaultTaskProject(props.ctx,scope()));
  function open(taskId?: string) {
    if (!taskId) setScheduleTarget('');
    props.ctx.navigate('tasks', taskId, scope() || undefined);
  }
  function reload() {
    reloadList();
    detail.reload();
  }
  let filters!: HTMLDivElement;
  let searchField!: HTMLInputElement;
  function filterTag(name:string) {
    searchField.value = name;
    search(name,true);
    searchField.focus();
    searchField.select();
  }
  function closeMenus(event:Event) {
    if (!filters?.isConnected) return;
    for (const menu of filters.querySelectorAll('details[open]')) {
      const escape = event instanceof KeyboardEvent && event.key === 'Escape';
      if (escape && menu.querySelector('[aria-expanded="true"], [data-combo-popup][data-open="yes"]')) continue;
      if (escape || event.target instanceof Node && !menu.contains(event.target)) {
        const restore = escape && menu.contains(document.activeElement);
        menu.removeAttribute('open');
        if (restore) menu.querySelector('summary')?.focus({preventScroll:true});
      }
    }
  }
  onSettled(() => {
    const shortcut = (event:KeyboardEvent) => {
      if (!filters?.isConnected) return;
      if (event.key === 'Escape' && !event.defaultPrevented && !(event.isComposing || event.keyCode === 229) && !document.querySelector('dialog[open]')) {
        closeSidebar();
        closeMenus(event);
      }
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || document.querySelector('dialog[open]')) return;
      const primary = event.ctrlKey || event.metaKey;
      if (event.altKey || event.shiftKey) return;
      if ((primary && event.key.toLowerCase() === 'f') || (!primary && event.key === 'F3')) {
        const field = filters.querySelector<HTMLInputElement>('input[type="search"]');
        if (!field || (event.target instanceof Element && event.target !== field &&
          event.target.closest('input,select,textarea,[contenteditable]'))) return;
        event.preventDefault();
        field.focus();
        field.select();
      } else if (primary && event.key.toLowerCase() === 'z' && !event.repeat &&
          !(event.target instanceof Element && event.target.closest('input,select,textarea,[contenteditable]'))) {
        if (actions.undoCount() && !actions.locked()) { event.preventDefault(); actions.undo(); }
        else if (undo() && !submit.busy()) { event.preventDefault(); undoDelete(); }
      }
    };
    window.addEventListener('pointerdown',closeMenus);
    window.addEventListener('keydown',shortcut);
    window.addEventListener('aoitalk-task-created', reloadList);
    window.addEventListener('aoitalk-timer-updated',reloadList);
    return () => {
      clearTimeout(searchTimer);
      window.removeEventListener('pointerdown',closeMenus);
      window.removeEventListener('keydown',shortcut);
      window.removeEventListener('aoitalk-task-created', reloadList);
      window.removeEventListener('aoitalk-timer-updated',reloadList);
    };
  });
  function saved(taskId: string) {
    setDraft();
    setNotice({text:'タスクを作成しました。',actions:[{label:'開く',run:() => open(taskId)}]});
    reloadList();
    if (id()) detail.reload();
  }
  function deleted(task: Task, batch?: string) {
    setUndo(batch ? { id: task.id, batch } : undefined);
    setNotice({text:'「' + task.title + '」を削除しました。',...(batch && {actions:[{label:'元に戻す（Ctrl＋Z）',run:undoDelete}]})});
    open();
    setPage(0);
    reloadList();
  }
  function undoDelete() {
    const item = undo();
    if (!item) return;
    void submit.createRequest(() => restore({ action: 'restore', task_id: item.id, deletion_batch_id: item.batch }), () => {
      setNotice({text:'タスクを復元しました。'});
      setUndo();
      reloadList();
      open(item.id);
    });
  }
  // Mount the empty surface during I/O. Keep each project-dependent area
  // behind the same permission boundary without rebuilding the entire stage.
  return <div class={s.taskStage} data-sidebar={sidebar() ? 'yes' : 'no'}>
    <Show when={ready()}><TaskSidebar ctx={props.ctx} spaces={spaces} scope={scope()} select={selectProject} counts={counts}/></Show>
    <Show when={sidebar()}><button class={s.sidebarScrim} aria-label="プロジェクトの一覧を閉じる" onClick={closeSidebar}/></Show>
    <div class={s.taskSurface} data-table-min={layout.minimum()}>
      <Show when={ready()}><div class={s.listTools} ref={filters}>
        <button ref={sidebarToggle} class={s.sidebarToggle} aria-expanded={sidebar() ? 'true' : 'false'}
          aria-label="プロジェクトの一覧" title="プロジェクトの一覧" onClick={() => {
            if (sidebar()) return closeSidebar();
            setSidebar(true);
            onSettled(() => filters.closest('div[data-sidebar]')?.querySelector<HTMLButtonElement>('aside button')?.focus());
          }}><Icon name="panel"/></button>
        <form role="search" onSubmit={event => {
          event.preventDefault();
          if (!composing) search(String(new FormData(event.currentTarget).get('q') || ''),true);
        }}>
          <Icon name="search"/>
          <input ref={searchField} type="search" name="q" maxlength={200} value={text()} placeholder="タスクを検索" aria-label="タスク・タグ・プロジェクトを検索"
            onCompositionStart={() => { composing=true; clearTimeout(searchTimer); }}
            onCompositionEnd={e => { composing=false; search(e.currentTarget.value); }}
            onInput={e => { if (!composing) search(e.currentTarget.value); }}/>
        </form>
        <TaskFilters ctx={props.ctx} spaces={spaces.data()?.spaces} conditions={rules()} value={filter()} apply={(value,conditions) => { if (canCloseSchedule && !canCloseSchedule()) return; setFilter(value); setRules(conditions); setPage(0); }} mine={mine()}
          setMine={value => {if (canCloseSchedule && !canCloseSchedule()) return; setMine(value); setPage(0);}}/>
        <Show when={!schedule()}><ColumnSettings layout={layout}/></Show>
        <button class={s.schedule} aria-pressed={schedule() ? 'true' : 'false'} title={schedule() ? '工程表を閉じる' : '工程表で見る'}
          onClick={() => { if (!canCloseSchedule || canCloseSchedule()) layout.switchTo(schedule() ? 'list' : 'schedule'); }}>工程表</button>

        <button class="primary" aria-label="タスクを作成" title="タスクを作成（Alt＋T）"
          disabled={!props.ctx.online || !createProject() || actions.locked()}
          onClick={() => setDraft({projectId:createProject()?.id ?? ''})}><Icon name="add"/>タスクを作成</button>
      </div></Show>
      <Show when={ready() && layout.problem()}><div class={s.notice} role="alert">{layout.problem()}
        <button onClick={() => void layout.retry()}>再試行</button>
      </div></Show>
      <Show when={ready() && !current()}><FetchState query={list}/></Show>
      <Show when={current()}>{pageData =>
        <Show when={!schedule()} fallback={<ScheduleView ctx={props.ctx} tasks={pageData().tasks} open={open} reload={reload}
          closeGuard={guard => { canCloseSchedule = guard; }}/>}>
          <TaskRows tasks={pageData().tasks} ctx={props.ctx} open={open} reload={reload} actions={actions} layout={layout}
            scope={scope()} switchProject={selectProject} filterTag={filterTag} spaces={spaces.data()?.spaces ?? []}/>
          <Show when={page() > 0 || pageData().more}>
            <div class={s.pager}>
              <button disabled={!page() || list.busy()} onClick={() => setPage(n => n - 1)}>前へ</button>
              <span>{pageData().tasks.length ? `${page()*pageSize + 1}〜${page()*pageSize + pageData().tasks.length}件` : '0件'}</span>
              <button disabled={!pageData().more || list.busy()} onClick={() => setPage(n => n + 1)}>次へ</button>
            </div>
          </Show>
        </Show>}
      </Show>
      <Show when={ready() && id()} keyed>{taskId => {
        const preview = () => current()?.tasks.find(row => row.id === taskId);
        const parentId = () => detail.data()?.parent_task_id ?? preview()?.parent_task_id;
        const parentTitle = () => parentId() ? current()?.tasks.find(row => row.id === parentId())?.title : undefined;
        return <TaskWindow ctx={props.ctx} id={taskId} preview={preview()} parentTitle={parentTitle()} request={detail} listActions={actions}
          reload={reload} deleted={deleted} showSchedule={scheduleTarget()===taskId} close={()=>open()}/>;
      }}</Show>
      <Show when={draft()} keyed>{value =>
        <TaskCreateWindow ctx={props.ctx} draft={value} saved={saved} close={() => setDraft()}/>}
      </Show>
    </div>
  </div>;
}
