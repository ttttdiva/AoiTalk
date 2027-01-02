import type { components } from '../../openapi';
import { api, ApiError, json } from '../../platform';

type Schemas = components['schemas'];
export type Run = Schemas['AppRunView'];
export type Descriptor = Schemas['AppActionDescriptor'];
export type Declaration = Schemas['AppRuntimeResponse'];
export type Node = Schemas['AppUiNode'];
export type Artifact = Schemas['AppRunFileResponse'];
export type Scope = {user: string; app: string; project: string};

export const terminal = (run: Run) => ['succeeded','failed','blocked','cancelled'].includes(run.status);
export const endpoint = (scope: Scope, tail: string, params:Record<string,string> = {}) => {
  const query = new URLSearchParams(params);
  if (scope.project) query.set('project_id', scope.project);
  return '/api/apps/' + encodeURIComponent(scope.app) + tail + (query.size ? '?' + query : '');
};

// A receipt is intentionally limited to a random operation key. Never persist input or credentials.
const live = new Map<string,string>();
function storageKey(scope: Scope, action: string) {
  return ['aoitalk-action',scope.user,scope.app,scope.project,action].map(encodeURIComponent).join(':');
}
export function pending(scope: Scope, action: string) {
  const scopeKey = storageKey(scope, action);
  try { return localStorage.getItem(scopeKey) || live.get(scopeKey); }
  catch { return live.get(scopeKey); }
}
function writeKey(scope:Scope, action:string, key:string) {
  const scopeKey = storageKey(scope, action);
  try { localStorage.setItem(scopeKey,key); }
  catch { live.set(scopeKey,key); }
}
export function clearKey(scope:Scope, action:string, key:string) {
  if (pending(scope,action) !== key) return;
  const scopeKey = storageKey(scope, action);
  live.delete(scopeKey);
  try { localStorage.removeItem(scopeKey); } catch { /* Restricted storage */ }
}

export function validateRun(scope:Scope, run:Run, action?:string, key?:string) {
  if (!run?.id || run.app_id !== scope.app || (run.project_id ?? '') !== scope.project ||
      action && run.action_id !== action || key && run.idempotency_key !== key) {
    throw new ApiError(502, '実行結果の対象を確認できません。');
  }
  if (terminal(run)) clearKey(scope,run.action_id,run.idempotency_key);
  return run;
}

export async function reconcile(scope: Scope, action: string, key: string, signal: AbortSignal) {
  const path = endpoint(scope,'/runs',{ limit:'1', idempotency_key:key });
  const { runs } = await api<{runs:Run[]}>(path,{signal});
  const match = runs.find(run => run.idempotency_key === key);
  return match && validateRun(scope,match,action,key);
}

export async function submit(scope: Scope, action: Descriptor, input: Record<string,unknown>, signal: AbortSignal) {
  const id = action.action_id;
  // Keep navigation, concurrent tab submits and response loss separate from a successful terminal run.
  async function send() {
    signal.throwIfAborted();
    if (!action.available || pending(scope,id)) {
      throw new ApiError(409, '前回の実行状況を確認してください。');
    }
    const key = crypto.randomUUID();
    writeKey(scope,id,key);
    const path = '/actions/' + encodeURIComponent(id);
    let sent = false;
    try {
      const prepared = Object.create(null) as Record<string,unknown>;
      for (const [name,value] of Object.entries(input)) {
        if (!(value instanceof File)) { prepared[name] = value; continue; }
        const form = new FormData();
        form.append('file', value, value.name);
        const file = await api<Schemas['AppRunFileUploadResponse']>(endpoint(scope,path+'/files'),
          {method:'POST', body:form, signal, timeoutMs:0});
        if (!file.id || !file.filename || !file.content_type || file.size_bytes !== value.size ||
            !/^[0-9a-f]{64}$/i.test(file.sha256)) throw new ApiError(502, '入力ファイルを検証できませんでした。');
        prepared[name] = {
          file_id:file.id, filename:file.filename, content_type:file.content_type, size_bytes:file.size_bytes, sha256:file.sha256,
        };
      }
      signal.throwIfAborted();
      sent = true;
      const result = await api<Schemas['AppActionRunResponse']>(endpoint(scope,path+'/runs'), {
        ...json('POST',{input:prepared}), headers:{'Content-Type':'application/json','Idempotency-Key':key}, signal,
      });
      return validateRun(scope,result.run,id,key);
    } catch (reason) {
      if (!sent || reason instanceof ApiError && [400,401,403,404,422,429].includes(reason.status)) clearKey(scope,id,key);
      throw reason;
    }
  }

  if (!navigator.locks) return send();
  return navigator.locks.request(storageKey(scope,id), {ifAvailable:true}, lock => {
    if (!lock) throw new ApiError(409,'別のタブで実行中です。');
    return send();
  });
}
