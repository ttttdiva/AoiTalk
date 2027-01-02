import { basePath, json } from '../../platform';
import { type Account, IntegrationError } from './account';
import { driveConnections, driveProof, driveState, loopbackWeb, type DriveService } from './drive-return';

export const services = {
  calendar: {title:'Google カレンダー', root:'/api/google-calendar', source:'aoitalk-google-calendar'},
  webex: {title:'Webex', root:'/api/webex', source:'aoitalk-webex'},
  drive: {title:'Google Drive', root:driveConnections.drive.root, source:driveConnections.drive.source},
  'drive-documents': {title:'Google Drive（スキャン書類）', root:driveConnections['drive-documents'].root,
    source:driveConnections['drive-documents'].source},
};
export type Service = keyof typeof services;
const driveOf = (service:Service) => service in driveConnections ? driveConnections[service as DriveService] : undefined;
const googleCallback = '/api/google-calendar/oauth/callback';

function unsafe(): never {
  throw new IntegrationError('連携先または戻り先のURLが一致しません。サーバーの連携設定を確認してください。');
}
function parse(raw: string) {
  if (typeof raw !== 'string' || !raw || /[\s\\#]/.test(raw)) return unsafe();
  let url: URL;
  try { url = new URL(raw); } catch { return unsafe(); }
  if (url.username || url.password) return unsafe();
  return url;
}
function one(url:URL, key:string) {
  const values = url.searchParams.getAll(key);
  return values.length === 1 && values[0] ? values[0] : unsafe();
}

/** Only the registered provider may open. Never derive a callback origin from a message. */
export function authorization(service: Service, raw: string, configured?: string|null) {
  const url = parse(raw);
  const provider = service === 'webex' ? 'https://webexapis.com/v1/authorize' : 'https://accounts.google.com/o/oauth2/v2/auth';
  if (url.origin + url.pathname !== provider || one(url,'response_type') !== 'code') return unsafe();
  one(url,'client_id');
  const state = one(url,'state');
  const drive = driveOf(service);
  if (drive && !driveState(drive, state)) return unsafe();
  const redirect = one(url,'redirect_uri');
  const callback = parse(redirect);
  if (callback.search || callback.href !== redirect) return unsafe();
  const paths = drive?.callbacks ?? [services[service].root + '/oauth/callback'];
  const local = service !== 'webex' && location.origin === loopbackWeb &&
    redirect === 'http://127.0.0.1:3000' + googleCallback;
  if (!local) {
    const home = service === 'webex' ? configured : location.origin;
    const secure = callback.protocol === 'https:' ||
      (callback.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(callback.hostname));
    if (!secure || callback.origin !== home) return unsafe();
    if (!paths.some(path => callback.pathname === basePath()+path)) return unsafe();
  }
  return {url:url.href, state, origin:drive ? location.origin : callback.origin, local};
}

export function authorize(
  account: Account, service:Service, configured:string|null|undefined, signal:AbortSignal, options?:object,
) {
  const windowRef = window.open('about:blank','_blank','popup=yes,width=560,height=740');
  if (!windowRef) throw new IntegrationError('認証画面を開けません。ポップアップを許可してから再度お試しください。');
  const provider = services[service];
  const drive = driveOf(service);
  const body = service === 'calendar' ? {platform:'web'} : options;
  return new Promise<boolean|null>((resolve,reject) => {
    let completed = false;
    let ready = false;
    let destination:ReturnType<typeof authorization> | undefined;
    function finish(success:boolean|null, error?:unknown) {
      if (completed) return;
      completed = true;
      clearInterval(poll);
      clearTimeout(timeout);
      window.removeEventListener('message', receive);
      signal.removeEventListener('abort', abort);
      try { if (!windowRef!.closed) windowRef!.close(); } catch { /* Browser already ended the flow. */ }
      if (error === undefined) resolve(success);
      else reject(error);
    }
    const abort = () => finish(null,new IntegrationError('接続を中止しました。最新の状態を確認してください。'));
    function receive(event:MessageEvent) {
      if (completed || !destination || event.source !== windowRef || event.origin !== destination.origin ||
          event.data?.source !== provider.source || !account.active()) return;
      if (drive && destination.local && event.data.stage === 'ready' && !ready) {
        ready = true;
        const callback = destination;
        void account.verify().then(() => driveProof(account.actor, callback.state)).then(proof => {
          if (!completed && account.active() && !windowRef!.closed) {
            windowRef!.postMessage({source:provider.source, stage:'confirm', proof}, callback.origin);
          }
        }).catch(error => finish(null,error));
        return;
      }
      if (typeof event.data.success !== 'boolean') return;
      // Never display message fields as account data. Even success is tentative
      // until verified through this user's own authenticated settings endpoint.
      finish(event.data.success);
    }
    const poll = setInterval(() => { if (windowRef.closed) finish(null); }, 500);
    const timeout = setTimeout(() => finish(null,new IntegrationError('認証の有効時間が過ぎました。接続状態を確認してください。')), 600_000);
    signal.addEventListener('abort',abort,{once:true});
    window.addEventListener('message',receive);
    void account.request<{authorization_url:string}>(provider.root + '/connect',
      body ? {...json('POST',body),signal} : {method:'POST',signal}).then(reply => {
      if (completed || signal.aborted || !account.active() || windowRef.closed) return finish(null);
      destination = authorization(service,reply.authorization_url,configured);
      windowRef.location.replace(destination.url);
    }).catch(error => finish(null,error));
  });
}
