import catalogue from '../../../../../resources/companion-front/lines.json';
import { api, json } from '../../platform';
import type { Activity } from './life';

export type Face = 'normal'|'soft'|'smile'|'sparkle'|'surprise'|'shy'|'pout'|'smirk'|'think'|'wink'|'sad'|'panic';
export type Motion = 'none'|'nod'|'shake'|'bow'|'wave'|'joy'|'surprise'|'dance'|'think'|'talk';

export interface CompanionSceneInfo {
  key: string;
  group: string;
  label: string;
  fixed: boolean;
  active: number;
  fresh: number;
}

export interface CompanionLineItem {
  id: string;
  scene: string;
  text: string;
  face: Face;
  motion: Motion;
  origin: 'seed'|'generated'|'user';
  state: 'active'|'off';
  used_count: number;
  used_at: string|null;
  voiced: boolean;
}

export interface CompanionLinesPayload {
  generate: boolean;
  model: string|null;
  making: string|null;
  note: string|null;
  scenes: CompanionSceneInfo[];
  lines: CompanionLineItem[];
}

export interface CompanionMomentPayload {
  weather: { kind: 'clear'|'cloudy'|'rain'|'snow'; temp: number|null } | null;
  schedule: { next: { title: string; minutes: number } | null; left_today: number };
  work: { finished: { id: string; title: string; ok: boolean; at: string }[]; running: number };
  away_seconds: number|null;
  last_talk: { at: string; mood: number|null } | null;
}

export interface PickedLine {
  id?: string;
  text: string;
  face: Face;
  motion: Motion;
  /** Its voice is made already. */
  voiced?: boolean;
}

export type LineMap = Record<string, PickedLine[]>;

interface SeedScene {
  key: string;
  face: string;
  motion: string;
  seeds: (string | { text: string; face?: string; motion?: string })[];
}

const seedMap: LineMap = {};
for (const scene of (catalogue as { scenes: SeedScene[] }).scenes) {
  seedMap[scene.key] = scene.seeds.map(item => {
    if (typeof item === 'string') return { text: item, face: scene.face as Face, motion: scene.motion as Motion };
    return {
      text: item.text,
      face: (item.face ?? scene.face) as Face,
      motion: (item.motion ?? scene.motion) as Motion,
    };
  });
}

// Time-of-day greetings and idle monologue for the companion.
export const IDLE_AFTER_MS = 90000;
export const IDLE_EVERY_MS = 240000;

export function seedLines(scene: string): PickedLine[] {
  return seedMap[scene] ?? [];
}

export function buildLineMap(items: readonly CompanionLineItem[]): LineMap {
  const out: LineMap = {};
  for (const item of items) {
    if (item.state !== 'active') continue;
    (out[item.scene] ??= []).push({ id: item.id, text: item.text, face: item.face, motion: item.motion, voiced: item.voiced });
  }
  return out;
}

export function fillSlots(text: string, vars?: Record<string, string | number>): string {
  if (!vars) return text;
  return text.replace(/\{([^{}]+)\}/g, (match, name: string) => {
    const value = vars[name];
    return value === undefined ? match : String(value);
  });
}

export function pickFromScene(
  scene: string,
  stock: LineMap | null,
  lastText: string,
  vars?: Record<string, string | number>,
  seed = Math.random(),
): PickedLine | null {
  const pool = stock?.[scene]?.length ? stock[scene]! : seedLines(scene);
  if (!pool.length) return null;
  const fresh = pool.filter(item => item.text !== lastText);
  // While she thinks, only a line whose voice is ready is heard before the answer.
  const ready = scene === 'wait' ? fresh.filter(item => item.voiced) : [];
  const choices = ready.length ? ready : fresh.length ? fresh : pool;
  const picked = choices[Math.min(choices.length - 1, Math.floor(seed * choices.length))]!;
  return { ...picked, text: fillSlots(picked.text, vars) };
}

export function greetingSceneFor(date: Date): string {
  const h = date.getHours();
  return h >= 5 && h < 11 ? 'greet.morning'
    : h >= 11 && h < 17 ? 'greet.day'
    : h >= 17 && h < 22 ? 'greet.evening'
    : h >= 22 ? 'greet.night' : 'greet.late';
}

export function returnSceneFor(awaySeconds: number | null): string {
  if (awaySeconds === null || awaySeconds < 6 * 3600) return 'greet.return.short';
  if (awaySeconds < 48 * 3600) return 'greet.return.day';
  if (awaySeconds < 7 * 86400) return 'greet.return.days';
  return 'greet.return.long';
}

export function greetingFor(date: Date, seed = Math.random()): string {
  const pool = seedLines(greetingSceneFor(date));
  return pool[Math.min(pool.length - 1, Math.floor(seed * pool.length))]?.text ?? 'やっほー！';
}

export const idleLines: readonly string[] = seedLines('idle.general').map(item => item.text);

export function idleLine(index: number): string {
  return idleLines[((index % idleLines.length) + idleLines.length) % idleLines.length] ?? 'ふふ、今日の空、きれいだなあ。';
}

/** Said when she walks up to the visitor in the room. */
export function arrivalLine(date: Date, back = false, seed = Math.random()): string {
  const scene = !back ? 'greet.return.short' : date.getHours() >= 22 || date.getHours() < 5 ? 'greet.return.day' : 'greet.return.short';
  const pool = seedLines(scene);
  return pool[Math.min(pool.length - 1, Math.floor(seed * pool.length))]?.text ?? 'おかえり！';
}

/** A murmur that fits what she is doing. She stays quiet in her sleep. */
export function lifeLine(activity: Activity, doing: string, index: number): string {
  if (/眠ってる|うとうと|お昼寝/.test(doing)) return '';
  if (/窓|外/.test(doing)) {
    const pool = seedLines('idle.window');
    return pool[index % pool.length]?.text ?? '';
  }
  if (/水やり/.test(doing)) {
    const pool = seedLines('idle.water');
    return pool[index % pool.length]?.text ?? '';
  }
  const pool = seedLines(`idle.${activity}`);
  return pool[index % pool.length]?.text ?? '';
}

/** Her first word about something opened together. */
export function sharingLine(kind: string): string {
  const scene = kind === 'audio' ? 'share.audio' : kind === 'video' ? 'share.video' : kind === 'screen' ? 'share.screen' : 'share.other';
  return seedLines(scene)[0]?.text ?? 'わ、見せて見せて。';
}

export function momentLine(moment: CompanionMomentPayload | null, stock: LineMap | null, lastText: string): PickedLine | null {
  if (!moment) return null;
  const done = moment.work.finished;
  if (done.length >= 2) {
    return pickFromScene('work.many', stock, lastText, { 件数: done.length });
  }
  if (done.length === 1 && done[0]) {
    const scene = done[0].ok ? 'work.done' : 'work.failed';
    return pickFromScene(scene, stock, lastText, { 件名: done[0].title });
  }
  const next = moment.schedule.next;
  if (next && next.minutes >= 0 && next.minutes <= 60) {
    return pickFromScene('schedule.soon', stock, lastText, { 予定: next.title });
  }
  if (moment.schedule.left_today >= 3) {
    return pickFromScene('schedule.busy', stock, lastText, { 件数: moment.schedule.left_today });
  }
  if (moment.weather) {
    return pickFromScene(`weather.${moment.weather.kind}`, stock, lastText);
  }
  if (moment.schedule.left_today === 0) {
    return pickFromScene('schedule.free', stock, lastText);
  }
  return null;
}

export function seasonSceneFor(date: Date): string {
  const m = date.getMonth() + 1;
  const d = date.getDate();
  if (m === 12 && d >= 26) return 'season.year_end';
  if (m === 1 && d <= 7) return 'season.new_year';
  if (m >= 3 && m <= 5) return 'season.spring';
  if (m >= 6 && m <= 8) return 'season.summer';
  if (m >= 9 && m <= 11) return 'season.autumn';
  return 'season.winter';
}

// ── API helpers ──

export function fetchCompanionLines(character: string, signal?: AbortSignal) {
  return api<CompanionLinesPayload>(`/api/companion/lines?character=${encodeURIComponent(character)}`, signal ? { signal } : {});
}

export function addCompanionLine(character: string, scene: string, text: string, face?: Face, motion?: Motion) {
  return api<CompanionLineItem>('/api/companion/lines', json('POST', { character, scene, text, ...(face ? { face } : {}), ...(motion ? { motion } : {}) }));
}

export function deleteCompanionLine(id: string) {
  return api<void>(`/api/companion/lines/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export function useCompanionLines(character: string, ids: string[]) {
  if (!ids.length) return Promise.resolve();
  return api<void>('/api/companion/lines/used', json('POST', { character, ids: ids.slice(0, 50) }));
}

export function makeCompanionLines(character: string, scene?: string) {
  return api<void>('/api/companion/lines/make', json('POST', { character, ...(scene ? { scene } : {}) }));
}

export function configureCompanionLines(character: string, generate: boolean) {
  return api<void>('/api/companion/lines/settings', json('PUT', { character, generate }));
}

export function fetchCompanionMoment(character: string, signal?: AbortSignal) {
  return api<CompanionMomentPayload>(`/api/companion/moment?character=${encodeURIComponent(character)}`, signal ? { signal } : {});
}

export function markCompanionSeen(character: string) {
  return api<void>('/api/companion/seen', json('POST', { character }));
}
