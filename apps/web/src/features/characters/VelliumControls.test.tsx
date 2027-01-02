import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { CharacterState } from './State';

const path='/api/conversations/s/character-engine/c';
const view={
  frozen:['trait.openness'],
  state:{emotions:{values:{happiness:0.8},mood:0},relationships:[
    {target:'user',targetName:'User',effective:{trust:0.7},interactions:2},
  ],development:{effective:{openness:0.5},notes:[]}},
  salient:[],profile:{lockedTraits:[],traits:{}},context:{text:'',includedMemoryIds:[],usedTokens:0},
  data:{
    memories:[{id:'m',anchorMessageId:'x',content:'夏の思い出',importance:0.5,confidence:0.9}],
    goals:[{id:'g',anchorMessageId:'x',title:'再会',priority:0.6}],
    beliefs:[{id:'b',anchorMessageId:'x',statement:'明日は晴れ',confidence:0.7}],events:[],done:[],
  },
};
function mount(failure=0,owner='owner') {
  let generation=4;
  let vellium=structuredClone(view);
  const writes=vi.fn();
  vi.stubGlobal('fetch',async (url:string,request:RequestInit)=>{
    if (request.method==='PUT' || request.method==='POST') {
      const body=JSON.parse(String(request.body));
      writes(url,request.method,body);
      if (failure) return Response.json({detail:'非公開の応答'}, {status:failure});
      generation++;
      if (body.control?.frozen) vellium={...vellium,frozen:body.control.frozen};
    }
    return Response.json({generation,character:{owner_id:owner,character_id:'c',session_id:'s',name:'夏',group:false},
      policy:{enabled:true,present:true,engine:'vellium',development_enabled:true,traits:{},locked_traits:[]},
      sources:[],projection:{vellium},analysis_status:'idle'});
  });
  render(()=><CharacterState character="c" session="s" page={{online:true,route:{section:'characters',id:'c',sub:'s'},
    user:{id:'owner',username:'owner',display_name:'本人',auth_source:'local',role:'member'},navigate:vi.fn(),registerGuard:()=>()=>{}}}/>);
  return writes;
}
afterEach(()=>{vi.unstubAllGlobals();vi.restoreAllMocks();});
function click(name:string) {fireEvent.click(screen.getByRole('button',{name}));flush();}
function change(field:string,value:string) {fireEvent.change(screen.getByLabelText(field),{target:{value}});flush();}
function edit(value:string) {
  fireEvent.input(screen.getByLabelText(/変更後の値/u),{target:{value}});flush();
  click('現在値を保存');
}
async function opened(failure=0) {
  const writes=mount(failure);
  await screen.findByText('調整と再構築');
  click('調整と再構築');
  return writes;
}
async function saved() {
  await waitFor(()=>expect(screen.getByText('変更を保存しました。')).toBeInTheDocument());
}

test('感情・関係・特性は本人の指定した項目の絶対値だけを最新世代へ送る', async()=>{
  const writes=await opened();
  edit('0.25'); await saved();
  expect(writes).toHaveBeenLastCalledWith(path,'PUT',{generation:4,control:{emotions:{happiness:0.25}}});
  change('調整する種類','relationship');
  edit('0.4'); await saved();
  expect(writes).toHaveBeenLastCalledWith(path,'PUT',{generation:5,control:{relationship:{target:'user',name:'User',values:{trust:0.4}}}});
  change('調整する種類','trait');
  edit('0.6'); await saved();
  expect(writes).toHaveBeenLastCalledWith(path,'PUT',{generation:6,control:{traits:{openness:0.6}}});
});

test('固定一覧の置換では他の項目を維持する',async()=>{
  const writes=await opened();
  click('この項目の自動変化を固定');await saved();
  expect(writes).toHaveBeenLastCalledWith(path,'PUT',{generation:4,control:{frozen:['trait.openness','emotion.happiness']}});
  click('自動変化の固定を解除');await saved();
  expect(writes).toHaveBeenLastCalledWith(path,'PUT',{generation:5,control:{frozen:['trait.openness']}});
});

test('除外・初期化は対象を指定して確認後に実行し、再構築には世代だけを送る',async()=>{
  const writes=await opened();
  vi.spyOn(window,'confirm').mockReturnValue(true).mockReturnValueOnce(false);
  click('選択した機能を初期化');
  expect(writes).not.toHaveBeenCalled();
  for (const [table,id,label] of [['memories','m','記憶'],['beliefs','b','信念'],['goals','g','目標']] as const) {
    change('記録の種類',table);
    click('この'+label+'を除外');await saved();
    expect(writes).toHaveBeenLastCalledWith(path,'PUT',{generation:3+writes.mock.calls.length,control:{remove:{table,id}}});
  }
  change('初期化する機能','relationships');
  click('選択した機能を初期化');await saved();
  expect(writes).toHaveBeenLastCalledWith(path,'PUT',{generation:7,control:{reset:'relationships'}});
  click('原本から状態を再構築');await screen.findByText('原本から状態を再構築しました。');
  expect(writes).toHaveBeenLastCalledWith(path+'/rebuild','POST',{generation:8});
});

test('初期化や再構築のダブルクリックで二度目の確認を出さない', async()=>{
  const writes=await opened();
  const confirm=vi.spyOn(window,'confirm').mockReturnValue(true);
  for(const name of ['選択した機能を初期化','原本から状態を再構築']){
    fireEvent.click(screen.getByRole('button',{name}),{detail:2});
    flush();
  }
  expect(confirm).not.toHaveBeenCalled();
  expect(writes).not.toHaveBeenCalled();
});

test.each([409,503])('変更失敗時も訂正値を保持し、競合時は古い世代に再送しない（%s）',async status=>{
  const writes=await opened(status);
  edit('0.35');
  await screen.findByRole('alert');
  expect(screen.getByLabelText(/変更後の値/u)).toHaveValue(0.35);
  expect(screen.queryByText('非公開の応答')).toBeNull();
  if (status===409) expect(screen.getByRole('button',{name:'現在値を保存'})).toBeDisabled();
  expect(writes).toHaveBeenCalledTimes(1);
});

test('本人と一致しない会話に調整操作を表示しない',async()=>{
  const writes=mount(0,'another');
  await screen.findByRole('alert');
  expect(screen.queryByText('調整と再構築')).toBeNull();
  expect(writes).not.toHaveBeenCalled();
});

test('信念の真偽と目標の状態・優先度を記録ごとに編集する',async()=>{
  const writes=await opened();
  change('記録の種類','beliefs');
  change('作者が知る真偽','false');await saved();
  expect(writes).toHaveBeenLastCalledWith(path,'PUT',{generation:4,control:{update:{table:'beliefs',id:'b',fields:{truth:'false'}}}});
  change('記録の種類','goals');
  change('目標の状態','blocked');await saved();
  expect(writes).toHaveBeenLastCalledWith(path,'PUT',{generation:5,control:{update:{table:'goals',id:'g',fields:{status:'blocked'}}}});
  change(/優先度/u as unknown as string,'0.9');await saved();
  expect(writes).toHaveBeenLastCalledWith(path,'PUT',{generation:6,control:{update:{table:'goals',id:'g',fields:{priority:0.9}}}});
});
