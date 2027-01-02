import type { ComboOption } from '../../shell/ComboBox';
import type { ChoiceOption } from '../../Choice';
import { priorities, statuses, resourceColor, type Project, type Space } from './model';

export const statusColors:Record<string,string> = {
  open:'var(--muted-foreground)', in_progress:'light-dark(#d73537,#ff868a)',
  blocked:'var(--destructive)', on_hold:'light-dark(#b7337e,#fa9bcb)',
  review:'light-dark(#1976a3,#7dd1fa)', closed:'light-dark(#138158,#61deb0)',
  cancelled:'var(--muted-foreground)',
};
export const priorityColors:Record<string,string> = {
  low:'light-dark(#2563bc,#82baff)', medium:'var(--primary)',
  high:'light-dark(#b35400,#ffb160)', urgent:'var(--destructive)', none:'var(--input)',
};

export const statusKeys:Record<string,string> = {
  closed:'C', in_progress:'S', review:'R', on_hold:'H', open:'O', blocked:'B', cancelled:'X',
};
export const priorityKeys:Record<string,string> = {
  urgent:'U', high:'H', medium:'M', low:'L', none:'N',
};

export const statusOptions:ChoiceOption[] = Object.entries(statuses).map(([value,label]) =>
  ({value,label,color:statusColors[value] ?? 'var(--input)',shortcut:statusKeys[value]}));
export const priorityOptions:ChoiceOption[] = Object.entries(priorities).map(([value,label]) =>
  ({value,label,icon:'flag',color:priorityColors[value] ?? 'var(--input)',shortcut:priorityKeys[value]}));

export function projectOptions(projects:readonly Pick<Project,'id'|'name'|'slug'|'color'|'metadata'|'space_id'>[],spaces?:readonly Space[]):ComboOption[] {
  const groups = new Map(spaces?.map(space=>[space.id,space.name]));
  const names = new Set<string>();
  const repeated = new Set<string>();
  for (const p of projects) {
    if (names.has(p.name)) repeated.add(p.name);
    names.add(p.name);
  }
  return projects.map(p=>({
    value:p.id, label:repeated.has(p.name) ? p.name+' · '+(p.slug || p.id.slice(0,8)) : p.name,
    detail:p.space_id ? groups.get(p.space_id) ?? p.slug : undefined,
    color:resourceColor(p.color ?? p.metadata?.color), icon:'projects',
  }));
}
