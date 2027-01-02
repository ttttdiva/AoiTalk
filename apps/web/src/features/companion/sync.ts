import { api, ApiError, basePath, json, sessionSignal } from '../../platform';
import { EDGE } from './space';
import { advanceLife, createLife, restoreLife, WORK_LIMIT, type Life } from './life';

export type Room = {
  life: Life;
  scene: 'home' | 'sea' | 'night' | 'plain';
  gift: 'none' | 'tea' | 'flower' | 'plush';
  light: 'auto' | 'day' | 'evening' | 'night';
  weather: 'auto' | 'clear' | 'rain' | 'snow';
  decor: Record<string, { x: number; z: number }>;
};

type Snapshot = { revision: number; base: Room; state: Room; dirty: boolean };
type Reply = { companion_owner?: string; settings?: { companion_rooms?: Record<string, { revision: number; state: Room }> } };
const path = '/api/users/me/settings';
const home = 'hime.home';
const furniture = ['desk', 'sofa', 'shelf', 'plant', 'frame'];
class WorkCapacityError extends Error {}

// A merge base records exactly the acknowledged works and activity. Simulating
// elapsed time here would mistake a work created by another client for a local deletion.
export function decodeRoom(value: Partial<Room>, now: number): Room {
  const saved = value.life?.updatedAt;
  const at = typeof saved === 'number' && Number.isSafeInteger(saved) && saved >= 0 ? Math.min(saved, now) : now;
  const decor: Room['decor'] = {};
  for (const key of furniture) {
    const p = value.decor?.[key];
    if (p && Number.isFinite(p.x) && Number.isFinite(p.z)) {
      decor[key] = { x: Math.max(-EDGE, Math.min(EDGE, p.x)), z: Math.max(0, Math.min(500, p.z)) };
    }
  }
  return {
    life: restoreLife(value.life, at),
    scene: value.scene && ['home', 'sea', 'night', 'plain'].includes(value.scene) ? value.scene : 'home',
    gift: value.gift && ['none', 'tea', 'flower', 'plush'].includes(value.gift) ? value.gift : 'none',
    light: value.light && ['auto', 'day', 'evening', 'night'].includes(value.light) ? value.light : 'auto',
    weather: value.weather && ['auto', 'clear', 'rain', 'snow'].includes(value.weather) ? value.weather : 'auto',
    decor,
  };
}

function resume(room: Room, now: number): Room {
  return { ...room, life: advanceLife(room.life, now, false) };
}

// Reapply only edits made since the acknowledged revision. A concurrent change to the
// same setting wins remotely. A deleted work must not reappear from an idle window.
function reconcile(base: Room, local: Room, remote: Room): Room {
  const next = { ...remote, decor: { ...remote.decor } };
  for (const key of ['scene', 'gift', 'light', 'weather'] as const) {
    if (base[key] === remote[key]) Object.assign(next, { [key]: local[key] });
  }
  for (const key of furniture) {
    const before = base.decor[key], other = remote.decor[key], mine = local.decor[key];
    if (before?.x !== other?.x || before?.z !== other?.z) continue;
    if (mine) next.decor[key] = mine;
    else delete next.decor[key];
  }
  const old = new Set(base.life.works.map(w => w.id));
  const kept = new Set(local.life.works.map(w => w.id));
  const works = new Map(remote.life.works.filter(w => !old.has(w.id) || kept.has(w.id)).map(w => [w.id, w]));
  for (const work of local.life.works) {
    if (!old.has(work.id) && !works.has(work.id)) works.set(work.id, work);
  }
  if (works.size > WORK_LIMIT) throw new WorkCapacityError();
  const mineChanged = local.life.activity !== base.life.activity;
  const life = mineChanged && remote.life.activity === base.life.activity ? local.life : remote.life;
  next.life = { ...life, works: [...works.values()].sort((a, b) => b.createdAt - a.createdAt) };
  return next;
}

function changed(left: Room, right: Room) {
  return left.scene !== right.scene || left.gift !== right.gift || left.light !== right.light ||
    left.weather !== right.weather || left.life.activity !== right.life.activity ||
    JSON.stringify(left.decor) !== JSON.stringify(right.decor) ||
    JSON.stringify(left.life.works) !== JSON.stringify(right.life.works);
}

export function connectRoom(owner: string, receive: (room: Room) => void, status: (message: string) => void) {
  const key = JSON.stringify(['aoitalk:companion:1', basePath(), owner, home]);
  const identity = sessionSignal();
  let closed = false, busy = false, refresh = true, supported = false, stored = false;
  let timer: number | undefined;
  let failedRevision: number | undefined;
  let checkpoint = Date.now();
  let pendingClock: Room | undefined;
  const report = (message: string) => { if (!closed && !identity.aborted) status(message); };
  const display = () => {
    pendingClock = undefined;
    if (!closed && !identity.aborted) receive(snapshot.state);
  };

  function read(): Snapshot | undefined {
    if (!owner) return;
    try {
      const raw = JSON.parse(localStorage.getItem(key) || 'null') as Snapshot | null;
      if (!raw?.state || !raw.base || !Number.isSafeInteger(raw.revision) || raw.revision < 0) return;
      const now = Date.now();
      return {
        revision: raw.revision, base: decodeRoom(raw.base, now),
        state: resume(decodeRoom(raw.state, now), now), dirty: raw.dirty === true,
      };
    } catch { return; }
  }

  const empty: Room = { life: createLife(checkpoint), scene: 'home', gift: 'none', light: 'auto', weather: 'auto', decor: {} };
  const local = read();
  stored = !!local;
  let snapshot: Snapshot = local ?? { revision: 0, base: empty, state: empty, dirty: false };

  function cache() {
    if (!owner || identity.aborted) return;
    try {
      localStorage.setItem(key, JSON.stringify(snapshot));
      stored = true;
    } catch { stored = false; }
  }

  function accept(revision: number, room: Room) {
    if (revision < snapshot.revision) throw new Error('stale revision');
    const restored = snapshot.dirty ? reconcile(snapshot.base, snapshot.state, room) : room;
    const state = resume(restored, Date.now());
    snapshot = { revision, base: room, state, dirty: changed(state, room) };
    cache();
    display();
  }

  function schedule(ms: number) {
    if (timer !== undefined || closed || identity.aborted) return;
    timer = window.setTimeout(() => { timer = undefined; void synchronize(); }, ms);
  }

  async function synchronize() {
    if (busy || !owner || identity.aborted) return;
    busy = true;
    try {
      if (refresh || !supported) {
        refresh = false;
        supported = false;
        const reply = await api<Reply>(path);
        if (identity.aborted) return;
        if (reply.companion_owner !== owner || !reply.settings) {
          report(stored ? '端末に保存' : '同期未対応');
          return;
        }
        const rooms = reply.settings.companion_rooms;
        if (rooms !== undefined && (!rooms || typeof rooms !== 'object' || Array.isArray(rooms))) throw new Error('invalid rooms');
        const entry = rooms?.[home];
        if (failedRevision === (entry?.revision ?? 0)) {
          failedRevision = undefined;
          throw new Error('revision did not advance');
        }
        failedRevision = undefined;
        if (entry !== undefined) {
          if (!entry?.state || typeof entry.state !== 'object' || Array.isArray(entry.state) || !Number.isSafeInteger(entry.revision) || entry.revision <= 0) {
            throw new Error('invalid room');
          }
          if (entry.revision !== snapshot.revision) accept(entry.revision, decodeRoom(entry.state, Date.now()));
        } else if (snapshot.revision > 0) throw new Error('missing room');
        supported = true;
      }
      if (snapshot.dirty) {
        const sent = snapshot;
        const reply = await api<Reply>(path, {
          ...json('PATCH', {
            expected_companion_owner: owner,
            expected_companion_revision: sent.revision,
            companion_rooms: { [home]: { state: sent.state } },
          }),
          keepalive: true,
        });
        if (identity.aborted) return;
        const entry = reply.settings?.companion_rooms?.[home];
        if (reply.companion_owner !== owner || entry?.revision !== sent.revision + 1 || !entry.state) {
          throw new Error('unconfirmed room');
        }
        if (snapshot.revision < entry.revision) {
          snapshot = { revision: entry.revision, base: sent.state, state: snapshot.state, dirty: changed(sent.state, snapshot.state) };
          cache();
        }
        if (snapshot.dirty) {
          if (closed) {
            // A final edit arrived while the previous save was in flight.
            busy = false;
            await synchronize();
          } else schedule(400);
          return;
        }
      }
      report('同期済み');
    } catch (error) {
      supported = false;
      if (error instanceof ApiError && error.status === 409) {
        failedRevision = snapshot.revision;
        report('変更を照合中');
        schedule(500);
      } else if (error instanceof WorkCapacityError) {
        report('作品の保存上限です');
      } else {
        report(stored ? '端末に保存・同期待ち' : '同期できません');
      }
    } finally {
      busy = false;
      if (refresh) schedule(100);
    }
  }

  function reload() {
    if (closed || identity.aborted) return;
    refresh = true;
    void synchronize();
  }
  function storage(event: StorageEvent) {
    if (event.key !== key || identity.aborted) return;
    const other = read();
    if (!other || other.revision < snapshot.revision) return;
    try {
      if (snapshot.dirty) {
        const state = reconcile(snapshot.base, snapshot.state, other.state);
        snapshot = { ...other, state, dirty: other.dirty || changed(state, other.base) };
      } else snapshot = other;
      display();
      if (snapshot.dirty) schedule(1000);
      else report('同期済み');
    } catch { report('作品の保存上限です'); }
  }
  function flushClock() {
    if (!pendingClock || pendingClock.life.updatedAt <= snapshot.state.life.updatedAt) return;
    snapshot = { ...snapshot, state: pendingClock, dirty: true };
    pendingClock = undefined;
    cache();
  }
  function visibility() {
    if (document.hidden) {
      flushClock();
      void synchronize();
    }
    else reload();
  }
  function close() {
    if (closed) return;
    closed = true;
    if (!identity.aborted) flushClock();
    window.clearTimeout(timer);
    window.removeEventListener('focus', reload);
    window.removeEventListener('online', reload);
    window.removeEventListener('storage', storage);
    document.removeEventListener('visibilitychange', visibility);
    identity.removeEventListener('abort', close);
    if (snapshot.dirty) void synchronize();
  }
  function save(room: Room) {
    if (closed || identity.aborted || !owner) return;
    const now = Date.now();
    if (now - checkpoint < 60_000 && !changed(snapshot.state, room)) {
      pendingClock = room;
      return;
    }
    pendingClock = undefined;
    checkpoint = now;
    snapshot = { ...snapshot, state: room, dirty: true };
    cache();
    report(stored ? '端末に保存' : '未保存');
    schedule(600);
  }

  if (!local) cache();
  display();
  window.addEventListener('focus', reload);
  window.addEventListener('online', reload);
  window.addEventListener('storage', storage);
  document.addEventListener('visibilitychange', visibility);
  identity.addEventListener('abort', close);
  void synchronize();
  return { save, close, reload };
}
