import { createMemo, createSignal, Show } from 'solid-js';
import { ComboBox } from '../../shell/ComboBox';
import { FetchState, referenceOptions, Status } from './Controls';
import { useLoad } from './data';
import { pathId, schedule, scopeQuery, type Space, type TaskDetail, type Workspace } from './model';
import s from './tasks.module.css';

type Resource = {
  id:string; name:string; slug?:string; owner_id?:string; source?:string; deleted_at?:string|null;
  metadata?:Record<string,unknown>|null; is_participating?:boolean;
};
const isPublicResource = (item:Resource) => item.id && item.name && !item.deleted_at &&
  item.source !== 'remote' && item.slug !== 'inbox-'+item.owner_id && item.slug !== 'inbox-project-'+item.owner_id &&
  !item.metadata?.isInboxDefault && !item.metadata?.is_inbox && !item.metadata?.is_default_inbox && !item.metadata?.is_personal;

export type FixedScope = { projectId: string; readOnly?: boolean };

// Explicit, route-local browse access never becomes the operational scope.
// Only identifiers returned by the user's project/space catalog can be selected.
export function usePeriodScope(ctx:()=>Workspace, fixed?:()=>FixedScope|undefined) {
  const spaces = useLoad<{spaces:(Space & Resource)[]}>(()=>fixed?.() ? '' : '/api/spaces');
  const normal = () => {
    const locked = fixed?.();
    if (locked) return locked.readOnly ? '' : locked.projectId;
    return ctx().route.sub?.startsWith('browse:') ? '' : ctx().route.sub ?? '';
  };
  const [reference,setReference] = createSignal(() => { void normal(); void ctx().user?.id; return ''; });
  const [target,pick] = createSignal(() => { void reference(); void normal(); return ''; });
  const participating = createMemo(() => new Set(ctx().projects.filter(p=>p.is_participating!==false).map(p=>p.space_id)));
  const publicProjects = createMemo(() => ctx().projects.filter(p=>p.is_participating===false && isPublicResource(p)));
  const publicSpaces = createMemo(() => spaces.data()?.spaces.filter(space =>
    isPublicResource(space) && !participating().has(space.id) &&
    (space.is_participating === false || ctx().projects.some(p=>p.space_id===space.id && p.is_participating===false))) ?? []);
  const resources = createMemo(() => [
    ...publicSpaces().map(space=>({id:'space:'+space.id,name:'スペース　'+space.name})),
    ...publicProjects().map(project=>({id:'project:'+project.id,name:'プロジェクト　'+project.name})),
  ]);
  const browse = createMemo(() => {
    const locked = fixed?.();
    if (locked) return locked.readOnly ? 'project:' + locked.projectId : '';
    return resources().find(r=>r.id===reference())?.id ?? '';
  });
  const value = () => browse() ? 'browse:'+browse() : normal();
  const readOnly = () => !!browse();
  function change(id:string) {
    if (fixed?.()) return;
    if (id.startsWith('browse:')) {
      const choice = resources().find(item=>'browse:'+item.id===id);
      if (choice) setReference(choice.id);
      return;
    }
    setReference('');
    if (id!==normal()) ctx().navigate(ctx().route.section,ctx().route.id,id || undefined);
  }
  function Selector() {
    return <Show when={!fixed?.()} fallback={<Show when={readOnly()}><span class={s.meta}>読み取り専用</span></Show>}>
      <Show when={resources().length}>
        <ComboBox label="参照範囲" value={value()} change={change} options={[{value:normal(),label:'参照なし',icon:'filter'},
          ...referenceOptions(new Map(spaces.data()?.spaces.map(space=>[space.id,space.name])),publicSpaces(),publicProjects(),value())]}/>
      </Show>
      <Show when={readOnly()}>
        <span class={s.meta}>読み取り専用</span>
        <button class={s.link} onClick={()=>setReference('')}>通常の範囲に戻る</button>
      </Show>
      <Show when={spaces.error()}><button class="outline" onClick={() => spaces.reload()}>スペースを再取得</button></Show>
    </Show>;
  }
  function Preview() {
    const task=useLoad<TaskDetail>(()=>readOnly() && target()
      ? '/api/tasks/'+pathId(target())+'?projection=panel&'+periodQuery(value()) : '');
    return <Show when={readOnly() && target()}>
      <div class={s.notice}>
        <div class={s.bar}><strong>参照中のタスク</strong><button onClick={()=>pick('')}>閉じる</button></div>
        <FetchState query={task}/>
        <Show when={task.data()?.id===target() && task.data()}>{row => <>
          <div class={s.row}><strong>{row().title}</strong><Status value={row().effective_status ?? row().status}/>{schedule(row())}</div>
          <p class={s.copy}>{row().description}</p>
        </>}</Show>
      </div>
    </Show>;
  }
  return {value,normal,readOnly,pick,Selector,Preview};
}

export function periodQuery(scope:string) {
  if (scope.startsWith('browse:space:')) return new URLSearchParams({browse_space_id:scope.slice(13)});
  if (scope.startsWith('browse:project:')) return new URLSearchParams({browse_project_id:scope.slice(15)});
  return scopeQuery(scope);
}
