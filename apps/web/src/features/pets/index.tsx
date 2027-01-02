import { createContext, createEffect, createMemo, createSignal, onSettled, Show, useContext } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { api, ApiError, request, type Capabilities } from '../../platform';
import { DEFAULT_PREFERENCES, normalizePreferences, type PetPreferences, type StoredPet } from '../../../../../frontend/src/lib/pets/codex-pet';
import { loadPetPreferences, savePetPreferences } from '../../../../../frontend/src/lib/pets/pet-preferences';
import { parseServerPet, PET_IMAGE_LIMIT, PET_REFRESH_MS, type ServerPet } from '../../../../../frontend/src/lib/pets/pet-server-contract';
import { Overlay } from './Overlay';

const path = '/api/pets';
type Registration = { pet: unknown };
type Session = ReturnType<typeof createSession>;
const Context = createContext<() => Session | undefined>(() => undefined);
export const usePet = () => useContext(Context);

function createSession(actor: string) {
  const controller = new AbortController();
  const {signal} = controller;
  let pending: AbortController | undefined;
  let saving = false;
  const [phase,setPhase] = createSignal('idle');
  const [prefs,setPrefs] = createSignal<PetPreferences>({...DEFAULT_PREFERENCES,enabled:false});
  const [registration,setRegistration] = createSignal<ServerPet | null>();
  const [image,setImage] = createSignal<Blob>();
  const [legacy,setLegacy] = createSignal<StoredPet | null>(null);
  const [editing,setEditing] = createSignal(false);
  const [busy,setBusy] = createSignal(false);
  const [error,setError] = createSignal('');
  const [conflict,setConflict] = createSignal(false);
  const [warning,setWarning] = createSignal('');
  const [connected,setConnected] = createSignal(false);
  let loadedRevision = '';
  function restore() {
    try {
      setPrefs(loadPetPreferences(actor) ?? {...DEFAULT_PREFERENCES,enabled:false});
    } catch { setWarning('表示設定を読み込めませんでした。'); }
  }
  restore();
  window.addEventListener('storage', e => {
    if (!e.key || e.key === 'aoitalk-pet-view-v1:'+encodeURIComponent(actor)) restore();
  },{signal});
  function change(patch: Partial<PetPreferences>) {
    if (signal.aborted) return;
    const next = normalizePreferences({...prefs(),...patch});
    setPrefs(next);
    try { savePetPreferences(actor,next); setWarning(''); }
    catch { setWarning('表示設定はこの画面だけに適用されます。'); }
  }
  function clear() {
    loadedRevision = '';
    setImage(undefined);
    setRegistration(undefined);
    setConnected(false);
  }
  function stop() {
    pending?.abort();
    pending = undefined;
    clear();
  }
  async function reload() {
    if (saving || signal.aborted) return;
    pending?.abort();
    const read = pending = new AbortController();
    try {
      const result = await api<Registration>(path,{signal:read.signal});
      if (read.signal.aborted) return;
      const next = parseServerPet(result.pet);
      if (!next || next.revision !== loadedRevision) {
        setImage(undefined);
        loadedRevision = '';
      }
      setRegistration(next);
      setConnected(true);
      if (next && !loadedRevision) {
        const reply = await request(path+'/image?revision='+encodeURIComponent(next.revision),{signal:read.signal});
        const blob = await reply.blob();
        if (read.signal.aborted) return;
        if (blob.type !== 'image/png' || !blob.size || blob.size > PET_IMAGE_LIMIT) throw new Error();
        loadedRevision = next.revision;
        setImage(blob);
      }
      setError('');
    } catch {
      if (!read.signal.aborted) {
        clear();
        setError('ペットを読み込めません。');
      }
    } finally { if (pending === read) pending = undefined; }
  }
  function settings() {
    setEditing(true);
    void import('../../../../../frontend/src/lib/pets/pet-storage').then(store => store.loadPet(actor))
      .then(value => { if (!signal.aborted) setLegacy(value); }).catch(() => { /* Local storage is optional. */ });
    return () => setEditing(false);
  }
  async function save(action: 'import'|'migrate'|'delete', expected: string|null, files: File[] = []) {
    if (!connected() || saving || signal.aborted) return;
    const previous = registration();
    if (previous === undefined || (action === 'migrate' && (expected || !legacy())) ||
        (action === 'delete' && !expected)) return;
    if ((previous?.revision ?? null) !== expected) {
      setConflict(true);
      return;
    }
    saving = true;
    pending?.abort();
    setBusy(true);
    setConflict(false);
    setError('');
    try {
      const headers = new Headers({'x-aoitalk-pet':'1'});
      if (expected) headers.set('if-match','"'+expected+'"');
      else headers.set('if-none-match','*');
      if (action === 'delete') {
        await api(path,{method:'DELETE',headers,signal});
        if (signal.aborted) return;
        change({enabled:false});
      } else {
        const imported = action === 'migrate' ? legacy()! :
          await (await import('../../../../../frontend/src/lib/pets/pet-archive')).importPetFiles(files);
        signal.throwIfAborted();
        const form = new FormData();
        form.append('manifest',JSON.stringify(imported.manifest));
        form.append('image',imported.image,'sprite');
        const result = await api<Registration>(path,{method:'PUT',body:form,headers,signal});
        if (signal.aborted || !parseServerPet(result.pet)) throw new Error();
        change({enabled:true});
        if (action === 'migrate') {
          setLegacy(null);
          await import('../../../../../frontend/src/lib/pets/pet-storage').then(store => store.savePet(actor,null)).catch(() => {});
        }
      }
      clear();
      saving = false;
      await reload();
    } catch (reason) {
      if (signal.aborted) return;
      if (reason instanceof ApiError && reason.status === 412) {
        // Reload the winning revision, never replay an operation against it.
        setConflict(true);
        clear();
        saving = false;
        await reload();
      } else setError(reason instanceof Error && reason.message || 'ペットを更新できませんでした。');
    } finally { saving = false; setBusy(false); }
  }
  return { actor, phase, setPhase, prefs, change, image, registration, connected, legacy, busy, editing, settings, error, warning, conflict,
    save, reload, stop, dispose() { controller.abort(); stop(); } };
}

export function PetProvider(props: {
  actor:string; capabilities:Capabilities|undefined; online:boolean; children:JSX.Element;
}) {
  const actor = createMemo(() => import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' &&
    props.capabilities?.profile === 'personal' && props.capabilities.features.entertainment === true ? props.actor : '');
  const [session,setSession] = createSignal<Session>();
  const current = createMemo(() => session()?.actor === actor() ? session() : undefined);
  createEffect(actor, id => {
    const value = id ? createSession(id) : undefined;
    setSession(value);
    return () => value?.dispose();
  });
  const watching = createMemo(() => {
    const state = current();
    return props.online && state && (state.prefs().enabled || state.editing()) ? state : undefined;
  });
  createEffect(watching, state => {
    if (!state) return;
    const refresh = () => { if (!document.hidden) void state.reload(); };
    refresh();
    const timer = window.setInterval(refresh,PET_REFRESH_MS);
    document.addEventListener('visibilitychange',refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange',refresh);
      state.stop();
    };
  });
  return <Context value={current}>
    {props.children}
    <Show when={current()} keyed>{state =>
      <Show when={props.online && state.prefs().enabled && state.image()} keyed>{image =>
        <Overlay image={image} label={state.registration()?.manifest.displayName ?? 'ペット'}
          phase={state.phase()} prefs={state.prefs()} change={state.change}/>}
      </Show>}
    </Show>
  </Context>;
}

export function PetSettingsScope(props: {children: (state: Session) => JSX.Element}) {
  const pet = usePet();
  return <Show when={pet()} keyed>{state => {
    onSettled(() => {
      const close = state.settings();
      return () => { close(); };
    });
    return props.children(state);
  }}</Show>;
}
