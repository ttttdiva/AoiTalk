import { webcrypto } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { checkPush, disablePush, enablePush, pushAllowed, vapidBytes } from './push';
import { invalidateRequests } from '../../platform';

const actor = '450bb292-5501-4e00-9cc0-d37b19983418';
const another = '42caf872-2ac6-4acb-8d39-399907eb8814';
const id = '718173ee-83ca-4d4d-932a-68cae1c508a5';
const task = '0fcae853-49a7-4f3b-8cde-cae7f437f797';
const oldService = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker');
const endpoint = 'https://push.example.test/opaque-capability';
const publicKey = btoa('\x04' + 'f'.repeat(64)).replaceAll('=', '');
const reply = (value: unknown, status = 200) => new Response(JSON.stringify(value), {status});

afterEach(() => {
  vi.useRealTimers();
  invalidateRequests();
  vi.unstubAllGlobals();
  Object.defineProperty(navigator, 'serviceWorker', oldService ?? {value: undefined, configurable: true});
  history.replaceState(null, '', '/');
  localStorage.clear();
});

function fixture(prefix: string, installed = false) {
  const origin = location.origin + prefix + '/';
  history.replaceState(null, '', origin);
  let subscribed = installed;
  const subscription = {
    endpoint, options:{applicationServerKey: vapidBytes(publicKey).buffer},
    toJSON: () => ({endpoint, keys:{auth:'auth-value',p256dh:'public-value'}}),
    expirationTime: null,
    unsubscribe:vi.fn(async () => {subscribed = false; return true;}),
  };
  const registration = {
    scope:origin, active:{scriptURL:origin + 'notifications-sw.js',state:'activated'},
    getNotifications:vi.fn(async () => []),
    update: vi.fn(async () => {}),
    pushManager:{
      getSubscription: vi.fn(async () => subscribed ? subscription : null),
      subscribe:vi.fn(async () => {subscribed = true; return subscription;}),
    },
  };
  const service = {
    register:vi.fn(async () => registration),
    getRegistration:vi.fn(async () => subscribed ? registration : undefined),
  };
  const permission = {permission:'granted', requestPermission:vi.fn(async () => 'granted')};
  Object.defineProperty(navigator,'serviceWorker',{configurable:true,value:service});
  vi.stubGlobal('isSecureContext',true);
  vi.stubGlobal('Notification',permission);
  vi.stubGlobal('PushManager',{});
  vi.stubGlobal('crypto', webcrypto);
  const http = vi.fn(async (url:string, init:RequestInit) => {
    const path = prefix + '/api/web-push/';
    if (url === path + 'vapid-public-key') return reply({enabled:true,public_key:publicKey});
    const owner = new Headers(init.headers).get('X-AoiTalk-Push-Owner');
    if (owner !== actor) return reply({detail:'stale'},409);
    if (url === path + 'subscription/current') return reply({current:true});
    if (url === path + 'subscription') return reply({success:true,subscription:{endpoint,user_id:actor}});
    throw new Error('unexpected route');
  });
  vi.stubGlobal('fetch',http);
  return {registration, service, permission, http, subscription, origin};
}

describe('Browser subscription ownership', () => {
  it.each(['','/at'])('prompts only on the explicit action and never persists a capability at %s',async prefix => {
    const {service, permission, http, subscription,origin} = fixture(prefix);
    permission.permission = 'default';
    expect(await checkPush(actor,true)).toBe('off');
    expect(service.register).not.toHaveBeenCalled();
    expect(permission.requestPermission).not.toHaveBeenCalled();
    expect(await enablePush(actor)).toBe('on');
    expect(permission.requestPermission).toHaveBeenCalledOnce();
    expect(service.register).toHaveBeenCalledWith(origin + 'notifications-sw.js', {scope:origin,updateViaCache:'none'});
    const sent = http.mock.calls[1]!;
    expect(sent[0]).toEqual(prefix + '/api/web-push/subscription');
    expect(new Headers(sent[1].headers).get('X-AoiTalk-Push-Owner')).toBe(actor);
    expect(JSON.stringify(localStorage)).not.toContain(endpoint);
    expect(JSON.stringify(localStorage)).not.toContain(actor);
    await disablePush(another, 'expired');
    expect(subscription.unsubscribe).not.toHaveBeenCalled();
    await disablePush(actor, 'logout');
    expect(subscription.unsubscribe).toHaveBeenCalledOnce();
    expect(http.mock.calls.at(-1)?.[1]?.method).toBe('DELETE');
    expect(localStorage.length).toBe(0);
  });

  it('resumes a matching legacy subscription without reassigning it',async () => {
    const {http,registration} = fixture('/at',true);
    expect(await checkPush(actor,true)).toBe('on');
    expect(http).toHaveBeenCalledOnce();
    expect(http.mock.calls[0]![0]).toBe('/at/api/web-push/subscription/current');
    expect(registration.update).toHaveBeenCalledOnce();
    expect(registration.pushManager.subscribe).not.toHaveBeenCalled();
  });

  it('drops a previous account only after a definitive ownership response',async () => {
    const {http,subscription} = fixture('',true);
    await expect(checkPush(another,true)).rejects.toThrow();
    expect(subscription.unsubscribe).not.toHaveBeenCalled();
    http.mockResolvedValueOnce(reply({current:false}));
    expect(await checkPush(actor,true)).toBe('off');
    expect(subscription.unsubscribe).toHaveBeenCalledOnce();
  });

  it('does not grant or delete anything if identity changes during the permission prompt',async () => {
    const {permission,http,registration,subscription} = fixture('/at',true);
    let answer!: (choice:string)=>void;
    permission.permission = 'default';
    permission.requestPermission.mockImplementationOnce(()=>new Promise(resolve=>{ answer=resolve; }));
    const started = enablePush(actor);
    invalidateRequests();
    answer('granted');
    await expect(started).rejects.toMatchObject({name:'AbortError'});
    expect(http).not.toHaveBeenCalled();
    expect(registration.pushManager.subscribe).not.toHaveBeenCalled();
    expect(subscription.unsubscribe).not.toHaveBeenCalled();
  });

  it('times out a stuck browser lookup, releases the tab queue and fences late cleanup',async () => {
    const {service,registration,subscription,http} = fixture('',true);
    await checkPush(actor,true);
    let resume!: (value:typeof registration)=>void;
    service.getRegistration.mockImplementationOnce(()=>new Promise(resolve=>{resume=resolve;}));
    vi.useFakeTimers();
    const leaving = expect(disablePush(actor,'logout')).rejects.toMatchObject({name:'AbortError'});
    await vi.advanceTimersByTimeAsync(2501);
    await leaving;
    vi.useRealTimers();
    invalidateRequests();
    http.mockResolvedValueOnce(reply({current:true}));
    expect(await checkPush(another,true)).toEqual('on');
    const latest = JSON.stringify(localStorage);
    resume(registration);
    await new Promise(resolve=>setTimeout(resolve,1));
    expect(subscription.unsubscribe).not.toHaveBeenCalled();
    expect(JSON.stringify(localStorage)).toBe(latest);
    expect(http.mock.calls.some(call=>call[1].method==='DELETE')).toBe(false);
  });

  it('never registers after a slow browser subscribe returns to a signed-out tab',async () => {
    const {registration,http,subscription} = fixture('');
    let grant!: (value:typeof subscription)=>void;
    registration.pushManager.subscribe.mockImplementationOnce(()=>new Promise(resolve=>{grant=resolve;}));
    const started = enablePush(actor);
    await vi.waitFor(()=>expect(registration.pushManager.subscribe).toHaveBeenCalledOnce());
    const aborted = expect(started).rejects.toMatchObject({name:'AbortError'});
    invalidateRequests();
    await aborted;
    grant(subscription);
    await new Promise(resolve=>setTimeout(resolve,1));
    expect(http.mock.calls.map(row=>row[0])).toEqual(['/api/web-push/vapid-public-key']);
    expect(subscription.unsubscribe).not.toHaveBeenCalled();
  });

  it('leaves unrelated workers alone, rolls back an uncertain new enrollment',async () => {
    const {registration,service} = fixture('',true);
    registration.active.scriptURL = location.origin + '/other.js';
    await expect(enablePush(actor)).rejects.toThrow();
    expect(service.register).not.toHaveBeenCalled();
    const {http,subscription} = fixture('/at');
    http.mockResolvedValueOnce(reply({enabled:true,public_key:publicKey})).mockRejectedValueOnce(new Error());
    await expect(enablePush(actor)).rejects.toThrow();
    expect(subscription.unsubscribe).toHaveBeenCalledOnce();
  });

  it('does not bypass blocked permission, unsupported profiles or a malformed VAPID key',async () => {
    const {permission,http,service} = fixture('');
    permission.permission = 'denied';
    expect(await enablePush(actor)).toBe('denied');
    expect(http).not.toHaveBeenCalled();
    expect(service.register).not.toHaveBeenCalled();
    expect(pushAllowed({profile:'enterprise',features:{}})).toBe(false);
    expect(pushAllowed({profile:'personal',features:{web_push:false}})).toBe(false);
    expect(() => vapidBytes('not-a-key')).toThrow();
  });
});

function background(prefix:string) {
  const origin = location.origin + prefix + '/';
  const handlers:Record<string, (event: any)=>void> = {};
  const worker = {
    location, addEventListener: (name:string, cb:(event:any)=>void) => {handlers[name] = cb;},
    registration:{scope:origin, getNotifications:vi.fn<() => Promise<unknown[]>>(async () => []), showNotification: vi.fn(async () => {})},
    clients:{matchAll:vi.fn<() => Promise<unknown[]>>(async () => []), openWindow:vi.fn(async () => {})},
  };
  const http = vi.fn(async () => reply([{id,user_id:actor,task_id:task,status:'delivered'}]));
  const source = readFileSync('public/notifications-sw.js','utf8');
  new Function('self','fetch',source)(worker,http);
  async function dispatch(kind:string, value:unknown) {
    const queue:Promise<unknown>[] = [];
    handlers[kind]!({waitUntil:(value:Promise<unknown>)=>queue.push(value),
      data:{json:()=>value}, notification:{data:value,close:vi.fn()}});
    await Promise.all(queue);
  }
  return {worker,http,dispatch,handlers,origin};
}

describe('Push-only worker', () => {
  it('does not leave a notification behind when an answer arrives during the inbox lookup', async () => {
    const {worker,dispatch,http} = background('');
    const tag = 'ask:' + another;
    const payload = {ask_id:another,chat_id:task,message_id:actor,version:1,tag};
    const notice = {data:{version:1},close:vi.fn()};
    worker.registration.showNotification.mockImplementation(async () => {
      worker.registration.getNotifications.mockResolvedValue([notice]);
    });
    http.mockResolvedValueOnce(reply([{id,user_id:actor,notification_type:'chat_ask',payload}]));
    await Promise.all([dispatch('push',{...payload,notificationId:id}),
      dispatch('push',{tag,ask_id:another,close:true,version:2})]);
    expect(notice.close).toHaveBeenCalledOnce();
  });

  it.each(['','/at'])('opens the verified question message and closes only older versions at %s', async prefix => {
    const {worker,dispatch,http,origin} = background(prefix);
    const tag = 'ask:' + another;
    const payload = {ask_id:another,chat_id:task,message_id:actor,version:1,tag};
    const notice = {id,user_id:actor,notification_type:'chat_ask',payload};
    http.mockResolvedValueOnce(reply([notice]));
    await dispatch('push',{notificationId:id});
    expect(worker.registration.showNotification).toHaveBeenCalledWith('AoiTalk',
      expect.objectContaining({tag,data:{notificationId:id,version:1}}));
    const old = {data:{version:1},close:vi.fn()}, reopened = {data:{version:3},close:vi.fn()};
    worker.registration.getNotifications.mockResolvedValue([old,reopened]);
    await dispatch('push',{tag,ask_id:another,close:true,version:2});
    expect(worker.registration.getNotifications).toHaveBeenCalledWith({tag});
    expect(old.close).toHaveBeenCalledOnce();
    expect(reopened.close).not.toHaveBeenCalled();
    http.mockResolvedValueOnce(reply([notice]));
    const tab = {url:origin,postMessage:vi.fn(),focus:vi.fn()};
    if (prefix) worker.clients.matchAll.mockResolvedValue([tab]);
    await dispatch('notificationclick',{notificationId:id,url:'https://outside.example'});
    if (prefix) {
      expect(tab.postMessage).toHaveBeenCalledWith({type:'aoitalk-push-open',section:'work',id:task,sub:actor});
      expect(worker.clients.openWindow).not.toHaveBeenCalled();
    } else expect(worker.clients.openWindow).toHaveBeenCalledWith(origin+'#/work/'+task+'/'+actor);
  });

  it.each(['','/at'])('checks the authenticated inbox, hides text, opens only a verified target at %s', async prefix => {
    const {worker,dispatch,handlers,http,origin} = background(prefix);
    expect(handlers.fetch).toBeUndefined();
    const untrusted = {notificationId:id, title:'private',body:'private',taskId:another,url:'https://outside.example'};
    await dispatch('push',untrusted);
    expect(http).toHaveBeenCalledOnce();
    expect(worker.registration.showNotification).toHaveBeenCalledOnce();
    expect(JSON.stringify(worker.registration.showNotification.mock.calls)).not.toContain('private');
    await dispatch('notificationclick',untrusted);
    expect(worker.clients.openWindow).toHaveBeenCalledWith(origin + '#/tasks/' + task);
  });

  it('返事がいる通知は対象のタスクより本人の受信箱を優先する', async () => {
    const {worker,dispatch,http,origin} = background('/at');
    http.mockResolvedValueOnce(reply([{id,user_id:actor,task_id:task,status:'delivered',notification_type:'chat_ask'}]));
    await dispatch('notificationclick',{notificationId:id});
    expect(worker.clients.openWindow).toHaveBeenCalledWith(origin + '#/notifications/' + id);
  });

  it('does not show a cancelled, unauthorized, read, malformed or unavailable event', async () => {
    const {worker,dispatch,http} = background('/at');
    await dispatch('push',{notificationId:'../../malformed'});
    expect(http).not.toHaveBeenCalled();
    for (const response of [reply([],403),reply([]),reply([{id,user_id:actor,read_at:'past'}]),
      reply([{id,user_id:actor,status:'cancelled'}]),reply([{id:another,user_id:actor}])]) {
      http.mockResolvedValueOnce(response);
      await dispatch('push',{notificationId:id});
    }
    expect(worker.registration.showNotification).not.toHaveBeenCalled();
  });

  it('rechecks on click and never navigates an unrelated tab or a payload URL',async () => {
    const {worker,dispatch,http,origin} = background('/at');
    const otherTab = {url:location.origin+'/', postMessage:vi.fn(),focus:vi.fn()};
    worker.clients.matchAll.mockResolvedValue([otherTab]);
    http.mockResolvedValueOnce(reply([],401));
    await dispatch('notificationclick',{notificationId:id,url:'https://outside.example'});
    expect(worker.clients.openWindow).toHaveBeenCalledWith(origin+'#/notifications');
    expect(otherTab.postMessage).not.toHaveBeenCalled();
  });
});
