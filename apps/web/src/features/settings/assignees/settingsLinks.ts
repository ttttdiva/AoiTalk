import { createMemo } from 'solid-js';

import { api, type ScreenProps } from '../../../platform';
import { createQuery } from '../../operations/async';
import { media, mediaItem } from '../../apps/opportunities/business';
import { segment, type Destination, type Schema } from '../../operations/domain';
import { mediaLabels, scopeFor, type Account, type Platform, type Scope } from '../../apps/sns/media';
import type { Workspace } from '../../apps/sns/generation';
import type { Tone } from '../../operations/parts';

export type Connection = Schema['ConnectionResponse'];
export type Credential = Schema['MediaCredentialResponse'];
type Persona = Schema['PersonaSummaryResponse'];

const services: Record<string, string> = { crowdworks: 'CrowdWorks', ...mediaLabels };
export const serviceName = (key: string) => services[key.toLowerCase()] ?? key;
export const isPlatform = (key: string): key is Platform => Object.hasOwn(mediaLabels, key);
export type LinkState = readonly [string, Tone];

/** 連携先そのものの状態。CrowdWorksは、ブラウザのログインをそのまま使う。 */
export function connectionState(row: Connection): LinkState {
  switch (row.auth_status) {
    case 'verified': case 'connected': case 'active': case 'browser_session': return ['連携中', 'ok'];
    case 'pending': return ['確認中', 'wait'];
    case 'expired': case 'revoked': case 'invalid': case 'error': case 'disconnected': case 'key_unavailable': return ['要再ログイン', 'bad'];
    case 'disabled': return ['無効', undefined];
    default: return ['未確認', undefined];
  }
}
/** まだ本人のアカウントを登録していない枠。 */
export const placeholder = (row: Account) => row.account_ref.startsWith('sns-v6:');
export function accountState(row: Account, credential: Credential | null | undefined): LinkState {
  if (placeholder(row)) return ['未登録', undefined];
  if (credential) return ({
    verified: ['連携中', 'ok'], verification_pending: ['確認中', 'wait'], invalid: ['要再ログイン', 'bad'], key_unavailable: ['要再ログイン', 'bad'],
    disabled: ['無効', undefined], unsupported: ['未対応', undefined],
  } as const satisfies Record<Credential['status'], LinkState>)[credential.status];
  if (credential === undefined) return ['確認中', undefined];
  return row.connection_id ? ['端末と接続', 'ok'] : ['未連携', undefined];
}
export const accountName = (row: Account) => placeholder(row) || row.platform === 'youtube' ? row.current_revision.display_name : row.account_ref;
export const workspaceState = (row: Workspace): LinkState => row.status === 'verified' ? ['連携中', 'ok'] : row.status === 'configured' ? ['登録済み', undefined] : ['使用終了', undefined];

const url = '/api/operations/connections';
/** 外部連携の一覧。SNSのアカウントに付いている連携先は、アカウントの行にまとめる。 */
export function createLinks(screen: () => ScreenProps, detail: () => boolean) {
  const connections = createQuery<Connection[]>(() => url + '?limit=100');
  const accounts = createQuery<Account[]>(() => media + '/platform-accounts?limit=100');
  const workspaces = createQuery<Workspace[]>(() => media + '/generation-workspaces?limit=100');
  const people = createQuery<Persona[]>(() => detail() ? media + '/personas?limit=100' : undefined);
  const projects = createQuery<{ projects: Destination[] }>(() => detail() ? '/api/projects' : undefined);
  const mine = createMemo(() => (accounts.data() ?? []).filter(row => row.owner_user_id === screen().user?.id));
  const spaces = createMemo(() => (workspaces.data() ?? []).filter(row => row.owner_user_id === screen().user?.id));
  const wanted = createMemo(() => mine().filter(row => !placeholder(row)).map(row => row.id).sort().join());
  const credentials = createQuery<Record<string, Credential | null>>(() => wanted() ? '#' + wanted() : undefined, async (key, signal) =>
    Object.fromEntries(await Promise.all(key.slice(1).split(',').map(async id => [id, await api<Credential | null>(mediaItem('platform-accounts', id) + '/credential', { signal })] as const))));
  const plain = createMemo(() => { const used = new Set((accounts.data() ?? []).map(row => row.connection_id)); return (connections.data() ?? []).filter(row => !used.has(row.id)); });
  const scopeOf = (row: Account): Scope | undefined => {
    const person = people.data()?.find(item => item.id === row.persona_id && item.owner_user_id === screen().user?.id);
    try { return person && scopeFor(person); } catch { return undefined; }
  };
  const projectName = (id?: string | null) => !id ? '個人' : projects.data()?.projects.find(row => row.id === id)?.name ?? 'プロジェクト名を取得できません';
  return {
    connections, accounts, workspaces, people, projects, credentials, mine, spaces, plain, scopeOf, projectName,
    ready: () => !!connections.data() && !!accounts.data() && !!workspaces.data(),
    busy: () => connections.busy() || accounts.busy() || workspaces.busy(),
    error: () => connections.error() || accounts.error() || workspaces.error(),
    credential: (row: Account) => credentials.data()?.[row.id],
    reload: () => { void connections.reload(); void accounts.reload(); void workspaces.reload(); void credentials.reload(); void people.reload(); },
  };
}
export type Links = ReturnType<typeof createLinks>;
export function linkSummary(links: Links) {
  if (!links.ready()) return '';
  const used = links.mine().filter(row => !placeholder(row));
  const count = links.plain().length + used.length + links.spaces().filter(row => row.status !== 'unavailable').length;
  const bad = links.plain().filter(row => connectionState(row)[1] === 'bad').length + used.filter(row => accountState(row, links.credential(row))[1] === 'bad').length;
  return count + '件' + (bad ? ' · ' + bad + '件は使えません' : '');
}
export const connectionPath = (id: string) => url + '/' + segment(id);
export const connectionsPath = url;
