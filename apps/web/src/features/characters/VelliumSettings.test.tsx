import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { CharacterState } from './State';
import { active, allowed, canAnalyze, validSettings, type Settings } from './VelliumSettings';

const settings = {
  chatMode:'rp' as const,
  engine:{enabled:true,subsystems:{emotions:false},mode:'balanced' as const,runInLightRp:false,
    contextTokenBudget:700,retrievalTopK:6,reflectionEveryMessages:0,weights:{lexical:1.3},memoryCapacity:700},
  profile:{enabled:true,subsystems:{beliefs:false},inertia:0.35,values:['丁寧'],baseline:{anger:0.4}},
  session:{enabled:true,subsystems:{goals:false},mode:null,lightRp:null},
};
const policy = {engine:'vellium',enabled:true,present:true,development_enabled:true,vellium:settings,
  locked_traits:[],traits:{},budget_chars:1250,analyze_automatically:false,interval:3,analysis_model:'owner-model'};
const state = {
  character:{name:'冬',character_id:'c',session_id:'s',owner_id:'owner',group:false},
  generation:12,policy,sources:[],analysis_status:'idle',
  projection:{vellium:{
    state:{emotions:{values:{},mood:0},relationships:[],development:{effective:{},notes:[]}},
    profile:{traits:{},lockedTraits:[]},salient:[],context:{text:'',usedTokens:0,includedMemoryIds:[]},
    data:{memories:[],goals:[],beliefs:[],events:[],done:[]},
    runs:[{kind:'analysis',message_id:'input',started_at:null,status:'failed',duration_ms:0},
      {kind:'development',status:'done',duration_ms:84},{kind:'reflection',status:'skipped',duration_ms:4}],
    retrievals:[
      {characterId:'c',messageId:'response',createdAt:null,budget:700,usedTokens:92,
        memories:[{content:'非公開の記憶本文'}],skipped:[{},{}],timings:{}},
      {characterId:'another',messageId:'foreign',budget:700,usedTokens:444,memories:[],skipped:[]},
    ],
  }},
};
function mount(baseline=false) {
  const [owner,setOwner]=createSignal('owner');
  const navigate=vi.fn();
  const write=vi.fn();
  vi.stubGlobal('fetch',async (url:string,init:RequestInit)=>{
    if (baseline && init.method==='POST') {
      expect(url).toBe('/api/conversations/s/character-engine/c/analysis');
      write(JSON.parse(String(init.body)));
      return Response.json({...state,generation:14});
    }
    expect(url).toBe('/api/conversations/s/character-engine/c');
    if (init.method!=='PUT') return Response.json(baseline ? {...state,sources:[
      {role:'assistant',kind:'baseline',message_id:'earlier',visible:true},
    ]} : state);
    const body=JSON.parse(String(init.body));
    write(body);
    return Response.json({...state,generation:13,policy:body.policy});
  });
  render(()=><CharacterState character="c" session="s" page={{online:true,route:{section:'characters',id:'c',sub:'s'},
    user:{id:owner(),username:'owner',display_name:'本人',auth_source:'local',role:'member'},navigate,registerGuard:()=>()=>{}}}/>);
  return {navigate,setOwner,write};
}
afterEach(()=>{vi.unstubAllGlobals();vi.restoreAllMocks();});

test('全体・会話・人物・在席と3層の機能制限を反映し、軽いRPの明示指定を優先する',()=>{
  const config:Settings=structuredClone(settings);
  const row={...policy,vellium:config};
  expect(active(row)).toBe(true);
  expect(allowed(row,'emotions')).toBe(false);
  expect(allowed(row,'beliefs')).toBe(false);
  expect(allowed(row,'goals')).toBe(false);
  config.chatMode='light_rp';
  expect(active(row)).toBe(false);
  config.session.lightRp=true;
  expect(active(row)).toBe(true);
  config.engine.runInLightRp=true;
  config.session.lightRp=false;
  expect(active(row)).toBe(false);
  config.session.lightRp=null;
  expect(active(row)).toBe(true);
  config.profile.subsystems.memory=false;
  expect(allowed(row,'reflection')).toBe(false);
  expect(allowed(row,'development')).toBe(false);
  expect(canAnalyze({...row,present:false})).toBe(false);
  config.profile.enabled=false;
  expect(canAnalyze(row)).toBe(false);
  config.chatMode='pure_chat';
  expect(active(row)).toBe(false);
  expect(validSettings(config)).toBe(true);
  config.engine.retrievalTopK=0;
  expect(validSettings(config)).toBe(false);
});

test('設定変更は指定した階層だけを更新し、重み・基礎感情・モデルを維持する',async()=>{
  const {write}=mount();
  fireEvent.click(await screen.findByText('記憶と人格の設定'));flush();
  const change=(label:string,value:string)=>{
    fireEvent.change(screen.getByLabelText(label),{target:{value}});flush();
  };
  const input=(label:RegExp,value:string)=>{
    fireEvent.input(screen.getByLabelText(label),{target:{value}});flush();
  };
  change('会話の種類','light_rp');
  change('この会話での軽いロールプレイ','true');
  change('動作モード','advanced');
  change('この会話の動作モード','lightweight');
  for (const key of ['エンジンの感情','キャラクターの記憶','この会話の関係','この会話を有効化']) {
    fireEvent.click(screen.getByLabelText(key));flush();
  }
  input(/背景文の上限（トークン）/u,'4001');
  expect(screen.getByText('設定を保存')).toBeDisabled();
  input(/背景文の上限（トークン）/u,'850');
  input(/検索する記憶の件数/u,'12');
  input(/振り返りの間隔/u,'30');
  input(/感情の慣性/u,'0.6');
  fireEvent.click(screen.getByText('設定を保存'));flush();
  await screen.findByText('変更を保存しました。');
  expect(write).toHaveBeenCalledWith({generation:12,policy:{...policy,vellium:{
    chatMode:'light_rp',
    engine:{...settings.engine,mode:'advanced',contextTokenBudget:850,retrievalTopK:12,reflectionEveryMessages:30,subsystems:{emotions:true}},
    profile:{...settings.profile,inertia:0.6,subsystems:{beliefs:false,memory:false}},
    session:{...settings.session,mode:'lightweight',lightRp:true,enabled:false,subsystems:{goals:false,relationships:false}},
  }}});
});

test('停止中の応答は本人が明示した場合だけ対象に含める',async()=>{
  const {write}=mount(true);
  const button=await screen.findByRole('button',{name:'停止中の応答も分析'});
  expect(write).not.toHaveBeenCalled();
  fireEvent.click(button);
  await waitFor(()=>expect(write).toHaveBeenCalledWith({generation:12,backfill:true}));
  await waitFor(()=>expect(screen.queryByText('停止中の応答も分析')).toBeNull());
});

test('本人に限り実行と検索の記録を表示し、未計測・ゼロ・他の人物の記録を区別する',async()=>{
  const {navigate,setOwner}=mount();
  await screen.findByText('分析の実行履歴');
  expect(screen.getByText(/成長.*完了.*84 ms/u)).toBeInTheDocument();
  expect(screen.getByText(/振り返り.*見送り.*4 ms/u)).toBeInTheDocument();
  expect(screen.getByText(/時刻不明.*分析.*失敗.*0 ms/u)).toBeInTheDocument();
  expect(screen.getByText(/時刻不明.*所要時間不明/u)).toBeInTheDocument();
  expect(screen.getByText(/採用 1件.*見送り 2件.*92 \/ 700/u)).toBeInTheDocument();
  expect(screen.queryByText(/非公開の記憶本文|444/u)).toBeNull();
  fireEvent.click(screen.getByText('応答を確認'));
  expect(navigate).toHaveBeenCalledWith('chat','s','response');
  setOwner('other');flush();
  await waitFor(()=>expect(screen.getByRole('alert')).toHaveTextContent('所有者'));
  expect(screen.queryByText('分析の実行履歴')).toBeNull();
  expect(screen.queryByText('記憶と人格の設定')).toBeNull();
});

test('以前の分析モデル指定を明示的に解除し、要約モデルの単一選択へ戻せる',async()=>{
  const {write}=mount();
  fireEvent.click(await screen.findByText('記憶と人格の設定'));flush();
  expect(screen.queryByLabelText('分析モデル')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'個別指定を解除'}));flush();
  fireEvent.click(screen.getByText('設定を保存'));flush();
  await screen.findByText('変更を保存しました。');
  expect(write).toHaveBeenCalledWith({generation:12,policy:{...policy,analysis_model:''}});
});
