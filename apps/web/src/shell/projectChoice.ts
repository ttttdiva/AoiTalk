import type { Groups } from './ScopePicker';
import type { Project, Space } from '../features/tasks/model';

// `whole` marks a space selection and `all` every space: task-like screens list
// that range. Chat, Docs and Files work in one project, the remembered one.
export type Choice = {space: Space; project: Project; whole?: boolean; all?: boolean};

export function choiceScope(choice:Choice|undefined) {
  if(!choice || choice.all)return undefined;
  return choice.whole ? 'space:'+choice.space.id : choice.project.id;
}

function key(actor:string) { return 'aoitalk-projects:' + actor; }
function lastKey(actor:string) { return 'aoitalk-selected-project:' + actor; }

export function lastProjects(actor:string): Record<string,string> {
  try {
    const legacy=JSON.parse(localStorage.getItem('lastProjectIdBySpace') || '{}');
    const old=Object.fromEntries(Object.entries(legacy??{}).flatMap(([space,id])=>typeof id==='string'?
      [[space.replace(/^local:/,''),id.replace(/^local:/,'')]]:[]));
    const data:unknown = JSON.parse(localStorage.getItem(key(actor)) || '{}');
    if (data && typeof data === 'object' && !Array.isArray(data)) {
      return {...old,...Object.fromEntries(Object.entries(data).filter(([,v]) => typeof v === 'string'))};
    }
  } catch { /* Private browsing or an invalid old preference. */ }
  return {};
}

export function rememberProject(actor:string, choice:Choice) {
  const {space,project} = choice;
  if (!actor || space.id !== project.space_id || project.is_participating === false) return;
  try {
    localStorage.setItem(key(actor),JSON.stringify({...lastProjects(actor),[space.id]:project.id}));
    localStorage.setItem(lastKey(actor),JSON.stringify([space.id,project.id]));
  } catch { /* The in-memory choice still applies. */ }
}

// The old client stored local resource IDs without an actor. Neither old nor
// new storage is trusted for display, grants or assistant context.
export function initialChoice(actor:string, groups:Groups):Choice|undefined {
  let ids:unknown;
  try {
    const raw=localStorage.getItem(lastKey(actor));
    ids=raw ? JSON.parse(raw) : ['selectedSpaceId','selectedProjectId'].map(key=>localStorage.getItem(key)?.replace(/^local:/,''));
  } catch { /* The server's current list is authoritative. */ }
  const [spaceId,id]=Array.isArray(ids)?ids:[];
  const group=groups.find(g=>g.space.id===spaceId)??groups[0];
  if(!group)return;
  const project=group.rows.find(p=>p.id===id&&!p.is_completed)??group.selected;
  return {space:group.space,project};
}
