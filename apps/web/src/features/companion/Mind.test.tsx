import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import { clearDrafts } from '../../shell/draft';
import Mind from './Mind';

afterEach(() => {
  vi.unstubAllGlobals(); vi.restoreAllMocks();
  localStorage.removeItem('aoitalk.chat.mode.u');
  clearDrafts();
});

const reply = (data:unknown) => new Response(JSON.stringify(data), {headers:{'content-type':'application/json'}});
const hime = {id:'h', slug:'meika-hime', name:'鳴花ヒメ'};
const state = {
  character:{owner_id:'u', name:'鳴花ヒメ', character_id:'h', session_id:'s', group:false},
  generation:0, analysis_status:'idle', projection:null, sources:[],
  policy:{enabled:false, present:true, engine:'classic', traits:{}, locked_traits:[], development_enabled:false,
    budget_chars:1000, analyze_automatically:false, interval:4},
};
const talks = [
  {id:'new', title:'今日のおしゃべり', updated_at:'2026-12-22T00:00:00', recording:false},
  {id:'s', title:'海の話', updated_at:'2026-12-20T00:00:00', recording:true},
];

function mount(session:string|undefined, {characters = [hime], conversations = talks} = {}) {
  const calls = vi.fn(async (url:RequestInfo|URL, init?:RequestInit) => {
    const path = String(url);
    if (path.endsWith('/character-engine')) return reply({characters});
    if (path === '/api/characters') return reply({character_options:[{...hime, character_type:'roleplay'}]});
    if (path.startsWith('/api/character-state-conversations')) return reply({character:hime, conversations});
    if (init?.method === 'PUT') {
      const body = JSON.parse(String(init.body));
      return reply({...state, generation:1, policy:body.policy});
    }
    return reply({...state, character:{...state.character, session_id:path.split('/')[3]}});
  });
  vi.stubGlobal('fetch', calls);
  const page = {online:true, user:{id:'u'}, navigate:vi.fn(),
    registerGuard:() => () => {},
  } as unknown as ScreenProps;
  const close = vi.fn();
  const view = render(() => <Mind page={page} session={session} close={close}/>);
  flush();
  return {calls, page, close, unmount: view.unmount};
}

test('会話を開いていなくても、記録中の会話の状態を表示し、ほかの会話も選べる', async () => {
  const {calls, page} = mount(undefined);
  expect(await screen.findByText('鳴花ヒメの会話状態')).toBeInTheDocument();
  const select = screen.getByRole<HTMLSelectElement>('combobox', {name:'会話'});
  expect(select.value).toBe('s');
  expect(calls.mock.calls.some(([url]) => String(url) === '/api/conversations/s/character-engine/h')).toBe(true);
  fireEvent.change(select, {target:{value:'new'}}); flush();
  await waitFor(() => expect(calls.mock.calls.some(([url]) => String(url) === '/api/conversations/new/character-engine/h')).toBe(true));
  fireEvent.click(screen.getByRole('button', {name:'会話を開く'}));
  expect(page.navigate).toHaveBeenCalledWith('chat', 'new');
});

test('ヒメとの会話がまだ無ければ、キャラクターモードで会話を始める導線を出す', async () => {
  const {page} = mount(undefined, {conversations:[]});
  fireEvent.click(await screen.findByRole('button', {name:'チャットで会話を始める'}));
  expect(localStorage.getItem('aoitalk.chat.mode.u')).toBe('character');
  expect(page.navigate).toHaveBeenCalledWith('chat');
});

test('対象キャラクターがいない会話では、ヒメの会話の状態を表示する', async () => {
  mount('other', {characters:[]});
  expect(await screen.findByRole('combobox', {name:'会話'})).toBeInTheDocument();
});

test('部屋の中で状態を開き、無効なら一度の操作で記録を始められる', async () => {
  const {calls, close} = mount('s');
  expect(await screen.findByText('鳴花ヒメの会話状態')).toBeInTheDocument();
  expect(screen.queryByRole('button', {name:'会話に戻る'})).toBeNull();
  fireEvent.click(screen.getByRole('button', {name:'記録を始める'}));
  await screen.findByText('変更を保存しました。');
  const sent = calls.mock.calls.find(([, init]) => init?.method === 'PUT')!;
  expect(JSON.parse(String(sent[1]!.body))).toMatchObject({generation:0, policy:{
    enabled:true, engine:'vellium', vellium:{engine:{enabled:true, enableForNewChats:true}}}});
  fireEvent.click(screen.getByRole('button', {name:'記憶と状態を閉じる'}));
  expect(close).toHaveBeenCalledOnce();
});

test('未保存の設定があっても警告なしで閉じられ、開き直すと入力の途中が残る', async () => {
  const {close, unmount} = mount('s');
  await screen.findByText('鳴花ヒメの会話状態');
  fireEvent.click(screen.getByRole('button', {name:'記録方法を設定'}));
  flush();
  const checkbox = screen.getByLabelText<HTMLInputElement>(/採用した発言/u);
  const initialChecked = checkbox.checked;
  fireEvent.click(checkbox);
  flush();
  expect(checkbox.checked).toBe(!initialChecked);
  const confirm = vi.spyOn(window, 'confirm');
  fireEvent.keyDown(screen.getByRole('dialog', {name:'記憶と状態'}), {key:'Escape'});
  expect(confirm).not.toHaveBeenCalled();
  expect(close).toHaveBeenCalledOnce();
  unmount();

  mount('s');
  await screen.findByText('鳴花ヒメの会話状態');
  fireEvent.click(screen.getByRole('button', {name:'記録方法を設定'}));
  flush();
  expect(screen.getByText('入力の途中から再開しています。')).toBeInTheDocument();
  expect(screen.getByLabelText<HTMLInputElement>(/採用した発言/u).checked).toBe(!initialChecked);
});
