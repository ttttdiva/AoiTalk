import { createSignal, onSettled } from 'solid-js';
import { api, json } from '../../platform';
import type { Workspace } from './model';

const path='/api/users/me/settings';
type Key = 'calendar_view'|'reports_view';

// Never send back the entire user-settings document. Keep settings that
// belong to other clients, and serialize edits made during a slow request.
export function usePeriodPreferences<T extends object>(ctx:()=>Workspace,key:Key,restore:(value:T)=>void) {
  type Reply = {settings?:Partial<Record<Key,T>>};
  const [warning,setWarning] = createSignal('');
  let actor: string | undefined;
  let previous: T | undefined;
  let changes: Partial<T> = {};
  let writing = false, revision = 0, disposed = false;
  const valid = () => !disposed && !!actor && ctx().user?.id === actor;
  async function persist() {
    if (!valid() || !previous || writing || !ctx().online) return;
    writing = true;
    try {
      let writingRevision;
      do {
        writingRevision = revision;
        const next = {...previous,...changes};
        const response = await api<Reply>(path,json('PATCH',{[key]:next}));
        if (!valid()) return;
        if (!response?.settings?.[key]) throw new Error('missing display preferences');
        setWarning('');
      } while (writingRevision !== revision);
    } catch {
      if (valid()) setWarning('表示設定を保存できませんでした。');
    } finally { writing = false; }
  }
  onSettled(() => {
    actor = ctx().user?.id;
    const controller = new AbortController();
    if (actor) void api<Reply>(path,{signal:controller.signal}).then(response => {
      if (!valid() || !response?.settings) return;
      const saved = response.settings[key];
      if (saved != null && (typeof saved !== 'object' || Array.isArray(saved))) throw new Error('invalid settings');
      previous = saved ?? {} as T;
      if (revision) void persist();
      else if (saved) restore(saved);
    }).catch(() => { if (valid()) setWarning('表示設定を取得できなかったため、既定の表示を使います。'); });
    return () => { disposed = true; controller.abort(); };
  });
  function save(value:Partial<T>) {
    changes = {...changes,...value};
    revision++;
    void persist();
  }
  return {save,warning};
}
