import { api, basePath, json } from '../../platform';

export const loopbackWeb = 'http://127.0.0.1:3002';
const calendarCallback = '/api/google-calendar/oauth/callback';
const healthRoot = '/api/personal-health-drive';

/** The owner-bound Google Drive connections. Each keeps its own state prefix,
 * return query and message source so one flow can never finish the other. */
export const driveConnections = {
  drive: {
    root: healthRoot, source: 'aoitalk-health-drive', prefix: 'health-drive.', query: 'health_drive', page: 'drive',
    callbacks: [healthRoot + '/oauth/callback', calendarCallback],
  },
  'drive-documents': {
    root: '/api/personal-documents/drive', source: 'aoitalk-document-drive', prefix: 'document-drive.',
    query: 'document_drive', page: 'drive-documents',
    callbacks: [healthRoot + '/oauth/callback', calendarCallback],
  },
};
export type DriveService = keyof typeof driveConnections;
export type DriveConnection = (typeof driveConnections)[DriveService];

/** The server accepts at most 150 characters for the whole state. */
export function driveState(connection: DriveConnection, state: string) {
  return state.length <= 150 && state.startsWith(connection.prefix) &&
    /^[A-Za-z0-9_-]+$/.test(state.slice(connection.prefix.length));
}

/** A one-use comparison for two same-origin windows. Neither the authorization
 * code, the original state nor the account identifier crosses postMessage. */
export async function driveProof(actor: string, state: string) {
  const bytes = new TextEncoder().encode(JSON.stringify([actor, state]));
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
}

export function relayDriveReturn(): boolean {
  const query = new URLSearchParams(location.search);
  if (location.pathname !== basePath() + '/settings') return false;
  const returned = Object.values(driveConnections).filter(connection => query.has(connection.query));
  const connection = returned[0];
  if (!connection) return false;
  const result = query.getAll(connection.query);
  const values = new URLSearchParams(location.hash.slice(1));
  const origin = location.origin;
  // Run before the router, identity read or any network request.
  history.replaceState(null, '', basePath() + '/#/settings/connections/' + connection.page);
  const parent: Window | null = window.opener;
  if (returned.length !== 1 || !parent || parent === window || parent.closed) return false;
  const finish = (success: boolean) => {
    parent.postMessage({source:connection.source, success}, origin);
    window.close();
  };
  if (result.length !== 1 || result[0] !== 'complete') {
    finish(result.length === 1 && result[0] === 'connected');
    return true;
  }
  const state = values.get('state') ?? '';
  const code = values.get('code') ?? '';
  if (origin !== loopbackWeb || !driveState(connection, state) ||
      !code || code.length > 4096 || values.get('error') || ['state','code','error'].some(k => values.getAll(k).length !== 1)) {
    finish(false);
    return true;
  }
  const timeout = window.setTimeout(() => { stop(); finish(false); }, 30_000);
  function stop() {
    window.clearTimeout(timeout);
    window.removeEventListener('message', receive);
  }
  function receive(event: MessageEvent) {
    if (event.source !== parent || event.origin !== origin || event.data?.source !== connection!.source ||
        event.data.stage !== 'confirm' || typeof event.data.proof !== 'string') return;
    stop();
    void complete(event.data.proof).then(finish, () => finish(false));
  }
  async function complete(proof: string) {
    const user = await api<{authenticated:boolean; user?:{id:string; password_reset_required?:boolean}}>('/api/v2/session');
    if (!user.authenticated || !user.user?.id || user.user.password_reset_required ||
        await driveProof(user.user.id, state) !== proof || parent?.closed) return false;
    const reply = await api<{connected:boolean}>(connection!.root + '/complete', json('POST', {state, code, error:null}));
    return reply.connected === true;
  }
  window.addEventListener('message', receive);
  parent.postMessage({source:connection.source, stage:'ready'}, origin);
  return true;
}
