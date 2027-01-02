import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import VoiceDesign from './VoiceDesign';

const view:ScreenProps = {
  user:{id:'u', username:'synthetic', display_name:'試験', role:'member', auth_source:'local'},
  capabilities:{profile:'personal',features:{tts_output:true}}, online:true,
  route:{section:'settings',id:'voice-design'}, navigate:vi.fn(), registerGuard:()=>()=>{},
};
const manage = '/api/characters/manage';
const entry = manage + '/c';
const preview = entry + '/voice-assets/preview';
const original = {
  id:'c', name:'試験対象', voice_engine:'irodori_tts',
  voice_parameters:{irodori_reference_assets:[{id:'reference'}],keep:42},
};

async function open({revoke = false, conflict = false} = {}) {
  const free = vi.fn();
  vi.stubGlobal('URL', class extends URL {
    static override createObjectURL = ()=>'blob:synthetic-voice';
    static override revokeObjectURL = free;
  });
  const save = vi.spyOn(window,'confirm').mockReturnValue(true);
  let generation = 0;
  let changed = false;
  const fetch = vi.fn(async (path:string, init:RequestInit) => {
    if (path === '/api/capabilities') {
      return Response.json({...view.capabilities,user:{id:revoke && generation ? 'another' : 'u'}});
    }
    if (path === manage) return Response.json({success:true,characters:[original]});
    if (path === preview) {
      generation++;
      return new Response('RIFF0000WAVEdata',{headers:{'Content-Type':'audio/wav'}});
    }
    if (path === entry && init.method === 'PUT') {
      return Response.json({success:true,character:{...original,...JSON.parse(String(init.body))}});
    }
    if (path === entry) {
      const stale = changed && conflict;
      if (generation) changed = true;
      return Response.json({success:true,character:stale ? {...original,voice_engine:'changed'} : original});
    }
    throw new Error('Unexpected request');
  });
  vi.stubGlobal('fetch',fetch);
  const result=render(()=><VoiceDesign screen={view}/>);
  await screen.findByRole('option',{name:'試験対象'});
  fireEvent.change(screen.getByRole('combobox'),{target:{value:'c'}});
  await screen.findByText('声質と演技');
  fireEvent.input(screen.getByLabelText('候補数'),{target:{value:'1'}});
  flush();
  click('候補を生成');
  return {...result, fetch, save, free};
}

function action(name:string) {
  return screen.getByRole('button',{name}) as HTMLButtonElement;
}
function click(name:string) { fireEvent.click(action(name)); flush(); }
const apply = '選択した声デザインを設定';

afterEach(()=>{vi.unstubAllGlobals();vi.restoreAllMocks();});

test('試聴時の条件と選択を一致させて、本人が確認した候補だけを設定する',async()=>{
  const {fetch,save,free,unmount} = await open();
  await screen.findByText('生成完了');
  const sent = fetch.mock.calls.filter(([path])=>path===preview);
  expect(sent).toHaveLength(1);
  expect(JSON.parse(String(sent[0]?.[1].body))).toMatchObject({
    irodori_model:'v5-small',reference_asset_ids:[],seed:101,
  });
  fireEvent.input(screen.getByLabelText('声質'),{target:{value:'編集しました'}});
  flush();
  expect(action(apply).disabled).toBe(true);
  click('条件を再利用');
  expect(action(apply).disabled).toBe(false);
  click(apply);
  await screen.findByText('声質、演技、Seedをキャラクターに保存しました。');
  expect(save).toHaveBeenCalledTimes(0);
  const writes=fetch.mock.calls.filter(([,init])=>init.method==='PUT');
  expect(writes).toHaveLength(1);
  expect(JSON.parse(String(writes[0]?.[1].body)).voice_parameters).toMatchObject({
    ...original.voice_parameters, no_ref:true, seed:101, irodori_model:'v5-small',
  });
  unmount();
  expect(free).toHaveBeenCalledWith('blob:synthetic-voice');
});

test('生成中に利用者が変わると試聴音声を表示せず、保存も行わない',async()=>{
  const {fetch,container} = await open({revoke:true});
  await screen.findByRole('alert');
  expect(container.querySelector('audio')).toBeNull();
  expect(fetch.mock.calls.some(([,init])=>init.method==='PUT')).toBe(false);
});

test('別画面で更新したキャラクターを古い候補で上書きしない',async()=>{
  const {fetch} = await open({conflict:true});
  await waitFor(()=>expect(action(apply).disabled).toBe(false));
  click(apply);
  await screen.findByRole('alert');
  expect(fetch.mock.calls.some(([,init])=>init.method==='PUT')).toBe(false);
});
