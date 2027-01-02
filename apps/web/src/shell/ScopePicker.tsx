import { createMemo } from 'solid-js';
import { ComboBox, type ComboOption } from './ComboBox';
import { resourceColor, type Project, type Space } from '../features/tasks/model';
import type { Choice } from './projectChoice';
import styles from './shell.module.css';

export function choices(spaces: Space[], projects: Project[], last: Record<string,string>) {
  const groups = new Map<string,Project[]>();
  for (const project of projects) {
    if (!project.space_id || project.is_participating === false) continue;
    const rows = groups.get(project.space_id) ?? [];
    rows.push(project);
    groups.set(project.space_id, rows);
  }
  return spaces.flatMap(space => {
    const rows = groups.get(space.id);
    if (!rows?.length) return [];
    const selected = rows.find(project => project.id === last[space.id]) ??
      rows.find(project => !project.is_completed) ?? rows[0]!;
    return [{space, selected, rows}];
  });
}

export type Groups=ReturnType<typeof choices>;
export type Picker = 'space'|'project';

export default function ScopePicker(props:{
  anchor:HTMLElement;
  inline:boolean;
  /** The screen can list a whole space or every space. */
  ranges:boolean;
  selected:Choice|undefined;
  groups:Groups;
  mode:Picker|undefined;
  error:string;
  busy:boolean;
  show:(mode:Picker|undefined)=>void;
  choose:(value:Choice)=>void;
  reload:()=>void;
}) {
  const current=createMemo(()=>props.groups.find(g=>g.space.id===props.selected?.space.id)??props.groups[0]);
  const all=()=>props.ranges && !!props.selected?.all;
  const spaces=createMemo(()=>props.groups.map(g=>g.space));
  const projects=createMemo(()=>all() ? props.groups.flatMap(g=>g.rows) : current()?.rows??[]);
  const spaceNames=createMemo(()=>new Map(spaces().map(space=>[space.id,space.name])));
  function options(rows:(Space|Project)[],icon:'apps'|'projects'):ComboOption[] {
    const names=new Set<string>(), duplicates=new Set<string>();
    for (const row of rows) {
      if (names.has(row.name)) duplicates.add(row.name);
      names.add(row.name);
    }
    return rows.map((row,i)=>({
      value:row.id, label:row.name+('is_completed' in row && row.is_completed?'（完了）':''),icon,
      color:resourceColor(row.color ?? ('metadata' in row ? row.metadata?.color : undefined)),
      group:'space_id' in row && row.space_id?spaceNames().get(row.space_id):undefined,
      detail:['can_write' in row && !row.can_write?'参照のみ':'',
        duplicates.has(row.name)?row.id:'',icon==='apps' && i<9?'Alt+Shift+'+(i+1):''].filter(Boolean).join(' · '),
    }));
  }
  const range=(label:string,icon:'apps'|'projects'):ComboOption[]=>props.ranges && props.groups.length ? [{value:'',label,icon}] : [];
  const spaceOptions=createMemo(()=>[...range('すべてのスペース','apps'),...options(spaces(),'apps')]);
  const projectOptions=createMemo(()=>[...range('すべてのプロジェクト','projects'),...options(projects(),'projects')]);
  function chooseSpace(id:string) {
    const group=id ? props.groups.find(g=>g.space.id===id) : current();
    if(group)props.choose({space:group.space,project:group.selected,whole:true,...(!id && {all:true})});
  }
  function chooseProject(id:string) {
    if(!id){chooseSpace(all()?'':current()?.space.id??'');return;}
    const group=props.groups.find(g=>g.rows.some(row=>row.id===id));
    const project=group?.rows.find(row=>row.id===id);
    if(group && project)props.choose({space:group.space,project});
  }
  function control(kind:Picker) {
    return {open:props.mode===kind,toggle:(open:boolean)=>props.show(open?kind:undefined),
      anchor:props.inline?undefined:props.anchor,
      busy:props.busy,error:props.error,retry:props.reload,shortcut:kind==='space'?'Alt+Shift+s':'Alt+Shift+p'};
  }
  return <div class={props.inline?styles.scopes:styles.hiddenScopes}>
    <ComboBox label="スペース" class={styles.scopeField} value={all()?'':props.selected?.space.id??''}
      options={spaceOptions()} control={control('space')} change={chooseSpace}/>
    <span aria-hidden="true">/</span>
    <ComboBox label="プロジェクト" class={styles.scopeField}
      value={props.ranges && props.selected?.whole?'':props.selected?.project.id??''}
      options={projectOptions()} control={control('project')} change={chooseProject}/>
  </div>;
}
