import { createMemo, createSignal, For, lazy, Match, merge, onSettled, Show, Switch, untrack } from 'solid-js';
import { Icon } from '../../Icon';
import { api, ApiError, json, message, type Route } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { dateTime } from '../../shell/Read';
import { ProjectApps } from '../apps/AppPackage';
import { ProjectChats } from './ProjectChats';
import { groupKey, joined, scopeConflicts, type BoardSource, type ProjectPatcher } from './boardData';
import { Calendar } from './Calendar';
import { FetchState, FormDialog, Search, Status } from './Controls';
import { useCommand, useGuard, useLoad, type Load } from './data';
import { allowed, field, owner, pathId, person, type Member, type Project, type Space, type Workspace } from './model';
import type { ListedSpace } from './ProjectBoard';
import { ConflictItem, useConflictDismiss } from './ProjectConflicts';
import { DescriptionField, manages, NameField, NextWork, ProjectDot, PurposeField, type TaskOpen } from './ProjectFields';
import { ProjectMenu, spaceOptions, splitAliases, type ProjectMenus } from './ProjectMenu';
import { ProjectProgress } from './ProjectProgress';
import { Reports } from './Reports';
import s from './tasks.module.css';
import css from './Projects.module.css';
import view from './ProjectBoard.module.css';

export type DetailTab = '概要' | '予定' | '作業時間' | 'Docs' | '記録表' | 'メンバー';

/** Creation only. An existing project is edited where its values are shown. */
export function ProjectEditor(props:{ctx:Workspace; spaces:Load<{spaces:Space[]}>; space:string; close:()=>void}) {
  const [spaceId,setSpaceId] = createSignal(() => props.space);
  const save = useCommand(() => props.ctx);
  function submit(data:FormData, committed:() => void) {
    void save.createRequest(async () => {
      const name = field(data,'name');
      if (!name) throw new ApiError(400,'プロジェクト名を入力してください。');
      const payload:Record<string,unknown> = {name};
      if (field(data,'description')) payload.description = field(data,'description');
      if (field(data,'purpose')) payload.project_metadata = {purpose:field(data,'purpose')};
      const aliases = splitAliases(field(data,'aliases'));
      if (aliases.length) payload.aliases = aliases;
      if (field(data,'space')) payload.space_id = field(data,'space');
      if (!data.has('allow_join')) payload.allow_join_requests = false;
      if (data.has('closed')) payload.is_completed = true;
      const response = await api<{success:boolean; project:Project}>('/api/projects',json('POST',payload));
      if (!response.success || !response.project?.id) throw new ApiError(502,'保存結果を確認できません。一覧を更新してください。');
      return response.project.id;
    },id => {
      committed();
      props.close();
      props.ctx.refreshProjects();
      props.ctx.refreshScopes?.();
      props.ctx.navigate('projects',id);
    });
  }
  return <FormDialog ctx={props.ctx} title="プロジェクトを作成" close={props.close} submit="作成" busy={save.busy()} error={save.error()} save={submit}>
    <label>プロジェクト名<input name="name" maxlength={255} required/></label>
    <label>目的（1文）<input name="purpose" maxlength={120}/></label>
    <label>説明<textarea name="description" rows={5}/></label>
    <label>別名<input name="aliases"/></label>
    <FetchState query={props.spaces}/>
    <Show when={props.spaces.data()}>
      <div class="comboField"><ComboBox showLabel name="space" label="所属スペース" value={spaceId()} change={id => setSpaceId(id)}
        options={spaceOptions(props.spaces.data()?.spaces ?? [])}/></div>
    </Show>
    <label class={s.inline}><input type="checkbox" name="allow_join" defaultChecked/>参加申請を受け付ける</label>
    <label class={s.inline}><input type="checkbox" name="closed"/>完了済みにする</label>
  </FormDialog>;
}

type DetailProps = {ctx: Workspace; project: Project};
const acl = {read: '閲覧', write: '編集', delete: '削除', manage_members: 'メンバー管理', manage_settings: '設定管理'};

function Members(props: DetailProps) {
  const projectId = untrack(() => props.project.id);
  const endpoint = () => '/api/projects/' + pathId(projectId) + '/members';
  const roster = useLoad<{ members: Member[] }>(endpoint);
  const [edit, setEdit] = createSignal<Member | null>();
  const command = useCommand(() => props.ctx);
  function remove(m: Member) {
    if (window.confirm(`${person(m.user ?? {})} をプロジェクトから外しますか？`))
      void command.createRequest(() => api(endpoint() + '/' + pathId(m.user_id), {method: 'DELETE'}), roster.reload);
  }
  function submit(data: FormData, done: () => void) {
    const m = edit();
    void command.createRequest(async () => {
      if (m) {
        const permissions = Object.fromEntries(Object.keys(acl).map(key => [key, data.has(key)]));
        await api(endpoint() + '/' + pathId(m.user_id), json('PATCH', {permissions}));
      } else {
        await api(endpoint(), json('POST', {username: field(data, 'username'), role: field(data, 'role')}));
      }
    }, () => {
      done();
      setEdit();
      roster.reload();
    });
  }
  return <>
    <div class={s.bar}>
      <h3>参加メンバー</h3>
      <button class="outline" disabled={!props.ctx.online || command.busy()} onClick={() => setEdit(null)}>メンバーを追加</button>
    </div>
    <Show when={command.error() && edit() === undefined}><p role="alert">{command.error()}</p></Show>
    <FetchState query={roster} />
    <For each={roster.data()?.members} keyed={m => m.user_id}>{m =>
      <div class={s.entry}>
        <div><strong>{person(m().user ?? {})}</strong>
          <p class={s.meta}>{m().user_id === props.project.owner_id ? '所有者' :
            Object.entries(acl).filter(([key]) => m().permissions?.[key] === true).map(([,label]) => label).join('、') || '権限なし'}</p>
        </div>
        <Show when={m().user_id !== props.project.owner_id && m().user_id !== props.ctx.user?.id}>
          <Show when={owner(props.project, props.ctx.user)}>
            <button disabled={!props.ctx.online || command.busy()} onClick={() => setEdit(m())}>権限</button>
          </Show>
          <button class={s.remove} disabled={!props.ctx.online || command.busy()} onClick={() => remove(m())}>外す</button>
        </Show>
      </div>
    }</For>
    <Show when={edit() !== undefined}>
      <FormDialog ctx={props.ctx} title={edit() ? 'メンバー権限を編集' : 'メンバーを追加'} submit={edit() ? '権限を保存' : '追加'}
        busy={command.busy()} error={command.error()} close={() => setEdit()} save={submit}>
        <Show when={edit()} fallback={<>
          <label>ユーザー名<input required name="username" autocomplete="off" /></label>
          <label>役割<select name="role">
            <option value="member">メンバー</option><option value="viewer">閲覧者</option>
            <Show when={owner(props.project, props.ctx.user)}><option value="admin">管理者</option></Show>
          </select></label>
        </>}>{member => <>
          <strong>{person(member().user ?? {})}</strong>
          <For each={Object.entries(acl)} keyed={([key]) => key}>{entry =>
            <label class={s.inline}><input type="checkbox" name={entry()[0]} defaultChecked={member().permissions?.[entry()[0]] === true} />{entry()[1]}</label>
          }</For>
        </>}</Show>
      </FormDialog>
    </Show>
  </>;
}

type Node = {node_id: string; title: string; priority?:number; relation_type?:string; ref_id?:string|null};
type Reference = Node & {ref_id:string;priority:number;relation_type:'related'|'reference'};
export type KnowledgeGuard = { allow:()=>boolean };
function reference(node:Node):node is Reference {
  return typeof node.ref_id==='string' && !!node.ref_id.trim() && !!node.node_id && Number.isInteger(node.priority) &&
    (node.relation_type==='related' || node.relation_type==='reference');
}
function Knowledge(props: DetailProps & {guard:KnowledgeGuard}) {
  const projectId = untrack(() => props.project.id);
  const endpoint = () => '/api/projects/' + pathId(projectId) + '/knowledge';
  const refs = useLoad<{canonical: Node[]; related: Node[]}>(endpoint);
  const [q, setQ] = createSignal('');
  const options = useLoad<{results: {id: string; title: string}[]}>(() =>
    q() ? '/api/docs/search?' + new URLSearchParams({q: q(), limit: '15'}) : '');
  const command = useCommand(() => props.ctx);
  const manage=()=>allowed(props.project,props.ctx.user,'manage_settings');
  const [draft,setDraft]=createSignal<{base:Reference;value:string}>();
  const [saving,setSaving]=createSignal(false);
  const [failure,setFailure]=createSignal('');
  const [conflict,setConflict]=createSignal(false);
  const [notice,setNotice]=createSignal('');
  const busy=()=>command.busy() || saving();
  const currentRef=createMemo(()=>refs.data()?.related.find(row=>reference(row) &&
    row.ref_id===draft()?.base.ref_id && row.node_id===draft()?.base.node_id &&
    row.relation_type===draft()?.base.relation_type));
  const allow=()=>!busy() && (!draft() || window.confirm('保存していない優先度を破棄しますか？'));
  useGuard(()=>props.ctx,allow,()=>busy() || !!draft());
  onSettled(()=>{
    const guard=props.guard;
    guard.allow=allow;
    return ()=>{guard.allow=()=>true;};
  });
  function cancel() {
    setDraft(undefined);setFailure('');setConflict(false);
  }
  function edit(row:Node,value:string) {
    if(!manage() || !reference(row) || busy())return;
    setNotice('');setFailure('');
    if(value===String(row.priority))cancel();
    else setDraft({base:draft()?.base??row,value});
  }
  function rebase() {
    const row=currentRef(),previous=draft();
    if(!row || !reference(row) || !previous || refs.busy() || refs.error())return;
    cancel();
    if(previous.value!==String(row.priority))setDraft({base:row,value:previous.value});
  }
  async function savePriority() {
    const change=draft(),row=currentRef();
    if(!change || !row || !reference(row) || row.priority!==change.base.priority || conflict() ||
      !manage() || !props.ctx.online || busy() || refs.busy() || refs.error())return;
    const priority=Number(change.value);
    if(!change.value || !Number.isInteger(priority) || priority<0 || priority>1_000_000) {
      setFailure('優先度は0〜1,000,000の整数で指定してください。');return;
    }
    if(priority===row.priority){cancel();return;}
    setSaving(true);setFailure('');
    try {
      const saved=await api<Node>(endpoint(),json('POST',{
        node_id:row.node_id,relation_type:row.relation_type,priority,
        expected_ref_id:change.base.ref_id,expected_priority:change.base.priority,
      }));
      if(saved?.ref_id!==row.ref_id || saved.node_id!==row.node_id ||
        saved.relation_type!==row.relation_type || saved.priority!==priority)
        throw new ApiError(502,'更新結果を確認できません。');
      cancel();setNotice('優先度を保存しました。');refs.reload();
    } catch(reason) {
      if(reason instanceof ApiError && reason.status===409) {
        setConflict(true);refs.reload();
      } else setFailure(message(reason));
    } finally {setSaving(false);}
  }
  function attach(id: string,form:FormData) {
    if(!manage() || draft() || busy())return;
    const priority=Number(form.get('priority'));
    const relation_type=field(form,'relation');
    void command.createRequest(() => api(endpoint(), json('POST', {node_id: id, relation_type, priority})), () => {
      setQ('');
      refs.reload();
    });
  }
  function remove(n: Node) {
    if(!manage() || draft() || busy() || n.relation_type==='canonical')return;
    if (window.confirm(`「${n.title}」との関連を解除しますか？　Docsの本文は残ります。`))
      void command.createRequest(() => api(endpoint() + '/' + pathId(n.node_id), {method: 'DELETE'}), refs.reload);
  }
  return <>
    <FetchState query={refs} />
    <Show when={command.error()}><p role="alert">{command.error()}</p></Show>
    <Show when={refs.data()}>
      <h3>プロジェクトのDocs</h3>
      <For each={refs.data()?.canonical} keyed={n => n.node_id} fallback={<p class="muted">表示できるDocsはありません。</p>}>{n =>
        <button class={s.link} onClick={() => props.ctx.navigate('docs', n().node_id)}>{n().title}</button>
      }</For>
      <h3>関連資料</h3>
      <Show when={notice() && !refs.busy()}><p role="status">{notice()}</p></Show>
      <Show when={failure()}><p role="alert">{failure()}</p></Show>
      <Show when={conflict()}>
        <div class={s.row}>
          <p role="alert">関連資料が変更されました。入力した優先度 {draft()?.value || '未入力'} は未保存です。</p>
          <Show when={!refs.busy() && !refs.error() && currentRef()}>{latest=>
            <button class="outline" onClick={rebase}>最新値（{latest().priority}）を基準に再編集</button>}
          </Show>
          <button onClick={cancel}>入力を破棄</button>
        </div>
      </Show>
      <For each={refs.data()?.related} keyed={n => (n.ref_id ?? '') + ':' + n.node_id} fallback={<p class="muted">関連資料はありません。</p>}>{n =>
        <div class={s.entry}>
          <button class={s.link} onClick={() => props.ctx.navigate('docs', n().node_id)}>{n().title}</button>
          <Show when={manage() && reference(n())} fallback={
            <span class={s.meta}>{n().relation_type==='reference'?'参照':'関連'} · 優先度 {n().priority??'—'}</span>
          }>
            <div class={s.row}>
              <label class={s.inline}>{n().relation_type==='reference'?'参照':'関連'} · 優先度
                <input aria-label={n().title+' の優先度'} type="number" min="0" max="1000000" required
                  style={{width:'8rem'}} disabled={busy() || refs.busy() || !!draft() && currentRef()!==n()}
                  value={currentRef()===n()?draft()?.value:String(n().priority)}
                  onInput={e=>edit(n(),e.currentTarget.value)}
                  onKeyDown={e=>{
                    if(e.isComposing || e.keyCode===229 || busy())return;
                    if(e.key==='Escape'){e.preventDefault();cancel();}
                    if(e.key==='Enter'){e.preventDefault();if(currentRef()===n())void savePriority();}
                  }}/>
              </label>
              <Show when={currentRef()===n() && !conflict()}>
                <button class="outline" disabled={busy() || !props.ctx.online || refs.busy() || !!refs.error()}
                  onClick={()=>void savePriority()}>優先度を保存</button>
                <button disabled={busy()} onClick={cancel}>取消</button>
              </Show>
            </div>
          </Show>
          <Show when={manage() && n().relation_type!=='canonical'}>
            <button disabled={busy() || !!draft() || !props.ctx.online} onClick={() => remove(n())}>解除</button>
          </Show>
        </div>
      }</For>
      <Show when={manage()}>
        <Search label="関連付けるDocsを検索" value={q()} onSearch={setQ} />
        <FetchState query={options} />
        <Show when={q() && options.data()}>
          <For each={options.data()?.results} keyed={doc => doc.id} fallback={<p class="muted">候補はありません。</p>}>{doc =>
            <form class={s.row} onSubmit={event=>{event.preventDefault();attach(doc().id,new FormData(event.currentTarget));}}>
              <span>{doc().title}</span>
              <select aria-label={doc().title+' の関係'} name="relation">
                <option value="related">関連</option><option value="reference">参照</option>
              </select>
              <label class={s.inline}>優先度<input aria-label={doc().title+' の優先度'} type="number"
                name="priority" defaultValue="100" min="0" max="1000000" required/></label>
              <button class="outline" disabled={busy() || !!draft() || !props.ctx.online}>関連付ける</button>
            </form>
          }</For>
        </Show>
      </Show>
    </Show>
  </>;
}

const Records=lazy(()=>import('../files/Records'));
type TableSummary={id:string;name:string;description?:string|null;row_count?:number;updated_at?:string};
function ProjectRecords(props:DetailProps) {
  const projectId = untrack(() => props.project.id);
  const endpoint=()=>'/api/projects/'+pathId(projectId)+'/records';
  const tables=useLoad<{tables:TableSummary[]}>(endpoint);
  const command=useCommand(()=>props.ctx);
  const [selected,select]=createSignal('');
  const [name,setName]=createSignal('');
  const writable=()=>allowed(props.project,props.ctx.user);
  function create(){
    if(!name().trim() || !writable() || command.busy())return;
    void command.createRequest(async()=>{
      const reply=await api<{table:TableSummary}>(endpoint(),json('POST',{name:name().trim()}));
      if(!reply.table?.id)throw new ApiError(502,'表の作成結果を確認できません。');
      return reply.table.id;
    },id=>{setName('');tables.reload();select(id);});
  }
  return <>
    <div class={s.row}>
      <h3>記録表</h3>

      <Show when={writable()}>
        <form class={s.row} onSubmit={e=>{e.preventDefault();create();}}>
          <input value={name()} onKeyDown={e=>{
            if(e.key==='Enter' && (e.repeat || e.isComposing || e.keyCode===229))e.preventDefault();
          }} aria-label="新しい表の名前" placeholder="新しい表の名前" maxlength={200}
            disabled={command.busy()} onInput={e=>setName(e.currentTarget.value)} required/>
          <button class="primary" disabled={!name().trim() || command.busy() || !props.ctx.online}>表を作成</button>
        </form>
      </Show>
    </div>
    <Show when={command.error()}><p role="alert">{command.error()}</p></Show>
    <FetchState query={tables}/>
    <Show when={tables.data()}>
      <For each={tables.data()?.tables} keyed={row => row.id} fallback={<p class="muted">記録表はありません。</p>}>{row=>
        <button class={css.record} disabled={command.busy()} onClick={()=>select(row().id)}>
          <strong>{row().name}</strong><span>{row().description}</span>
          <small>{row().row_count??'—'}行</small><small>{dateTime(row().updated_at)}</small>
        </button>}
      </For>
    </Show>
    <Show when={selected()} keyed>{id=>
      <Records nav={props.ctx} project={projectId} tableId={id} writable={writable()}
        close={()=>select('')} refresh={tables.reload} created={select}/>}
    </Show>
  </>;
}

export function ProjectPane(props:DetailProps & {
  board:BoardSource; spaces:Load<{spaces:Space[]}>; spaceIds:ReadonlySet<string>|undefined;
  listed:readonly ListedSpace[]; openProject:(project:Project)=>void;
  guard:KnowledgeGuard; menus:ProjectMenus; onPatched?:ProjectPatcher|undefined;
  openTask:(target:TaskOpen)=>void; progressRevision:number; onTaskRefresh:()=>void;
  tab:DetailTab; setTab:(value:DetailTab)=>void;
}) {
  const projectId = untrack(() => props.project.id);
  let titleBar!:HTMLDivElement;
  const tabGuards = new Set<() => boolean>();
  const [calendarDay,setCalendarDay] = createSignal<string | undefined>();
  function setTab(value:DetailTab) {
    if (value !== props.tab && props.guard.allow() && [...tabGuards].every(allow => allow())) props.setTab(value);
  }
  const manage = () => manages(props.ctx,props.project);
  const scope = () => groupKey(props.project,props.spaceIds);
  const numbered = createMemo(() => scopeConflicts(props.board.data(),scope(),props.ctx.projects,props.spaceIds).numbered);
  const related = createMemo(() => numbered().project(projectId));
  const dismissState = useConflictDismiss(() => props.ctx,() => props.board);
  const relatedHidden = () => dismissState.hidden().filter(row => row.members.some(member => member.project_id === projectId));
  const spaceName = (id:string) => props.listed.find(row => row.id === id)?.name ?? '';
  const fixedScope = () => ({projectId,readOnly:!joined(props.project)});
  function registerTabGuard(guard:() => boolean) {
    tabGuards.add(guard);
    const off = props.ctx.registerGuard(guard);
    return () => { tabGuards.delete(guard); off(); };
  }
  function embeddedNavigate(target:Route['section'], id?:string, sub?:string) {
    if (target === 'calendar') {
      if (id) setCalendarDay(id);
      setTab('予定');
      return;
    }
    if (target === 'reports') {
      setTab('作業時間');
      return;
    }
    if (target === 'tasks' && id) {
      props.openTask({id,projectId:sub || projectId});
      return;
    }
    if (target === 'projects' && id === projectId) {
      setTab('概要');
      return;
    }
    props.ctx.navigate(target,id,sub);
  }
  const calendarCtx: Workspace = merge(() => props.ctx, {
    get route(): Route {
      const day = calendarDay();
      return { section:'calendar', ...(day ? {id:day} : {}), sub:projectId };
    },
    get projectId() { return projectId; },
    registerGuard: registerTabGuard,
    navigate: embeddedNavigate,
  });
  const reportsCtx: Workspace = merge(() => props.ctx, {
    get route(): Route {
      return { section:'reports', sub:projectId };
    },
    get projectId() { return projectId; },
    registerGuard: registerTabGuard,
    navigate: embeddedNavigate,
  });
  return <>
    <div ref={titleBar} class={view.titleBar}>
      <ProjectDot project={props.project}/>
      <Show when={manage() && !props.project.is_completed} fallback={<h2 title={props.project.name}>{props.project.name}</h2>}>
        <NameField ctx={props.ctx} board={props.board} project={props.project} onPatched={props.onPatched}/>
      </Show>
      <Show when={props.project.is_completed}><Status value="closed"/></Show>
      <div class={view.titleActions}>
        <button type="button" class={view.jump} onClick={() => props.ctx.navigate('files', '_projects/project_' + projectId, 'workspace')}>
          ファイル画面で開く<Icon name="external"/></button>
        <ProjectMenu detail menus={props.menus} project={props.project} target={() => titleBar} class={[view.more,'outline']}/>
      </div>
    </div>
    <Show when={props.menus.error()}>{err => <p role="alert">{err()}</p>}</Show>
    <div class={s.tabs} role="group" aria-label="プロジェクト詳細">
      <button aria-pressed={props.tab === '概要' ? 'true' : 'false'} onClick={() => setTab('概要')}>概要</button>
      <button aria-pressed={props.tab === '予定' ? 'true' : 'false'} onClick={() => setTab('予定')}>予定</button>
      <button aria-pressed={props.tab === '作業時間' ? 'true' : 'false'} onClick={() => setTab('作業時間')}>作業時間</button>
      <button aria-pressed={props.tab === 'Docs' ? 'true' : 'false'} onClick={() => setTab('Docs')}>Docs</button>
      <button aria-pressed={props.tab === '記録表' ? 'true' : 'false'} onClick={() => setTab('記録表')}>記録表</button>
      <Show when={allowed(props.project, props.ctx.user, 'manage_members')}>
        <button aria-pressed={props.tab === 'メンバー' ? 'true' : 'false'} onClick={() => setTab('メンバー')}>メンバー</button>
      </Show>
    </div>
    <Switch fallback={<>
      <div class={view.overview}>
        <section>
          <PurposeField ctx={props.ctx} board={props.board} project={props.project}
            heading={<>目的<Show when={manage()}><span class={view.editHint} aria-hidden="true"><Icon name="edit"/></span></Show></>}/>
          <h3>直近でやること</h3>
          <NextWork ctx={props.ctx} board={props.board} project={props.project} numbered={numbered()} openTask={props.openTask}/>
          <div class={view.description}>
            <DescriptionField ctx={props.ctx} board={props.board} project={props.project} onPatched={props.onPatched}
              heading={<>説明<Show when={manage()}><span class={view.editHint} aria-hidden="true"><Icon name="edit"/></span></Show></>}/>
          </div>
        </section>
        <section>
          <h3>ほかのプロジェクトとのバッティング</h3>
          <Show when={dismissState.error()}><p role="alert" class={view.detailNote}>{dismissState.error()}</p></Show>
          <Show when={props.board.data()} fallback={<p class="muted">{props.board.failed() ? '確認できませんでした。' : '確認中…'}
            <Show when={props.board.failed()}><button type="button" class={view.link} onClick={() => props.board.reload()}>再試行</button></Show></p>}>
            <Show when={related().length} fallback={<p class="muted">{joined(props.project) ? 'バッティングはありません。' : '比較対象外（未参加）'}</p>}>
              <div class={view.detailConflicts}>
                <For each={related()} keyed={row => row.key}>{row =>
                  <ConflictItem ctx={props.ctx} row={row()} numbered={numbered()} dismiss={dismissState.dismiss}
                    open={props.openProject} openTask={props.openTask} spaceName={spaceName}
                    currentProjectId={projectId}/>}
                </For>
              </div>
            </Show>
            <Show when={relatedHidden().length}>
              <p class={view.detailNote}><button type="button" class={view.link} disabled={!props.ctx.online}
                onClick={() => void dismissState.dismiss(relatedHidden(),false)}>問題なしにした {relatedHidden().length}件を戻す</button></p>
            </Show>
          </Show>
        </section>
      </div>
      <ProjectChats ctx={props.ctx} projectId={projectId}/>
      <ProjectProgress project={props.project} ctx={props.ctx} revision={props.progressRevision}
        openTask={task => props.openTask({id:task.id,projectId,preview:task})}/>
      <ProjectApps screen={props.ctx} projectId={projectId}/>
      <Show when={props.project.aliases?.length}><p class={s.meta}>別名{'　'}{props.project.aliases?.join('、')}</p></Show>
      <Show when={props.project.storage_used_mb != null}>
        <p class={s.meta}>使用容量{'　'}{props.project.storage_used_mb?.toLocaleString('ja-JP',{maximumFractionDigits:1})} MB
          <Show when={props.project.storage_quota_mb!=null}> / {props.project.storage_quota_mb} MB</Show></p>
      </Show>
    </>}>
      <Match when={props.tab === '予定'}><div class={view.embed}><Calendar ctx={calendarCtx} fixed={fixedScope()} onRefresh={props.onTaskRefresh}/></div></Match>
      <Match when={props.tab === '作業時間'}><div class={view.embed}><Reports ctx={reportsCtx} fixed={fixedScope()} onRefresh={props.onTaskRefresh}/></div></Match>
      <Match when={props.tab === 'Docs'}><Knowledge ctx={props.ctx} project={props.project} guard={props.guard} /></Match>
      <Match when={props.tab === '記録表'}><ProjectRecords ctx={props.ctx} project={props.project}/></Match>
      <Match when={props.tab === 'メンバー' && allowed(props.project, props.ctx.user, 'manage_members')}>
        <Members ctx={props.ctx} project={props.project} />
      </Match>
    </Switch>
  </>;
}
