import type { Route } from '../../platform';
import type { Project } from './model';

const views = ['tasks', 'calendar', 'projects', 'reports'];

// Project details use id. The other views reserve id for a task or date.
export function taskViewRoute(current: Route, section: string, projects?: Project[]): Route | undefined {
  if (!views.includes(current.section) || !views.includes(section)) return;
  if (section === current.section) return current;
  const scope = current.section === 'projects' ? current.id ?? current.sub : current.sub;
  if (!scope || scope.startsWith('browse:') || scope === 'space:none' || scope === 'space:shared') return {section};
  if (scope.startsWith('space:')) return {section, sub: scope};
  const project = projects?.find(item => item.id === scope);
  if (project?.is_participating === false || project?.deleted_at) return {section};
  return section === 'projects' ? {section, id: scope} : {section, sub: scope};
}
