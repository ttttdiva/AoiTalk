import { webcrypto } from 'node:crypto';
import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../../platform';
import {AccountService} from '../ConnectedAccounts';
import { driveProof, driveState, driveConnections, relayDriveReturn } from '../drive-return';
import { authorization } from '../oauth';

const reply = (data:unknown, status = 200) => Response.json(data,{status});
const user = {id:'owner-a',username:'a',display_name:'本人',role:'user',auth_source:'local' as const};
const settings = {
  configured:true,connected:true,email:'a@example.invalid',can_trash:true,folder_id:null as string|null,
  folder_name:null as string|null,archive_node_id:'archive' as string|null,archive_title:'書類' as string|null,
  recognition:'local',enabled:false,trash_enabled:false,last_sync_at:null,sync_status:'idle',
  stored:0,failed:0,waiting:0,excluded:0,trashed:0,
};
const app:ScreenProps = {user,capabilities:{profile:'personal',features:{}},
  route:{section:'settings',id:'connections',sub:'drive-documents'},online:true,navigate:vi.fn(),registerGuard:() => () => {}};
type Call = {path:string;method:string;body:unknown};
function api(handler:(call:Call) => Response | undefined) {
  const calls:Call[] = [];
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async (raw,init) => {
    const url = new URL(String(raw),location.origin);
    const call = {path:url.pathname.replace(/^\/at/,'') + url.search,method:init?.method || 'GET',
      body:typeof init?.body === 'string' ? JSON.parse(init.body) : undefined};
    calls.push(call);
    if (call.path === '/api/v2/session') return reply({authenticated:true,user:{id:user.id}});
    return handler(call) ?? reply({detail:'no fixture'},500);
  }));
  return calls;
}
const button = (name:string) => screen.getByRole('button',{name});
async function click(name:string) {
  await waitFor(() => expect(button(name)).toBeEnabled());
  fireEvent.click(button(name)); flush();
}
const oauthUrl = (callback:string, state:string) => 'https://accounts.google.com/o/oauth2/v2/auth?' +
  new URLSearchParams({client_id:'client',response_type:'code',state,redirect_uri:callback});

beforeEach(() => { history.replaceState(null,'','/at/#/settings/connections/drive-documents'); vi.stubGlobal('crypto',webcrypto); });
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); history.replaceState(null,'','/'); });

test('each Drive connection accepts only its own state and the registered callback', () => {
  const shared = location.origin + '/at/api/google-calendar/oauth/callback';
  expect(authorization('drive-documents',oauthUrl(shared,'document-drive.abc')).origin).toBe(location.origin);
  for (const [service,state] of [['drive-documents','health-drive.abc'],['drive','document-drive.abc'],
      ['drive-documents','document-drive.'],['drive-documents','document-drive.a b'],
      ['drive-documents','document-drive.' + 'a'.repeat(136)]] as const) {
    expect(() => authorization(service,oauthUrl(shared,state))).toThrow();
  }
  // Either connection may use the other registered redirect; the state prefix keeps them apart.
  expect(authorization('drive-documents',
    oauthUrl(location.origin + '/at/api/personal-health-drive/oauth/callback','document-drive.abc')).origin).toBe(location.origin);
  expect(() => authorization('drive-documents',
    oauthUrl('https://attacker.invalid/at/api/google-calendar/oauth/callback','document-drive.abc'))).toThrow();
  expect(driveState(driveConnections.drive,'health-drive.' + 'a'.repeat(137))).toBe(true);
  expect(driveState(driveConnections.drive,'health-drive.' + 'a'.repeat(138))).toBe(false);
});

test('the document return strips credentials before routing and answers with its own source', () => {
  const posted = vi.fn();
  const close = vi.spyOn(window,'close').mockImplementation(() => {});
  const fetcher = vi.fn(); vi.stubGlobal('fetch',fetcher);
  vi.stubGlobal('opener',{closed:false,postMessage:posted});
  history.replaceState(null,'','/at/settings?document_drive=connected#personal-documents-drive');
  expect(relayDriveReturn()).toBe(true);
  expect(location.hash).toBe('#/settings/connections/drive-documents');
  expect(location.href).not.toContain('document_drive');
  expect(posted).toHaveBeenCalledWith({source:'aoitalk-document-drive',success:true},location.origin);
  expect(close).toHaveBeenCalled();
  history.replaceState(null,'','/at/settings?document_drive=complete#state=health-drive.x&code=private&error=');
  relayDriveReturn();
  expect(location.href).not.toMatch(/private|health-drive/);
  expect(posted).toHaveBeenLastCalledWith({source:'aoitalk-document-drive',success:false},location.origin);
  expect(fetcher).not.toHaveBeenCalled();
});

test('the proof differs between the two connections for one account', async () => {
  expect(await driveProof(user.id,'document-drive.abc')).not.toBe(await driveProof(user.id,'health-drive.abc'));
});

test('connecting asks for read-only unless the owner chooses the trash move', async () => {
  const calls = api(call => call.path.endsWith('/drive/settings') ? reply({...settings,connected:false,can_trash:false})
    : call.path.endsWith('/connect') ? reply({authorization_url:'https://attacker.invalid/'}) : undefined);
  const child = {closed:false,location:{replace:vi.fn()},close:vi.fn()};
  vi.spyOn(window,'open').mockReturnValue(child as unknown as Window);
  render(() => <AccountService service="drive-documents" screen={app}/>);
  const readOnly = await screen.findByLabelText('取り込みだけ（読み取り権限）');
  expect(readOnly).toBeChecked();
  await click('Google Drive（スキャン書類）に接続');
  await screen.findByRole('alert');
  fireEvent.click(screen.getByLabelText('取り込み後にDriveのゴミ箱へ移動もする（Drive全体の変更権限が必要）')); flush();
  await click('Google Drive（スキャン書類）に接続');
  await waitFor(() => expect(calls.filter(call => call.path.endsWith('/connect'))).toHaveLength(2));
  expect(calls.filter(call => call.path.endsWith('/connect')).map(call => call.body))
    .toEqual([{allow_trash:false},{allow_trash:true}]);
  expect(child.location.replace).not.toHaveBeenCalled();
});

test('each choice is saved right away, only turning on the trash move asks first, and nothing is sent before a folder is chosen', async () => {
  const confirm = vi.spyOn(window,'confirm').mockReturnValue(true);
  const calls = api(call => {
    if (call.path.endsWith('/drive/settings') && call.method === 'PATCH') {
      const patch = call.body as {folder_id:string};
      return reply({...settings,...patch,folder_name:'スキャン'});
    }
    if (call.path.endsWith('/drive/settings')) return reply(settings);
    if (call.path.includes('/drive/folders')) return reply([{id:'f1',name:'スキャン'},{id:'f2',name:'その他'}]);
    if (call.path.endsWith('/drive/sync')) return reply({...settings,folder_id:'f1',folder_name:'スキャン',enabled:true,
      sync_status:'reauthorization_required'});
    return undefined;
  });
  render(() => <AccountService service="drive-documents" screen={app}/>);
  fireEvent.input(await screen.findByLabelText('フォルダ名で検索'),{target:{value:'スキャン'}}); flush();
  fireEvent.click(screen.getByLabelText('取込を有効にする')); flush();
  await screen.findByText(/取り込むフォルダが未選択です/);
  expect(calls.some(call => call.method === 'PATCH')).toBe(false);
  await click('検索');
  fireEvent.click(await screen.findByRole('radio',{name:'スキャン'})); flush();
  fireEvent.click(screen.getByLabelText('取り込んだ後にDriveのゴミ箱へ移動する')); flush();
  await waitFor(() => expect(calls.filter(call => call.method === 'PATCH').at(-1)?.body)
    .toEqual({folder_id:'f1',enabled:true,recognition:'local',trash_enabled:true}));
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(calls.some(call => call.path === '/api/personal-documents/drive/folders?query=%E3%82%B9%E3%82%AD%E3%83%A3%E3%83%B3')).toBe(true);
  await click('今すぐ同期');
  expect(await screen.findByRole('alert')).toHaveTextContent('連携の有効期限が切れました');
});

test('without trash permission the move is not offered and a missing archive blocks enabling', async () => {
  const calls = api(call => call.path.endsWith('/drive/settings')
    ? reply({...settings,can_trash:false,archive_node_id:null,archive_title:null,folder_id:'f1',folder_name:'スキャン'}) : undefined);
  render(() => <AccountService service="drive-documents" screen={app}/>);
  await screen.findByLabelText('取込を有効にする');
  expect(screen.queryByLabelText('取り込んだ後にDriveのゴミ箱へ移動する')).not.toBeInTheDocument();
  fireEvent.click(screen.getByLabelText('取込を有効にする')); flush();
  await screen.findByText('保存先が無いため、取込はまだ有効にできません。');
  expect(calls.some(call => call.method === 'PATCH')).toBe(false);
});
