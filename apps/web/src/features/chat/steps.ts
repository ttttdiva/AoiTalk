import table from './steps.json';
import type { Icon } from '../../Icon';

type IconName = Parameters<typeof Icon>[0]['name'];

/** One use of a tool in a running answer. Times are epoch milliseconds. */
export interface Step {
  id: string;
  tool: string;
  target: string;
  started: number;
  ended?: number | undefined;
  ok?: boolean | undefined;
  /** How many results came back, only when the server counted them. */
  count?: number | undefined;
}
/** What is shown: the same tool in a row is one line. */
export interface StepLine {
  id: string;
  icon: IconName;
  label: string;
  target: string;
  times: number;
  count: number | undefined;
  state: 'running' | 'done' | 'failed';
  started: number;
  ended: number | undefined;
}
export type Phase = 'queued' | 'loading_model' | 'reading' | 'thinking' | 'writing';
export const phaseNames: Record<Phase, string> = {
  queued: '順番を待っています',
  loading_model: 'モデルを読み込んでいます',
  reading: '文章を読み込んでいます',
  thinking: '考えています',
  writing: '書いています',
};

export interface StepRecord {
  id?: string; tool?: string; args?: unknown; started_at?: string | null; ended_at?: string | null;
  ok?: boolean | null; count?: number | null;
}

const LIMIT = 100;
const text = (value: unknown) => typeof value === 'string' ? value : '';
const tools: Record<string, string[] | undefined> = table.tools;

/** `mcp__server__read_file`, `ReadFile` and `read_file` are one tool to the reader. */
function plainName(tool: string) {
  return tool.replace(/^mcp__.+?__/u, '').replace(/^.*[./]/u, '')
    .replace(/([a-z\d])([A-Z])/gu, '$1_$2').replaceAll('-', '_').toLowerCase();
}

export function toolName(tool: string): { icon: IconName; label: string } {
  const name = plainName(tool);
  const found = tools[name] ?? table.prefixes.find(([prefix]) => name.startsWith(prefix!))?.slice(1);
  return found ? { icon: found[0] as IconName, label: found[1]! } : { icon: 'apps', label: tool };
}

export function stepTarget(value: unknown) {
  let args = value;
  if (typeof args === 'string') { try { args = JSON.parse(args); } catch { return ''; } }
  if (!args || typeof args !== 'object') return '';
  const fields = args as Record<string, unknown>;
  const key = table.targets.find(name => typeof fields[name] === 'string' && (fields[name] as string).trim());
  if (!key) return '';
  const raw = (fields[key] as string).trim();
  if (/^https?:/iu.test(raw)) { try { return new URL(raw).hostname.replace(/^www\./u, ''); } catch { /* shown as written */ } }
  if (/path|^src$/u.test(key)) return raw.split(/[\\/]/u).filter(Boolean).at(-1) ?? raw;
  const line = raw.replace(/\s+/gu, ' ');
  return line.length > 80 ? line.slice(0, 80) + '…' : line;
}

const time = (value: unknown, fallback: number) => Date.parse(text(value)) || fallback;

export function stepsFrom(records: readonly StepRecord[] | undefined, now: number): Step[] {
  return (records ?? []).filter(row => row.tool && !table.hidden.includes(plainName(row.tool))).map((row, index) => ({
    id: row.id || String(index), tool: row.tool!, target: stepTarget(row.args),
    started: time(row.started_at, now), ended: row.ended_at ? time(row.ended_at, now) : undefined,
    ok: row.ok ?? undefined, count: row.count ?? undefined,
  }));
}

/** Apply one `tool_start` or `tool_end`. The list is never changed in place. */
export function applyStep(steps: readonly Step[], event: Record<string, unknown>, now: number): Step[] {
  const tool = text(event.tool) || text(event.tool_name);
  if (!tool || table.hidden.includes(plainName(tool))) return [...steps];
  const id = text(event.operation_id) || text(event.tool_call_id);
  const at = steps.findLastIndex(step => id ? step.id === id : step.tool === tool && !step.ended);
  const old = steps[at];
  if (event.type === 'tool_start') {
    if (id && old) return [...steps];
    return [...steps, { id: id || tool + ':' + steps.length, tool, target: stepTarget(event.tool_args ?? event.args),
      started: time(event.started_at, now) }].slice(-LIMIT);
  }
  const duration = typeof event.duration_ms === 'number' ? event.duration_ms : 0;
  const ended = time(event.ended_at, now);
  const ok = typeof event.ok === 'boolean' ? event.ok : typeof event.success === 'boolean' ? event.success : undefined;
  const done: Step = { ...(old ?? { id: id || tool + ':' + steps.length, tool, started: ended - duration }),
    target: old?.target || stepTarget(event.tool_args ?? event.args), ended, ok,
    count: typeof event.count === 'number' ? event.count : undefined };
  return old ? steps.with(at, done) : [...steps, done].slice(-LIMIT);
}

export function stepLines(steps: readonly Step[]): StepLine[] {
  const lines: StepLine[] = [];
  for (const step of steps) {
    const { icon, label } = toolName(step.tool);
    const state = !step.ended ? 'running' : step.ok === false ? 'failed' : 'done';
    const last = lines.at(-1);
    if (last?.label === label && last.state !== 'failed' && state !== 'failed') {
      last.times += 1;
      last.target = step.target || last.target;
      last.state = last.state === 'running' ? 'running' : state;
      last.ended = last.state === 'running' ? undefined : step.ended;
      last.count = last.count === undefined && step.count === undefined ? undefined : (last.count ?? 0) + (step.count ?? 0);
      continue;
    }
    lines.push({ id: step.id, icon, label, target: step.target, times: 1, count: step.count, state,
      started: step.started, ended: step.ended });
  }
  return lines;
}

export function took(ms: number) {
  const total = Math.max(0, Math.floor(ms / 1000));
  return total < 60 ? total + '秒' : Math.floor(total / 60) + '分' + String(total % 60).padStart(2, '0') + '秒';
}
