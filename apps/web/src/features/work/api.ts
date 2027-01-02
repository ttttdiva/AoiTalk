import type { components, paths } from '../../openapi';
import { api, apiUrl, json, request } from '../../platform';

export type Schema = components['schemas'];
export type Ref = NonNullable<Schema['ChatSay']['refs']>[number];
export type ChatRow = Schema['ChatRow'];
export type ChatDetail = Schema['ChatDetail'];
export type ChatMember = Schema['ChatMember'];
export type ChatMessage = Schema['ChatMessage'];
export type Ask = Schema['Ask'];
export type Made = Schema['Made'];
export type Today = Schema['Today'];

// ChatEvent travels over WS only, so it has no OpenAPI operation.
export interface ChatEvent {
  type: 'chat.changed'|'chat.message'|'chat.gone'|'chat.stream'|'chat.member'|'chat.ask'|'chat.made'|'chat.diary';
  chat_id?: string;
  chat?: ChatRow;
  message?: ChatMessage;
  message_id?: string;
  member?: ChatMember;
  member_id?: string;
  run_id?: string;
  delta?: string;
  ask?: Ask;
  made?: Made;
  entry?: Schema['DiaryEntry'];
}

type Query<P extends keyof paths> = paths[P]['get'] extends {parameters:{query?:infer Q}} ? NonNullable<Q> : never;
const root = '/api/aoidots/';
const id = encodeURIComponent;
const chat = (key:string) => 'chats/' + id(key);
function query(values:object = {}) {
  const params = new URLSearchParams();
  for (const [key,value] of Object.entries(values)) if (value != null) params.set(key,String(value));
  return params.size ? '?' + params : '';
}
const get = <T>(path:string, params?:object) => api<T>(root + path + query(params));
const write = <T>(path:string, data?:unknown, method='POST') =>
  api<T>(root + path, data === undefined ? {method} : json(method,data));
const remove = (path:string) => write<Schema['Gone']>(path,undefined,'DELETE');
export type Limits = Schema['KanbanOut'];
export type Change = Partial<Pick<Limits, 'paused' | 'max_concurrent'>>;
export const limitsPath = root + 'kanban';
export function kanban(change?: Change) {
  return api<Limits>(limitsPath, change && json('PATCH',change));
}
type Content = Query<'/api/aoidots/made/{made_id}/content'>;
const content = (key:string,p?:Content) => root+'made/'+id(key)+'/content'+query(p);

export const workApi = {
  today: () => get<Today>('today'),
  chats: (p?:Query<'/api/aoidots/chats'>) => get<Schema['ChatList']>('chats',p),
  start: (data:Schema['ChatStart']) => write<ChatDetail>('chats',data),
  choices: () => get<Schema['ChatChoices']>('chats/choices'),
  detail: (key:string) => get<ChatDetail>(chat(key)),
  patch: (key:string,data:Schema['ChatPatch']) => write<ChatDetail>(chat(key),data,'PATCH'),
  messages: (key:string,p?:Query<'/api/aoidots/chats/{chat_id}/messages'>) => get<Schema['ChatMessages']>(chat(key)+'/messages',p),
  say: (key:string,data:Schema['ChatSay']) => write<ChatMessage>(chat(key)+'/messages',data),
  withdraw: (key:string,message:string) => remove(chat(key)+'/messages/'+id(message)),
  stop: (key:string) => write<ChatDetail>(chat(key)+'/stop'),
  again: (key:string) => write<ChatDetail>(chat(key)+'/again'),
  invite: (key:string,data:Schema['MemberIn']) => write<ChatMember>(chat(key)+'/members',data),
  member: (key:string,member:string,data:Schema['MemberPatch']) => write<ChatMember>(chat(key)+'/members/'+id(member),data,'PATCH'),
  did: (key:string,p?:Query<'/api/aoidots/chats/{chat_id}/did'>) => get<Schema['DidList']>(chat(key)+'/did',p),
  decide: (key:string,data:Schema['DecisionIn']) => write<Schema['ChatDecision']>(chat(key)+'/decisions',data),
  undecide: (key:string,decision:string) => remove(chat(key)+'/decisions/'+id(decision)),
  timeline: (p?:Query<'/api/aoidots/timeline'>) => get<Schema['Timeline']>('timeline',p),
  log: (p?:Query<'/api/aoidots/log'>) => get<Schema['WorkLog']>('log',p),
  asks: () => get<Ask[]>('asks'),
  ask: (key:string) => get<Ask>('asks/'+id(key)),
  answer: (key:string,data:Schema['AskAnswer']) => write<Ask>('asks/'+id(key)+'/answer',data),
  reopen: (key:string) => write<Ask>('asks/'+id(key)+'/reopen'),
  made: (p?:Query<'/api/aoidots/made'>) => get<Schema['MadeList']>('made',p),
  versions: (key:string) => get<Schema['MadeList']>('made/'+id(key)),
  diff: (key:string,p?:Query<'/api/aoidots/made/{made_id}/diff'>) => get<Schema['Diff']>('made/'+id(key)+'/diff',p),
  content: (key:string,p?:Content) => request(content(key,p)),
  contentUrl: (key:string,p?:Content) => apiUrl(content(key,p)),
  seen: (key:string) => write<Schema['Gone']>('made/'+id(key)+'/seen'),
  undo: (key:string) => write<Made>('made/'+id(key)+'/undo'),
  redo: (key:string) => write<Made>('made/'+id(key)+'/redo'),
  diary: (p?:Query<'/api/aoidots/diary'>) => get<Schema['DiaryList']>('diary',p),
  entry: (key:string) => get<Schema['DiaryEntry']>('diary/'+id(key)),
  undoEntry: (key:string) => write<Schema['DiaryEntry']>('diary/'+id(key)+'/undo'),
};
export type WorkApi = typeof workApi;
