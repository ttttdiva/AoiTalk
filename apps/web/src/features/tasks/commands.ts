import { parseFlexibleTaskDate } from '../../../../../shared/task-date-parser';
import { ApiError } from '../../platform';
import { priorities, scheduleDisplay, statuses, writable, type Space, type Tag, type Task, type Workspace } from './model';
import { taskSnapshot } from './listActions';

const aliases:Record<string,string> = {
  d:'due',s:'start',sd:'start',due:'due',start:'start',status:'status',priority:'priority',t:'t',m:'m',
};
const statusValues:Record<string,string> = {
  todo:'open',new:'open',in:'in_progress',progress:'in_progress',ip:'in_progress',wip:'in_progress',
  hold:'on_hold',pending:'on_hold',pause:'on_hold',paused:'on_hold',reviewing:'review',check:'review',
  done:'closed',completed:'closed',complete:'closed',close:'closed',
};
const definitions = [
  ['due','Due Dateを設定','tomorrow'], ['start','Start Dateを設定','today'],
  ['status','ステータス設定','wip'], ['priority','優先度設定','high'],
  ['t','タグ切替','meeting'], ['m','プロジェクト移動','ProjectName'],
] as const;
function normalize(value:string) { return value.normalize('NFKC').trim().toLowerCase().replace(/\s+/g,' '); }
function named<T extends {name:string;id:string;slug?:string;aliases?:string[]}>(rows:T[], input:string) {
  const key = normalize(input);
  const byId = rows.find(item => item.id === input);
  if (byId) return byId;
  const keys = (item:T) => [item.name,item.slug ?? '',...(item.aliases ?? [])].map(normalize);
  const exact = rows.filter(item => keys(item).includes(key));
  const matches = exact.length ? exact : rows.filter(item => keys(item).some(k => k.startsWith(key)));
  if (matches.length !== 1) throw new ApiError(400,'対象が一意に決まりません。候補を選択してください。');
  return matches[0]!;
}
function lookup(values:Record<string,string>,input:string) {
  const key = normalize(input);
  const found = Object.entries(values).filter(([id,name]) => id === key || name === key);
  if (found.length === 1) return found[0]![0];
  const partial = Object.keys(values).filter(id => id.startsWith(key));
  if (partial.length === 1) return partial[0]!;
  throw new ApiError(400,'候補を選択してください。');
}
export type Suggestion = {
  value:string; label:string; example?:string; color?:string|null|undefined; checked?:boolean;
  keywords?:string[]; id?:string;
};
export function commandFragment(text:string) {
  const token = [...text.matchAll(/(^|\s)\/([a-z]*)(?=\s|$)/gi)].at(-1);
  if (!token) return;
  const before = text.slice(0,token.index + token[1]!.length);
  const key = token[2]!.toLowerCase();
  const rest = text.slice(before.length + key.length + 1);
  return {before,key,command:aliases[key],value:rest ? normalize(rest) : undefined};
}
type Fragment = NonNullable<ReturnType<typeof commandFragment>>;
export function commandSuggestions(fragment:Fragment,ctx:Workspace,tags:Tag[],selected:string[],spaces:Space[],move:boolean):Suggestion[] {
  const {key,command,value} = fragment;
  if (value === undefined) return definitions
    .filter(([name]) => (move || name !== 'm') && (command ? name === command : name.startsWith(key)))
    .map(([name,label,usage]):Suggestion => ({value:'/'+name,label,example:'/'+name+' '+usage}));
  if (command==='start' || command==='due') {
    const dates=dateChoices(value);
    return dates.length>1 ? dates.map(day=>({value:day,label:day})) : [];
  }
  let choices:Suggestion[] = [];
  if (command === 'm' && move) {
    const names = new Map(spaces.map(space=>[space.id,space.name]));
    choices = ctx.projects.filter(p => !p.is_completed && p.is_participating !== false && writable(ctx,p.id)).map(p => {
      const space = names.get(p.space_id ?? '');
      return {id:p.id,value:p.name,color:p.color ?? p.metadata?.color,
        label:(space ? space+' / ' : '') + p.name + (p.aliases?.length ? ' ('+p.aliases.join(', ')+')' : ''),
        keywords:[p.slug ?? '',...(p.aliases ?? [])]};
    });
  } else if (command === 't') {
    choices = tags.map(t => ({value:t.name,label:t.name,color:t.color,checked:selected.includes(t.id),id:t.id}));
  } else if (command === 'status' || command === 'priority') {
    const labels = command === 'status' ? statuses : priorities;
    const keys = command === 'status' ? ['open','in_progress','on_hold','review','closed','blocked','cancelled'] :
      ['urgent','high','medium','low','none'];
    choices = keys.map(id => ({
      value:id,label:id+' ('+labels[id]+')',keywords:[labels[id]!,id.replaceAll('_',' '),
        ...(command === 'status' ? Object.keys(statusValues).filter(k => statusValues[k] === id) : [])],
    }));
  }
  return choices.filter(choice => candidateMatches(choice,value,false));
}
export function candidateMatches(choice:Suggestion,value:string,exact:boolean) {
  return [choice.value,choice.label,...(choice.keywords ?? [])].some(word =>
    !!word && (exact ? normalize(word) === value : normalize(word).startsWith(value)));
}

const dateKeywords = ['Today','Tomorrow','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
function dateChoices(value:string) {
  const part = /^(next )?([a-z]+)( \d{1,2}:\d{2})?$/.exec(value);
  if(!part)return [];
  return dateKeywords.filter(day=>day.toLowerCase().startsWith(part[2]!) &&
    (!part[1] || (day!=='Today' && day!=='Tomorrow')))
    .map(day=>(part[1]?'Next ':'') + day + (part[3]??''));
}
export function dateHint(fragment:Fragment) {
  const {command,value} = fragment;
  if (!value || (command !== 'due' && command !== 'start')) return;
  const matches = dateChoices(value);
  const completion = matches.length === 1 ? matches[0]! : '';
  const parsed = parseFlexibleTaskDate(completion || value);
  if (!parsed) return;
  return {completion, label:command === 'due' ? 'Due Dateを設定' : 'Start Dateを設定',
    display:scheduleDisplay(parsed.value, parsed.dateOnly)};
}

export function titleCommands(title:string) {
  const suffix = /^(?:(.+?)\s+)?(\/(?:d|s|sd|due|start|status|priority|t|m)\s+.+)$/i.exec(title.trim());
  return suffix?.[2] ? {title:suffix[1]?.trim() ?? '',commands:suffix[2]} : undefined;
}

type CommandTarget = Pick<Task,'project_id'|'parent_task_id'|'recurrence'|'start_at'|'end_at'|'all_day'>;

export function parseCommands(value:string, task:CommandTarget, ctx:Workspace, tags:Tag[]) {
  const changes:Record<string,unknown> = {};
  const input = value.trim();
  if (!input.startsWith('/')) throw new ApiError(400,'コマンドは / から入力してください。');
  let dateOnly:boolean|undefined;
  const toggled:string[] = [];
  for (const part of input.split(/\s+(?=\/[a-z]+\s)/i)) {
    const match = /^\/(\w+)\s+(.+)$/i.exec(part);
    const raw = match?.[2]?.trim() ?? '';
    const name = aliases[match?.[1]?.toLowerCase() ?? ''];
    if (!raw || !name) throw new ApiError(400,'コマンドと値を確認してください。');
    if (name === 'due' || name === 'start') {
      const parsed = parseFlexibleTaskDate(raw);
      if (!parsed) throw new ApiError(400,'日付を確認してください。');
      changes[name === 'due' ? 'end_at' : 'start_at'] = parsed.dateOnly ? parsed.value.slice(0,10) : parsed.value;
      dateOnly = (dateOnly ?? true) && parsed.dateOnly;
    } else if (name === 'priority') changes.priority = lookup(priorities,raw);
    else if (name === 'status') {
      const key=normalize(raw);
      const exact=statusValues[key] ?? (Object.hasOwn(statuses,key) ? key : undefined);
      const matches=new Set([...Object.keys(statuses),...Object.keys(statusValues)]
        .filter(alias=>alias.startsWith(key)).map(alias=>statusValues[alias] ?? alias));
      changes.status=exact ?? (matches.size===1 ? [...matches][0] : lookup(statuses,raw));
    }
    else if (name === 't') {
      const id=named(tags,raw).id;
      if (!toggled.includes(id)) toggled.push(id);
    }
    else if (name === 'm') {
      changes.project_id = named(ctx.projects.filter(p => !p.is_completed && p.is_participating !== false && writable(ctx,p.id)),raw).id;
      if (task.parent_task_id && task.project_id !== changes.project_id) changes.parent_task_id = null;
    }
  }
  if (task.recurrence && ('start_at' in changes || 'end_at' in changes ||
    ('status' in changes && Object.keys(changes).length + toggled.length > 1))) {
    throw new ApiError(400,'繰り返し予定の日付は詳細の「予定」で範囲を選択してください。状態の変更は単独で実行してください。');
  }
  if (dateOnly !== undefined) {
    const start = String(changes.start_at ?? task.start_at ?? '');
    const end = String(changes.end_at ?? task.end_at ?? '');
    const allDay = dateOnly && (task.all_day || ((!task.start_at || changes.start_at) && (!task.end_at || changes.end_at)));
    if (start && end && start.slice(0,10) > end.slice(0,10)) throw new ApiError(400,'Due DateはStart Date以降にしてください。');
    changes.all_day = Boolean(allDay);
  }
  if (toggled.length && changes.project_id && changes.project_id !== task.project_id)
    throw new ApiError(400,'プロジェクト移動とタグの変更は別々に実行してください。');
  return {changes,toggled};
}

export async function commandChanges(value:string, task:Task, ctx:Workspace, tags:Tag[]) {
  const {changes,toggled} = parseCommands(value,task,ctx,tags);
  if (toggled.length) {
    const detail = await taskSnapshot(task);
    const set = new Set(detail.tags?.map(tag => tag.id));
    for (const id of toggled) if (set.has(id)) set.delete(id); else set.add(id);
    changes.tag_ids = [...set];
  }
  return changes;
}
