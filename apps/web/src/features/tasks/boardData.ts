import { createEffect, createMemo, createSignal, onSettled, untrack } from 'solid-js';
import type { components } from '../../openapi';
import { api, ApiError, json, message } from '../../platform';
import { addDays, pathId, type Project } from './model';

type Schemas = components['schemas'];
export type Board = Schemas['ProjectBoardResponse'];
export type BoardProject = Schemas['BoardProjectView'];
export type BoardTask = Schemas['BoardTask'];
export type Conflict = Schemas['BoardConflict'];

export const kinds: Record<Conflict['kind'],string> = {
  work_time:'作業時間が重なる', due_day:'Due Dateが集中', waiting:'相手待ち', linked:'連携作業',
  file:'同じファイルを変更中', repository:'同じリポジトリを変更中', material:'同じ資料を使用中', dependency:'前後関係',
};
export const spaceKey = (project:Project) => project.space_id || 'none';
export function groupKey(project:Project, spaceIds?:ReadonlySet<string>) {
  if (!project.space_id) return 'none';
  if (spaceIds && !spaceIds.has(project.space_id)) return 'shared';
  return project.space_id;
}
export const joined = (project:Project) => project.is_participating !== false;

const refreshMs = 60_000;

/** Keep the last board of every opened scope. A failed refresh never blanks the screen. */
export function useBoard(path:()=>string, online:()=>boolean) {
  const url = createMemo(path);
  const [revision,bump] = createSignal(0);
  const [boards,setBoards] = createSignal<Record<string,Board>>({});
  const [latest,setLatest] = createSignal<Board>();
  const [failure,setFailure] = createSignal<{url:string;text:string;missing:boolean}>();
  let asked = 0;
  function put(key:string,board:Board) {
    setBoards(all => ({...all,[key]:board}));
    setLatest(() => board);
  }
  createEffect(() => ({url:url(),revision:revision()}), key => {
    const job = new AbortController();
    asked = Date.now();
    void api<Board>(key.url,{signal:job.signal}).then(board => {
      if (job.signal.aborted) return;
      if (![board?.spaces,board?.projects,board?.conflicts].every(Array.isArray))
        throw new ApiError(502,'プロジェクトの状況を読み取れません。');
      put(key.url,board);
      setFailure();
    }).catch(reason => {
      if (!job.signal.aborted) setFailure({url:key.url,text:message(reason),
        missing:reason instanceof ApiError && reason.status === 404});
    });
    return () => job.abort();
  });
  const reload = () => { bump(n => n + 1); };
  onSettled(() => {
    const due = (age:number) => untrack(online) && document.visibilityState === 'visible' && Date.now() - asked >= age;
    const timer = window.setInterval(() => { if (due(refreshMs)) reload(); },refreshMs);
    const back = () => { if (due(5000)) reload(); };
    document.addEventListener('visibilitychange',back);
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange',back); };
  });
  const data = createMemo<Board|undefined>(() => boards()[url()]);
  const failed = createMemo(() => { const last = failure(); return last?.url === url() ? last : undefined; });
  return {
    data, failed, reload,
    /** Counts for the space list. They stay visible while another scope is loading. */
    spaces: () => (data() ?? latest())?.spaces ?? [],
    project: (id:string) => data()?.projects.find(row => row.id === id),
    patch(id:string, change:(row:BoardProject)=>BoardProject) {
      const board = data();
      if (board) put(url(),{...board,projects:board.projects.map(row => row.id === id ? change(row) : row)});
    },
    dismiss(keys:readonly string[], dismissed:boolean) {
      const board = data();
      if (board) put(url(),{...board,conflicts:board.conflicts.map(row => keys.includes(row.key) ? {...row,dismissed} : row)});
    },
  };
}
export type BoardSource = ReturnType<typeof useBoard>;

export type ProjectPatchField = 'name' | 'description';
export type ProjectPatcher = (id:string, field:ProjectPatchField, value:string, updatedAt?:string|null) => void;
type FieldPatch = {
  seq:number;
  value:string;
  stale:ReadonlySet<string>;
  updatedAt?:string|null|undefined;
};
type ProjectPatch = Partial<Record<ProjectPatchField,FieldPatch>>;

/** Hold confirmed local edits until project refreshes catch up, without blocking later external updates. */
export function useProjectOverlay(source:() => Project[]) {
  const [patches,setPatches] = createSignal<Record<string,ProjectPatch>>({});
  let seq = 0;

  const resolved = createMemo<{source:Project[]; projects:Project[]; settled:Map<string,number>}>(prev => {
    const rows = source();
    const active = patches();
    const prevSettled = prev?.settled ?? new Map<string,number>();
    const refreshed = prev !== undefined && prev.source !== rows;
    const settled = new Map<string,number>();
    if (!Object.keys(active).length) return {source:rows,projects:rows,settled};

    let changed = false;
    const next = rows.map(row => {
      const entry = active[row.id];
      if (!entry) return row;
      let nextName:string|undefined;
      let nextDescription:string|undefined;
      for (const field of ['name','description'] as const) {
        const patch = entry[field];
        if (!patch) continue;
        const key = row.id + ':' + field;
        const raw = field === 'name' ? row.name : (row.description ?? '');
        if (prevSettled.get(key) === patch.seq) {
          settled.set(key,patch.seq);
          continue;
        }
        if (refreshed) {
          const newerTimestamp = !!(patch.updatedAt && row.updated_at && row.updated_at > patch.updatedAt);
          const timestampOk = !patch.updatedAt || !row.updated_at || row.updated_at >= patch.updatedAt;
          const caughtUp = raw === patch.value && timestampOk;
          const external = newerTimestamp || !patch.stale.has(raw);
          if (caughtUp || external) {
            settled.set(key,patch.seq);
            continue;
          }
        }
        if (field === 'name' && row.name !== patch.value) nextName = patch.value;
        else if (field === 'description' && (row.description ?? '') !== patch.value) nextDescription = patch.value;
      }
      if (nextName === undefined && nextDescription === undefined) return row;
      changed = true;
      return {
        ...row,
        ...(nextName !== undefined ? {name:nextName} : {}),
        ...(nextDescription !== undefined ? {description:nextDescription} : {}),
      };
    });
    return {source:rows,projects:changed ? next : rows,settled};
  });

  const patch:ProjectPatcher = (id,field,value,updatedAt) => {
    const rawRow = untrack(source).find(row => row.id === id);
    const rawVal = field === 'name' ? (rawRow?.name ?? '') : (rawRow?.description ?? '');
    const key = id + ':' + field;
    const settledSeq = untrack(resolved).settled.get(key);
    setPatches(all => {
      const existing = all[id]?.[field];
      const carry = !!existing && settledSeq !== existing.seq;
      const stale = new Set<string>(carry ? existing.stale : []);
      stale.add(rawVal);
      if (carry) stale.add(existing.value);
      stale.delete(value);
      return {
        ...all,
        [id]:{
          ...all[id],
          [field]:{seq:++seq,value,stale,updatedAt},
        },
      };
    });
  };

  return {projects:() => resolved().projects,patch};
}

// The server merges project_metadata into the row it has read, so two saves for
// one project are sent one after the other. The queue outlives the edited field.
const queues = new Map<string,Promise<unknown>>();
export function saveProject(id:string, body:Record<string,unknown>) {
  const send = async () => {
    const reply = await api<{success:boolean;project?:Project}>('/api/projects/'+pathId(id),json('PATCH',body));
    if (!reply.success || reply.project?.id !== id) throw new ApiError(502,'保存結果を確認できません。');
    return reply.project;
  };
  const next = (queues.get(id) ?? Promise.resolve()).then(send,send);
  queues.set(id,next);
  void next.catch(() => {}).then(() => { if (queues.get(id) === next) queues.delete(id); });
  return next;
}

/** Personal to the signed-in user. null shows the conflict again. */
export const saveDismissed = (changes:Record<string,string|null>) =>
  api('/api/users/me/settings',json('PATCH',{project_board:{dismissed:changes}}));

/** Conflicts in the order the server decided, and the one number each of them has on this screen. */
export function number(conflicts:readonly Conflict[]) {
  const order = new Map(conflicts.map((row,index) => [row.key,index + 1]));
  return {
    rows:conflicts,
    of:(row:Conflict) => order.get(row.key) ?? 0,
    task:(id:string) => conflicts.filter(row => row.members.some(member => member.task_id === id)),
    project:(id:string) => conflicts.filter(row => row.members.some(member => member.project_id === id)),
  };
}
export type Numbered = ReturnType<typeof number>;

/** Same conflict split and numbering across the board, detail view and rail. */
export function scopeConflicts(
  board:Board|undefined,
  scope:string,
  projects:readonly Project[],
  spaceIds?:ReadonlySet<string>,
) {
  let live = board?.conflicts.filter(row => !row.dismissed) ?? [];
  if (scope === 'shared') {
    const sharedIds = new Set(projects.filter(project => groupKey(project,spaceIds) === 'shared').map(project => project.id));
    live = live.filter(row => row.members.some(member => sharedIds.has(member.project_id)));
  }
  const own = scope ? live.filter(row => !row.cross_space) : live;
  const cross = scope ? live.filter(row => row.cross_space) : [];
  return {own,cross,numbered:number([...own,...cross])};
}

/** Important (act) conflicts first, keeping board numbering order within each level. */
export function orderConflicts(rows:readonly Conflict[], numbered:Numbered) {
  return [...rows].sort((a,b) => (a.level === 'act' ? 0 : 1) - (b.level === 'act' ? 0 : 1) || numbered.of(a) - numbered.of(b));
}

// Board times are Tokyo wall times without an offset.
export const boardDay = (board:Board|undefined) => board?.generated_at.slice(0,10) ?? tokyoDay(new Date());
export function tokyoDay(value:Date) {
  return new Date(+value + 9 * 3600_000).toISOString().slice(0,10);
}
export function shortDay(day:string, today:string) {
  const [year,month,date] = day.split('-').map(Number);
  return (year !== Number(today.slice(0,4)) && Math.abs(Date.parse(day) - Date.parse(today)) > 180 * 86400_000 ? year + '/' : '') + month + '/' + date;
}
export const isWaiting = (task:BoardTask) => task.status === 'blocked' || task.status === 'on_hold';

export function taskWhen(task:BoardTask, today:string, now:string) {
  if (task.card) return {text:task.card === 'running' ? '実行中' : '統合待ち',late:false};
  if (isWaiting(task)) return {text:task.idle_days ? task.idle_days + '日動きなし' : '今日更新',late:false};
  if (!task.end_at) return {text:task.start_at ? shortDay(task.start_at.slice(0,10),today) + '〜' : '',late:false};
  const end = task.end_at.slice(0,10);
  const late = task.all_day ? end < today : task.end_at < now;
  const from = !task.all_day && task.start_at && end <= addDays(task.start_at.slice(0,10),1) ? task.start_at : undefined;
  return {late,text:(late ? '期限切れ ' : '') + (from ? shortDay(from.slice(0,10),today) + ' ' + from.slice(11,16) : shortDay(end,today))};
}
export function updatedLabel(value:string|null|undefined, today:string) {
  if (!value) return '—';
  const day = tokyoDay(new Date(value));
  const ago = Math.round((Date.parse(today) - Date.parse(day)) / 86400_000);
  return ago <= 0 ? '今日' : ago === 1 ? '昨日' : ago < 31 ? ago + '日前' : shortDay(day,today);
}

export type Sort = 'auto'|'due'|'updated'|'name';
export const sorts: [Sort,string][] = [
  ['auto','自動（バッティング・Due Dateが近い順）'],['due','Due Dateが近い順'],['updated','更新が新しい順'],['name','名前順']];
export function sortProjects(projects:Project[], sort:Sort, view:(id:string)=>BoardProject|undefined, numbered:Numbered) {
  const facts = new Map(projects.map(project => {
    const row = view(project.id);
    const ends = [...row?.next.flatMap(task => task.end_at?.slice(0,10) ?? []) ?? [],...row?.schedule.map(day => day.date) ?? []];
    return [project.id,{
      act:numbered.project(project.id).some(item => item.level === 'act') ? 0 : 1,
      due:ends.sort()[0] ?? '9999', updated:row?.updated_at ?? project.updated_at ?? '',
    }];
  }));
  const text = (a:string,b:string) => a < b ? -1 : a > b ? 1 : 0;
  return [...projects].sort((a,b) => {
    const x = facts.get(a.id)!, y = facts.get(b.id)!;
    const done = Number(a.is_completed) - Number(b.is_completed);
    if (done) return done;
    if (sort === 'name') return a.name.localeCompare(b.name,'ja',{numeric:true});
    const recent = text(y.updated,x.updated);
    if (sort === 'updated') return recent;
    return (sort === 'auto' ? x.act - y.act : 0) || text(x.due,y.due) || recent;
  });
}
