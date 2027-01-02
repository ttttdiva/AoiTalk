import { fireEvent, render, screen } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import Characters from './index';
import { previewParameters } from './Irodori';

const user = {id:'u', username:'qa', display_name:'確認用', role:'member', auth_source:'local'};
const capabilities = {profile:'personal',features:{tts_output:true},user};
const base = '/api/characters/manage/c';
const assets = base + '/voice-assets';
const refs = [{id:'a',display_name:'見本',duration_seconds:1},{id:'b',display_name:'音声',duration_seconds:2}];
const character = {id:'c',name:'試験',voice_engine:'other',voice_parameters:{extra:true,irodori_reference_assets:refs}};
const click = (name:string) => {fireEvent.click(screen.getByRole('button',{name}));flush();};
afterEach(() => {vi.unstubAllGlobals();vi.restoreAllMocks();});

function open(blocked = false) {
  let items = refs;
  const fetch = vi.fn(async (url:string, init:RequestInit) => {
    if (url === '/api/capabilities') return Response.json({...capabilities,user:blocked ? {id:'another'} : user});
    if (url === base && init.method === 'PUT') return Response.json({success:true,character:{...character,...JSON.parse(String(init.body))}});
    if (url === base) return Response.json({success:true,character:{...character,voice_parameters:{extra:true,irodori_reference_assets:items}}});
    if (url === assets) return Response.json({success:true,assets:items,total_duration_seconds:3,max_duration_seconds:120});
    if (url === assets + '/devices') return Response.json({available:false,devices:[],reason_message:'出力機器がありません'});
    if (url === assets + '/order') {
      items = [...items].reverse();
      return Response.json({success:true,assets:items});
    }
    throw new Error('予期しないリクエスト');
  });
  vi.stubGlobal('fetch',fetch);
  render(() => <Characters route={{section:'characters',id:'c',sub:'irodori'}} user={user} capabilities={capabilities}
    online navigate={vi.fn()} registerGuard={() => () => {}} />);
  return fetch;
}

test('Irodoriの保存は直前の参照順序と他のパラメーターを保持する', async () => {
  const fetch = open();
  await screen.findByText('出力機器がありません');
  await screen.findByText('見本');
  fireEvent.change(screen.getByLabelText('Irodori-TTSモデル'),{target:{value:'v5-small'}});
  flush();
  fireEvent.input(screen.getByLabelText('演技・話し方（Style Caption）'),{target:{value:'静かに'}});
  flush();
  fireEvent.click(screen.getAllByRole('button',{name:'下へ'})[0]!);
  flush();
  await screen.findByText('参照音声の順序を変更しました。');
  click('Irodori を使う設定で保存');
  await screen.findByText('Irodori の音声設定を保存しました。');
  const writes = fetch.mock.calls.filter(([,init]) => init.method === 'PUT');
  expect(writes).toHaveLength(1);
  expect(JSON.parse(String(writes[0]![1].body))).toMatchObject({voice_engine:'irodori_tts',
    voice_parameters:{extra:true,irodori_model:'v5-small',style_caption:'静かに',irodori_reference_assets:[refs[1],refs[0]]}});
});

test('利用者の不一致があれば音声資産や機器を読み込まない', async () => {
  const fetch = open(true);
  await screen.findByRole('alert');
  expect(fetch).toHaveBeenCalledTimes(1);
});

test('試聴は未指定のモデルを強制せず、明示した声質のみ参照なしで試す', () => {
  expect(previewParameters({},'台詞')).toEqual({text:'台詞',caption:''});
  expect(previewParameters({irodori_model:'v5-small',voice_caption:'明るく'},'台詞')).toMatchObject({
    irodori_model:'v5-small',voice_caption:'明るく',reference_asset_ids:[],
  });
  expect(previewParameters({irodori_model:'v5-small-mf',voice_caption:'明るく'},'台詞')).toEqual({
    irodori_model:'v5-small-mf',text:'台詞',caption:'',voice_caption:'',style_caption:'',
  });
});

test('v5 試聴の演技タグは変換確定を奪わず、候補を選んで挿入できる',async()=>{
  open();
  fireEvent.change(await screen.findByLabelText('Irodori-TTSモデル'),{target:{value:'v5-small'}});
  flush();
  const field=screen.getByLabelText('試聴テキスト');
  const key=(key:string,options:KeyboardEventInit={})=>{fireEvent.keyDown(field,{key,...options});flush();};
  fireEvent.input(field,{target:{value:'['}});flush();
  expect(screen.getByRole('listbox',{name:'演技タグの候補'})).toBeVisible();
  key('Enter',{isComposing:true});key('Enter',{repeat:true});
  expect(field).toHaveValue('[');
  key('ArrowDown');key('ArrowUp');key('Enter');
  expect(field).toHaveValue('[pause]');
  expect(fireEvent.keyDown(field,{key:'Enter',repeat:true})).toBe(false);
  fireEvent.input(field,{target:{value:'<wh'}});flush();key('Tab');
  expect(field).toHaveValue('<whisper></whisper>');
  fireEvent.input(field,{target:{value:'['}});flush();key('Escape');
  expect(screen.queryByRole('listbox')).toBeNull();
  expect(field).toHaveValue('[');
});
