// Node 24+. Evaluate only the pinned TypeScript sources, without loading a DB or model.
import { registerHooks, stripTypeScriptTypes } from 'node:module';
import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { posix } from 'node:path';
import assert from 'node:assert/strict';

const revision = '49be0c0b3bf6c82b7bd429059db486c9a884d233';
const root = process.argv[2];
if (!root) throw Error('Usage: node scripts/vellium_golden.mjs <Vellium git checkout> [--write]');
const ce = 'server/modules/characterEngine/';
const files = new Set(['src/shared/tokenEstimate',ce+'reflection',ce+'analysis',ce+'stateFold',ce+'contextBuilder','src/shared/types/characterEngine','src/shared/characterEngineSettings',
  'src/shared/sceneLevels','server/domain/rpEngine','server/domain/lorebooks', ...['attendance','personality','relationships',
    'config','emotions','lifecycle','retrieval','text'].map(name => ce+name)]);
const blocked = new Map([
  ['server/db','db now'],['server/services/rag','ftsQuery'],[ce+'model',''],
  [ce+'embeddings','cosine embedQuery ensureVectors'],
  [ce+'repository','insertEvent insertGoal insertMemory contentHash lexicalMemoryCandidates retrievalMemoryCandidates baselineUnanalyzedHistory']
]);
registerHooks({
  resolve(specifier, context, next) {
    if (specifier === 'crypto') return next('node:crypto',context);
    if (specifier.startsWith('vellium:')) return {url:specifier,shortCircuit:true};
    if (!context.parentURL?.startsWith('vellium:')) return next(specifier,context);
    const path = posix.join(posix.dirname(context.parentURL.slice(8)),specifier.replace(/\.js$/,''));
    return {url:'vellium:'+path,shortCircuit:true};
  },
  load(url, context, next) {
    if (!url.startsWith('vellium:')) return next(url,context);
    const path = url.slice(8);
    let source;
    if (blocked.has(path)) {
      source = blocked.get(path).split(' ').filter(Boolean).map(name =>
        'export function '+name+'(){throw Error("unexpected external dependency")}').join('\n');
    } else {
      assert(files.has(path),path);
      const code = execFileSync('git',['-C',root,'show',revision+':'+path+'.ts'],
        {encoding:'utf8',windowsHide:true});
      source = stripTypeScriptTypes(code);
    }
    if(path===ce+'model') source += `
      export function assertCurrent(params){if(!params.isCurrent()) throw Error('stale');}
      export function callHelperJson({system,user,schemaName,schema,maxTokens}){
        // Stop exactly at dispatch, before the upstream transaction.
        throw {captured:{system,user,schemaName,schema,maxTokens}};
      }
    `;
    if(path===ce+'repository') source += `
      export function listVisibleMemories(scope){return scope.memories;}
      export function listBeliefs(scope){return scope.beliefs;}
      export function listGoals(scope){return scope.goals;}
      export function acceptedTail(scope){return {position:scope.tail};}
      export function listVisibleEvents(scope, {kinds,uptoPosition}){
        return scope.events.filter(e=>kinds.includes(e.kind) && e.position<=uptoPosition && !e.reverted);
      }
      export function getSnapshot(){return null;}
      export function putSnapshot(){throw Error('unexpected snapshot write');}
      export function eventFingerprint(){throw Error('unexpected snapshot lookup');}
    `;
    return {format:'module',shortCircuit:true,source};
  }
});
const [a,p,r,c,e,l,m,rp] = await Promise.all(['attendance','personality','relationships',
  'config','emotions','lifecycle','retrieval','rp'].map(n=>import('vellium:'+(n==='rp'?'server/domain/rpEngine':ce+n))));
const date='2026-12-20T00:00:00.000Z';
Date.now=()=>Date.parse(date);
Math.random=()=>{throw Error('unexpected randomness')};
const profile={traits:{neuroticism:0.9,extraversion:0.2,agreeableness:0.1,openness:0.8},
  lockedTraits:['openness','invalid'],values:['自由','自由','誠実'],inertia:0.25,thinSkin:0.9};
const settings=[{}, {mode:'advanced',analysisMaxTokens:900.5,analysisTemperature:0.45},
  {mode:'lightweight',analysisTemperature:2,analysisMaxTokens:20,weights:{semantic:0.35},subsystems:{development:true}}];
const normalized=c.normalizeProfile('A',profile,date);
const baseline=e.deriveBaseline(normalized.traits);
const sensitivity=e.deriveSensitivity(normalized.traits);
const event={deltas:{anger:0.8,sadness:0.4,happiness:0.6,affection:-0.2,energy:0},intensity:0.8,tags:['Joke']};
const frozen=['emotion.dominance'];
const change=e.applyEmotionEvent(e.initialEmotionState(baseline),event,
  {sensitivity,globalSensitivity:1,inertia:normalized.inertia,thinSkin:normalized.thinSkin,frozen:new Set(frozen)});
const after=e.decayEmotions(change.state,12,new Set(frozen));
const ctx={traits:p.DEFAULT_TRAITS,forgiveness:0.5,thinSkin:0.5};
const deltas={trust:1,affection:0.6,resentment:0.75};
const relation=r.decayRelationship(r.applyRelationshipEvent(r.newRelationship('user','Robin'),deltas,1,'約束を守った',ctx),8,ctx);
const recorded=[['["A"]','A',['A']],['["A"]','P',[]],[null,'P',['P']],['null','P',[]],['[','A',[]]];
const memories=['recent','old'].map((id,i)=>({id,chatId:'chat',branchId:'old',characterId:'A',
  content:i?'Robin returned the red book to Alice':'Small talk',type:'episodic',importance:i?0.95:0.1,
  emotionalImpact:0.2,confidence:0.9,entities:i?['Robin']:[],tags:[],sourceMessageIds:[id+'-source'],
  sourceMemoryIds:[],contradicts:[],anchorMessageId:id+'-source',position:i?1:9999,sceneLabel:'library',
  createdAt:date,updatedAt:date,lastRecalledAt:null,recallCount:0,pinned:!!i,status:'active',
  origin:'analysis',consolidatedInto:null,resolved:false}));
const query={queryText:'book',sceneEntities:['Robin'],currentValence:0.1,tailPosition:10000,recencyHalfLife:50,
  weights:{semantic:0.4,lexical:0.2,importance:0.15,recency:0.1,emotional:0.05,entity:0.05,scene:0.025,unresolved:0.025},
  lexicalRanks:{old:-1e-12,recent:-2e-13},semantic:{old:0.9,recent:-0.5}};
const scored=m.scoreMemories(memories,{...query,lexicalRanks:new Map(Object.entries(query.lexicalRanks)),
  semantic:new Map(Object.entries(query.semantic))});
const selected=m.selectMemories(scored,{topK:2,promptMessageIds:new Set()});
const prompt={blocks:[{kind:'scene',enabled:true,order:2,content:''},{kind:'character',enabled:true,order:1,content:''}],
  characterCard:{name:'葵',greeting:'こんにちは、{{user}}'},sceneState:{mood:'calm',pacing:'slow',variables:{initiative:'50',weather:'rain',location:'inn'}},
  intensity:0.8,userName:'海',defaultSystemPrompt:'Hello {{char}}',censorshipMode:'Filtered',responseLanguage:'Japanese'};
const timeline=[{role:'user',content:'本はどこ？'},{role:'assistant',content:'図書館に返したよ。'}];
const system=rp.buildSystemPrompt(prompt);
const messages=rp.buildMessageArray(system,timeline,'夕方','前回の会話','葵','海','');
const branch={chatId:'chat',branchId:'old'};
const old=l.registerEngineWork(branch), other=l.registerEngineWork({...branch,branchId:'other'});
l.invalidateEngineWork(branch);
const replacement=l.registerEngineWork(branch);
const active=()=>[old,other,replacement].map(job=>job.isCurrent());
const lifecycle=[active()];
l.invalidateEngineWork();
lifecycle.push(active());
for(const work of [old,other,replacement])work.finish();
const fold=await import('vellium:'+ce+'stateFold');
const context=await import('vellium:'+ce+'contextBuilder');
const events=[
  {kind:'relationship',position:1,target:'user',importance:1,payload:{name:'海',deltas,interpretation:'約束を守った'}},
  {kind:'emotion',position:1,payload:{...event,source:'user'}},
  {kind:'trait',position:1,payload:{evidence:2,deltas:{openness:1,agreeableness:-0.3}}},
  {kind:'trait_note',position:1,id:'note',createdAt:date,payload:{note:'少し慎重になった'}},
  {kind:'time',position:1,payload:{minutes:120}},
  {kind:'manual_emotion',position:1,payload:{values:{fear:0.75}}}
];
const enabled={enabled:true,subsystems:{development:true}};
const engine=c.engineSettings({characterEngine:enabled});
const options={profile:normalized,engine,frozen,name:'葵'};
const states=[events,events.slice(0,3),events.filter(entry=>entry.kind!=='emotion')].map(rows=>
  fold.computeCharacterState({characterId:'A',tail:1,events:rows},options));
const scene={name:'葵',userName:'海',beliefs:[{kind:'secret',status:'active',statement:'鍵は本の中',entities:[],subject:'鍵',confidence:0.93}],
  goals:[{kind:'promise',title:'本を返す',priority:0.7,status:'active'}],sceneEntities:['Robin'],queryText:'book'};
const contexts=[120,700].map(budget=>context.buildCharacterContext({...scene,budget,state:states[0],profile:normalized,
  subsystems:engine.subsystems,memories:selected.selected}));
const analysis=await import('vellium:'+ce+'analysis');
const notes={memories:[{ref:'M1',id:'memory',text:'鍵は机の上'}],
  beliefs:[{ref:'B1',id:'belief',text:'鍵を失くした'}],goals:[{ref:'G1',id:'goal',text:'鍵を探す'}]};
const analysisInput={userName:'海',recent:[{speaker:'海',content:'小声で話すね。'}],
  messages:[{ref:'T1',id:'one',speaker:'海',role:'user',content:'鍵は本の中だよ。',position:4},
    {ref:'T2',id:'two',speaker:'葵',role:'assistant',content:'秘密にするね。',position:5}],
  characters:[{id:'A',name:'葵',present:true,subsystems:engine.subsystems,brief:'慎重',notes},
    {id:'B',name:'ヒメ',present:false,subsystems:engine.subsystems,brief:'不在',notes:{memories:[],beliefs:[],goals:[]}}]};
const resolve={userName:'海',participants:{葵:'A',ヒメ:'B'},minImportance:0.2};
const memory={type:'episodic',content:'海が鍵の場所を教えた',source:['T2',' t1 ','T2'],
  importance:0.8,confidence:1.3,contradicts:['M1','M9']};
const entry={name:'葵',perceived:true,memories:[memory,{...memory,source:['T1','invalid']}],
  emotions:[{source:'T1',cause:'海',deltas:{curiosity:1.2,invalid:1},tags:['Surprise']}],
  relationships:['海','葵','架空の人物'].map(target=>({target,source:'T1',deltas:{trust:0.3}})),
  beliefs:[{source:'T1',kind:'secret',statement:'鍵は本の中',told_by:'海'}],
  belief_updates:[{ref:'b1',source:'T1',confidence_delta:-1,retract:true}],
  goals:[{source:'T2',title:'秘密を守る',kind:'promise',horizon:'long'}],
  goal_updates:[{ref:'G1',source:'T2',status:'completed',progress_delta:2}]};
const raw={characters:[entry,{...entry,name:'ヒメ'},entry],scene:'図書館',story_minutes_elapsed:12};
const analyses=[false,true].map(fullSchema=>{
  const input={...analysisInput,fullSchema};
  return {system:analysis.buildAnalysisSystemPrompt(fullSchema),user:analysis.buildAnalysisUserPrompt(input),
    schema:analysis.analysisSchema(fullSchema),
    normalized:analysis.normalizeAnalysis(raw,input,{...resolve,participants:new Map(Object.entries(resolve.participants))})};
});
const reflection=await import('vellium:'+ce+'reflection');
const reviewScope={characterId:'A',memories:[memories[1],memories[0]],beliefs:scene.beliefs,goals:scene.goals};
const sinceMessageIds=['old-source','recent-source'];
const reviews=[];
for(const reflect of [true,false]){
  const subsystems={...engine.subsystems,reflection:reflect};
  try {
    await reflection.runReflection({scope:reviewScope,name:'葵',userName:'海',state:states[0],engine,
      subsystems,sinceMessageIds:new Set(sinceMessageIds),isCurrent:()=>true});
    assert.fail('missing reflection dispatch');
  } catch(error) {
    if(!error.captured) throw error;
    reviews.push(error.captured);
  }
}
const cadences=settings.flatMap(characterEngine=>{
  const config=c.engineSettings({characterEngine});
  return [config,{...config,analysisEveryTurns:3,reflectionEveryMessages:7}].map(value=>c.modeCadence(value,value.mode));
});
// LoreBook: card import, trigger, prompt-stack injection and World Info round trip.
const lorebooks=await import('vellium:server/domain/lorebooks');
const lore={card:{name:'葵',character_book:{description:' 町の伝承 ',entries:[
  {id:'1',comment:'図書館',key:['Library','library','  '],content:' 古い図書館の噂 ',position:'after_history',order:'7.9'},
  {uid:2,keys:['鍵'],secondary_keys:['本','机'],selective:true,selectiveLogic:1,content:'鍵の伝承',position:4},
  {content:'常にある',constant:true,priority:-1.5,position:'before_char'},
  {content:'無効',constant:true,disable:true},
  {content:'C++の話',keys:['c++'],position:0},
  {content:'   '}]}},
  texts:['the LIBRARY is quiet','「鍵」と「本」','myC++17'],
  blocks:rp.DEFAULT_PROMPT_BLOCKS.map(block=>block.kind==='lore'?{...block,enabled:true}:block)};
const loreBook=lorebooks.parseCharacterLoreBook(lore.card);
const loreTriggered=lorebooks.getTriggeredLoreEntries(loreBook.entries,lore.texts);
const loreBlocks=lorebooks.injectLoreBlocks(lore.blocks,loreTriggered);
const loreWorldInfo=lorebooks.serializeSillyTavernWorldInfo(loreBook);
const loreExpected={book:loreBook,triggered:loreTriggered,blocks:loreBlocks,
  system:rp.buildSystemPrompt({...prompt,blocks:loreBlocks}),worldInfo:loreWorldInfo,
  reparsed:lorebooks.parseSillyTavernWorldInfo(loreWorldInfo)};
const result={revision,input:{lore,reviewScope,sinceMessageIds,analysisInput,resolve,raw,events,enabled,scene,date,profile,settings,event,frozen,deltas,recorded,memories,query,prompt,timeline,sceneOrder:Object.keys(prompt.sceneState.variables)},
  expected:{lore:loreExpected,cadences,reviews,analyses,states,contexts,normalized,settings:settings.map(characterEngine=>c.engineSettings({characterEngine})),
    baseline,sensitivity,change,after,description:e.describeEmotionState(after),relation,
    attendance:recorded.map(args=>a.wasPresent(...args)),scored,selected,system,messages,lifecycle}};
// Keep the reference decimals lossless even with a non-roundtrip JSON reader.
const exact = (_, value) => typeof value === 'number' && !Number.isInteger(value)
  ? { $f64: String(value) } : value;
result.expected = JSON.parse(JSON.stringify(result.expected,exact));
const fixture=new URL('../crates/core/src/vellium/golden.json',import.meta.url);
if(process.argv[3]==='--write')writeFileSync(fixture,JSON.stringify(result,null,2)+'\n');
else assert.deepEqual(JSON.parse(readFileSync(fixture,'utf8')),JSON.parse(JSON.stringify(result)));
console.log('Vellium reference verified',revision);
