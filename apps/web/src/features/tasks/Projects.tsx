import { createEffect, createMemo, createSignal, Match, merge, Show, Switch, untrack } from 'solid-js';
import type { Route } from '../../platform';
import { groupKey, joined, spaceKey, useBoard, useProjectOverlay, type Sort } from './boardData';
import { FetchState } from './Controls';
import { useLoad } from './data';
import { pathId, type Project, type Space, type TaskDetail, type Workspace } from './model';
import { AllSpaces, openProject, ProjectBoard, SpacePicker, SpaceRail, type BoardView } from './ProjectBoard';
import type { TaskOpen } from './ProjectFields';
import { createProjectMenus } from './ProjectMenu';
import { ProjectEditor, ProjectPane, type DetailTab, type KnowledgeGuard } from './ProjectPane';
import { Spaces } from './Spaces';
import { TaskWindow } from './TaskDetail';
import css from './ProjectBoard.module.css';

export function createProjectFilters(): BoardView {
  const [query,setQuery] = createSignal('');
  const [sort,setSort] = createSignal<Sort>('auto');
  const [closed,setClosed] = createSignal(false);
  const [reference,setReference] = createSignal(false);
  return {query,setQuery,sort,setSort,closed,setClosed,reference,setReference};
}

export function Projects(props:{ctx:Workspace; filters?:BoardView}) {
  const overlay = useProjectOverlay(() => props.ctx.projects);
  const ctx:Workspace = merge(() => props.ctx, {
    get projects() { return overlay.projects(); },
  });
  const guard:KnowledgeGuard = {allow:() => true};
  const spaces = useLoad<{spaces:Space[]}>(() => '/api/spaces');
  const rows = () => spaces.data()?.spaces ?? [];
  const [managing,setManaging] = createSignal<{initial:string}|undefined>();
  const [creating,setCreating] = createSignal<{space:string}|undefined>();
  const view = untrack(() => props.filters) ?? createProjectFilters();
  const {closed,reference} = view;
  const [openedTask,setOpenedTask] = createSignal<TaskOpen|undefined>();
  const [progressRevision,setProgressRevision] = createSignal(0);
  const [tabChoice,setTabChoice] = createSignal<{projectId:string; tab:DetailTab}|undefined>();

  const listedProject = createMemo(() => ctx.projects.find(row => row.id === ctx.route.id));
  // A refresh replaces the project object. Keep the open one through it, but never past a changed address.
  const current = createMemo<Project|undefined>(last => ctx.route.id ?
    listedProject() ?? (last?.id === ctx.route.id ? last : undefined) : undefined);
  const detailTab = (id = current()?.id):DetailTab =>
    id && tabChoice()?.projectId === id ? tabChoice()!.tab : '概要';
  const setDetailTab = (tab:DetailTab, id = current()?.id) => {
    if (id) setTabChoice({projectId:id,tab});
  };
  const spaceIds = createMemo(() => spaces.data() ? new Set(rows().map(row => row.id)) : undefined);
  const scope = createMemo(() => {
    const project = current();
    if (project) return groupKey(project,spaceIds());
    return !ctx.route.id && ctx.route.sub?.startsWith('space:') ? ctx.route.sub.slice(6) : '';
  });
  const board = useBoard(() => {
    const params = new URLSearchParams(scope() && scope() !== 'shared' ? {space_id:scope()} : {});
    const project = current();
    if (reference() || scope() === 'shared' || project && !joined(project)) params.set('include_reference','true');
    return '/api/project-board' + (params.size ? '?'+params : '');
  },() => ctx.online);
  const taskDetail = useLoad<TaskDetail>(() => openedTask() ? '/api/tasks/' + pathId(openedTask()!.id) + '?projection=panel' : '');
  const listed = createMemo(() => {
    const ids = spaceIds();
    const counts = new Map(board.spaces().map(row => [row.id,row]));
    const active = (id:string) => counts.get(id)?.project_count ??
      ctx.projects.filter(row => spaceKey(row) === id && joined(row) && !row.is_completed).length;
    const entry = (id:string,name:string,color?:string|null) =>
      ({id,name,color,projects:active(id),conflicts:counts.get(id)?.conflict_count ?? 0});
    const sharedAll = ids ? ctx.projects.filter(row => row.space_id && !ids.has(row.space_id)) : [];
    const sharedVisible = sharedAll.filter(row => (joined(row) || reference()) && (!row.is_completed || closed()));
    const sharedOpen = sharedAll.filter(row => (joined(row) || reference()) && !row.is_completed);
    const showShared = sharedVisible.length > 0 || (scope() === 'shared' && sharedAll.length > 0);
    return [
      ...rows().map(row => entry(row.id,row.name,row.color)),
      ...(ctx.projects.some(row => !row.space_id) || scope() === 'none' ? [entry('none','未所属')] : []),
      ...(showShared ? [{id:'shared',name:'共有',color:undefined,projects:sharedOpen.length || sharedVisible.length,conflicts:0}] : []),
    ];
  });
  createEffect(() => [...new Set(ctx.projects.map(row => row.space_id))].sort().join(),(now,before) => {
    if (before && now !== before) spaces.reload();
  });
  const refresh = () => { ctx.refreshProjects(); spaces.reload(); board.reload(); };
  const onTaskChanged = () => { board.reload(); setProgressRevision(n => n + 1); };
  const menus = createProjectMenus({
    ctx:() => ctx,
    board,
    spaces,
    onPatched:overlay.patch,
    openProject:project => openProject(ctx,rows(),project),
    openMembers:project => {
      if (current()?.id === project.id) {
        if (guard.allow()) setDetailTab('メンバー',project.id);
        return;
      }
      setTabChoice({projectId:project.id,tab:'メンバー'});
      openProject(ctx,rows(),project);
    },
    createProject:spaceId => setCreating({space:spaceId}),
    manageSpaces:spaceId => setManaging({initial:spaceId}),
    currentProjectId:() => current()?.id,
  });
  const taskCtx:Workspace = merge(() => ctx, {
    navigate(section:Route['section'], id?:string, sub?:string) {
      if (section === 'tasks' && id) {
        setOpenedTask({id,projectId:sub});
        return;
      }
      if (current() && sub === current()!.id && (section === 'calendar' || section === 'reports')) {
        setOpenedTask();
        if (guard.allow()) setDetailTab(section === 'calendar' ? '予定' : '作業時間',current()!.id);
        return;
      }
      setOpenedTask();
      ctx.navigate(section,id,sub);
    },
  });
  const isEmbed = () => detailTab() === '予定' || detailTab() === '作業時間';

  return <Show when={managing()} keyed fallback={<>
    <div class={css.screen}>
      <SpacePicker ctx={ctx} board={board} spaces={rows()} listed={listed()} scope={scope()} current={current()}/>
      <SpaceRail ctx={ctx} board={board} spaces={rows()} spaceIds={spaceIds()} listed={listed()} scope={scope()} current={current()} menus={menus}/>
      <Switch fallback={<Show when={scope()} fallback={
          <AllSpaces ctx={ctx} board={board} spaces={rows()} spaceIds={spaceIds()} listed={listed()} scope="" view={view} menus={menus} openTask={setOpenedTask}
            create={() => setCreating({space:''})} manage={() => setManaging({initial:''})} refresh={refresh}/>}>
          <ProjectBoard ctx={ctx} board={board} spaces={rows()} spaceIds={spaceIds()} listed={listed()} scope={scope()} view={view} menus={menus} openTask={setOpenedTask}
            create={() => setCreating({space:scope() === 'none' || scope() === 'shared' ? '' : scope()})} manage={() => setManaging({initial:scope() === 'none' || scope() === 'shared' ? '' : scope()})} refresh={refresh}/>
        </Show>}>
        <Match when={ctx.route.id && !current()}><p class={css.empty}>プロジェクトを表示できません。</p></Match>
        <Match when={current()?.id} keyed>{id => {
          const project = createMemo<Project>(last => current()?.id === id ? current()! : last!);
          return <main class={css.detail} data-embed={isEmbed() ? 'true' : undefined}><div>
            <ProjectPane ctx={ctx} project={project()} board={board} spaces={spaces} spaceIds={spaceIds()} listed={listed()}
              openProject={item => openProject(ctx,rows(),item)} guard={guard} menus={menus} onPatched={overlay.patch}
              openTask={setOpenedTask} progressRevision={progressRevision()} onTaskRefresh={onTaskChanged}
              tab={detailTab(id)} setTab={tab => setDetailTab(tab,id)}/>
          </div></main>;
        }}</Match>
        <Match when={scope() && !listed().some(row => row.id === scope())}>
          <Show when={spaces.data()} fallback={<div class={css.empty}><FetchState query={spaces}/></div>}>
            <p class={css.empty}>スペースを表示できません。</p></Show>
        </Match>
      </Switch>
    </div>
    <Show when={creating()} keyed>{target =>
      <ProjectEditor ctx={ctx} spaces={spaces} space={target.space} close={() => setCreating()}/>}
    </Show>
    <menus.Dialogs/>
    <Show when={openedTask()} keyed>{target =>
      <TaskWindow ctx={taskCtx} id={target.id} preview={target.preview} request={taskDetail}
        close={() => setOpenedTask()}
        deleted={() => { setOpenedTask(); onTaskChanged(); }}
        reload={() => { taskDetail.reload(); onTaskChanged(); }}/>}
    </Show>
  </>}>{target =>
    <div class={css.manage}><Spaces ctx={ctx} spaces={spaces} initial={target.initial}
      close={() => { setManaging(); board.reload(); }} choose={id => { setManaging(); ctx.navigate('projects',undefined,'space:'+id); }}/></div>}
  </Show>;
}
