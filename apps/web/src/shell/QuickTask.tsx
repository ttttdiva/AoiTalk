import { createMemo, merge, Show } from 'solid-js';
import type { ScreenProps } from '../platform';
import { TaskCreateWindow } from '../features/tasks/TaskCreate';
import { useLoad } from '../features/tasks/data';
import { defaultTaskProject, type Project, type Workspace } from '../features/tasks/model';
import css from '../features/tasks/TaskDetail.module.css';
import { Dialog } from './Tools';

export default function QuickTask(props: { screen: ScreenProps; projectId: string | undefined; close: () => void }) {
  const projects = useLoad<{projects: Project[]}>(() => '/api/projects');
  const ctx: Workspace = merge(() => props.screen, {
    get projects() { return projects.data()?.projects ?? []; },
    get projectId() { return props.projectId; },
    refreshProjects: projects.reload,
  });
  const target = createMemo(() => {
    const route = ctx.route;
    const scope = route.section === 'projects' ? route.id :
      ['tasks', 'calendar', 'reports'].includes(route.section) ? route.sub || props.projectId : props.projectId;
    return defaultTaskProject(ctx,scope ?? '');
  });
  return <Show when={target()} fallback={
    <Dialog name="タスクを作成" close={props.close}>
      <div class={css.preparing} aria-busy={projects.busy() ? 'true':'false'}>
        <p role="status">{projects.busy() ? '読み込み中…' : projects.error() || '作成できるプロジェクトがありません。'}</p>
        <Show when={projects.error()}><button onClick={projects.reload}>再試行</button></Show>
      </div>
    </Dialog>
  }>{project =>
    <TaskCreateWindow ctx={ctx} draft={{projectId:project().id}} close={props.close} saved={() => {
      props.close();
      window.dispatchEvent(new Event('aoitalk-task-created'));
    }}/>}
  </Show>;
}
