import { Match, merge, Show, Switch } from 'solid-js';
import type { ScreenProps } from '../../platform';
import { Calendar, createCalendarFilters } from './Calendar';
import { FetchState } from './Controls';
import { useLoad } from './data';
import type { Project, Workspace } from './model';
import { createProjectFilters, Projects } from './Projects';
import { createReportFilters, Reports } from './Reports';
import { createListFilters, Tasks } from './Tasks';
import s from './tasks.module.css';

export default function Screen(props: ScreenProps) {
  const listFilters = createListFilters();
  const projectFilters = createProjectFilters();
  const calendarFilters = createCalendarFilters();
  const reportFilters = createReportFilters();
  const projects = useLoad<{ projects: Project[] }>(() => '/api/projects');
  const ctx: Workspace = merge(props, {
    get route() {
      const route = props.route;
      // The shell's project catalog may still be loading on a direct link.
      if (route.section !== 'projects' && route.sub && !route.sub.startsWith('space:')) {
        const project = projects.data()?.projects.find(item => item.id === route.sub);
        if (project?.is_participating === false || project?.deleted_at || route.sub.startsWith('browse:')) {
          return {section:route.section, ...(route.id && {id:route.id})};
        }
      }
      return route;
    },
    get projects() { return projects.data()?.projects ?? []; },
    refreshProjects: projects.reload,
  });
  return <section class={s.work}>
    <FetchState query={projects} />
    <Show when={props.route.section === 'tasks' && !projects.error()} fallback={
      <Show when={projects.data()}>
        <Switch>
          <Match when={props.route.section === 'projects'}><Projects ctx={ctx} filters={projectFilters} /></Match>
          <Match when={props.route.section === 'calendar'}><Calendar ctx={ctx} filters={calendarFilters} /></Match>
          <Match when={props.route.section === 'reports'}><Reports ctx={ctx} filters={reportFilters} /></Match>
        </Switch>
      </Show>
    }>
      <Tasks ctx={ctx} filters={listFilters} projectsReady={!!projects.data()} />
    </Show>
  </section>;
}
