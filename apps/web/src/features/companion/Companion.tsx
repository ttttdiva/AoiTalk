import { createEffect, createSignal, For, onCleanup, onSettled, Show, untrack } from 'solid-js';
import type { RoomTurn } from '../chat/roomLink';
import { Front, hasModel3d, model3dPages, sendTouch, type FrontLife, type FrontMove, type FrontRange, type FrontSaid, type FrontSay, type FrontView, type Model3d } from './Front';
import {
  arrivalLine,
  buildLineMap,
  fetchCompanionLines,
  fetchCompanionMoment,
  greetingSceneFor,
  IDLE_AFTER_MS,
  IDLE_EVERY_MS,
  lifeLine,
  markCompanionSeen,
  momentLine,
  pickFromScene,
  returnSceneFor,
  sharingLine,
  useCompanionLines,
  type CompanionLinesPayload,
  type CompanionMomentPayload,
  type LineMap,
  type PickedLine,
} from './lines';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { LinesPanel } from './LinesPanel';
import { feelingOf, type Feeling } from './feeling';
import type { CompanionReaction } from './feeling';
import { Icon } from '../../Icon';
import { Glyph, type GlyphName } from './Glyph';
import { HeartPlate } from './Heart';
import { Scenery, SceneThumb } from './Scenery';
import { scenery } from './living/poses';
import { createConversationMic } from './conversationMic';
import { createCompanionVoice } from './voice';
import { expressionFor, finishedSentences, splitSentences } from './speech';
import { createDialogue, replyTo, type CharacterBinding, type Gesture, type Mood, type Reply } from './dialogue';
import { advanceLife, chooseActivity, createLife, finishWork, removeWork, type Activity, type LifeHints } from './life';
import { connectRoom, type Room } from './sync';
import { bound, furniture, type Item, type View } from './space';
import { answerWith, spoken, talkIn } from './talk';
import { loadR18, R18Menu, R18Storage, saveR18, type R18State } from './r18';
import { react, touchRecord, type Contact, type Reaction } from './pose';
import { Stage } from './Stage';
import { Media } from './Media';
import Mind from './Mind';
import type { JSX } from '@solidjs/web';
import type { ScreenProps } from '../../platform';
import css from './room.module.css';

const activities:Record<Activity,string>={write:'ノートを書く',read:'読書',draw:'絵を描く',music:'作曲',rest:'休憩'};
const gifts={tea:'お茶',flower:'花瓶',plush:'ぬいぐるみ',none:'片付ける'};
const scenes={home:'自宅',sea:'海辺',night:'夜の街',plain:'背景なし'};
const lights={auto:'時刻に連動',day:'昼',evening:'夕暮れ',night:'夜'};
const skies={auto:'おまかせ',clear:'晴れ',rain:'雨',snow:'雪'};
const ranges:Record<FrontRange,string>={full:'全身',knee:'膝上',upper:'上半身',face:'顔',room:'部屋全体'};
const distances=[['部屋全体',.86,0,false],['全身',1.02,0,true],['いつもの距離',1.28,0,false],['隣',1.52,60,false],['顔の近く',1.93,0,false]] as const;
const neutral:Reaction={mood:'neutral',text:'',strength:0,gesture:'none'};
const activityGlyphs:Record<Activity,GlyphName>={write:'pen',read:'book',draw:'palette',music:'music',rest:'cup'};
const lightGlyphs:Record<Room['light'],GlyphName>={auto:'clock',day:'sun',evening:'sunset',night:'moon'};
const skyGlyphs:Record<Room['weather'],GlyphName>={auto:'spark',clear:'sun',rain:'rain',snow:'snow'};
type Panel='talk'|'touch'|'lines'|'room'|'view'|'share'|'works'|'album'|'';
type Tab='front'|'front3d'|'life';
type FaceModel='live2d'|Model3d;
const faceModelLabels:Record<FaceModel,string>={live2d:'Live2D','108':'3D・108','112':'3D・112','113':'3D・113',aoi:'3D・112'};
type Character3d='hime'|'aoi';
const characterLabels:Record<Character3d,string>={hime:'鳴花ヒメ',aoi:'琴葉葵'};
const modelCharacter:Record<Model3d,Character3d>={'108':'hime','112':'hime','113':'hime','aoi':'aoi'};
const model3dKey='aoitalk-companion-model3d';
const voiceEnabledKey='aoitalk-companion-voice-enabled';
const voiceVolumeKey='aoitalk-companion-voice-volume';
const talkZoomKey='aoitalk-companion-talk-zoom';
function storedModel3d():Model3d {
  try { const stored=localStorage.getItem(model3dKey); return stored==='108'||stored==='112'||stored==='aoi' ? stored : '113'; } catch { return '113'; }
}
function storedBool(key:string, fallback:boolean):boolean {
  try { const v=localStorage.getItem(key); return v==='0'||v==='false'?false:v==='1'||v==='true'?true:fallback; } catch { return fallback; }
}
function storedVolume():number {
  try { const v=Number(localStorage.getItem(voiceVolumeKey)??1); return Number.isFinite(v)&&v>=0&&v<=1?v:1; } catch { return 1; }
}
type Message={self:boolean;text:string};
interface Props { owner:string; session?:string|undefined; back:()=>void; standalone:boolean; binding?:CharacterBinding;
  /** 「記憶と状態」に使う画面の文脈。無ければ入口を出さない。 */
  page?:ScreenProps|undefined;
  /** 会話を隣に出しているときの受け答え。部屋は会話欄を持たず、返事を演じる。 */
  turn?:(()=>RoomTurn|undefined)|undefined }

/** The view of one model page, and the way to change it. */
function pageView(){
  const [view,setView]=createSignal<FrontView>({view:'knee',zoom:1});
  const move:FrontMove=()=>{};
  return {view,setView,move};
}

/** One of a few: every choice in sight, picked with one press. */
function Choice<T extends string>(p:{label:string; labels:Record<T,string>; value:T|undefined; change:(key:T)=>void;
  glyphs?:Record<T,GlyphName>; art?:(key:T)=>JSX.Element; disabled?:boolean}){
  return <section class={css.group}><h3>{p.label}</h3>
    <div class={css.choice} data-art={p.art?true:undefined} data-count={Object.keys(p.labels).length} role="group" aria-label={p.label}>
      <For each={Object.keys(p.labels) as T[]}>{key=>
        <button aria-pressed={p.value===key?'true':'false'} disabled={p.disabled} onClick={()=>p.change(key)}>
          {p.art?.(key)}<Show when={p.glyphs}>{all=><Glyph name={all()[key]}/>}</Show><span>{p.labels[key]}</span></button>}</For>
    </div></section>;
}

export default function Companion(props:Props) {
  const [draft,setDraft]=createSignal('');
  const [messages,setMessages]=createSignal<Message[]>([]);
  const dialogue={draft,setDraft,messages,setMessages};
  return <Room {...props} dialogue={dialogue}/>;
}

function Room(props:Props & {dialogue:{
  draft:()=>string; setDraft:ReturnType<typeof createSignal<string>>[1];
  messages:()=>Message[]; setMessages:ReturnType<typeof createSignal<Message[]>>[1];
}}) {
  const {draft,setDraft,messages,setMessages}=untrack(()=>props.dialogue);
  // Commands may follow one another before Solid publishes the new view.
  let current:Room={life:createLife(Date.now()),scene:'home',gift:'none',light:'auto',weather:'auto',decor:{}};
  const [room,setRoom]=createSignal(current);
  function receive(state:Room){current=state;setRoom(state)}
  const [status,setStatus]=createSignal('');
  const [mind,setMind]=createSignal(false);
  // Read again after the state screen was open: it may have been changed there.
  const [looked,setLooked]=createSignal(0);
  const [live,setLive]=createSignal<CompanionReaction|null|undefined>();
  const [panel,setPanel]=createSignal<Panel>(untrack(()=>props.standalone||props.turn)?'':'talk');
  const [tab,setTab]=createSignal<Tab>('front');
  // The room and the 3D model are built on the first visit and then stay: she does not start over at every tab switch.
  const [visited,setVisited]=createSignal(false);
  // Each 3D model is built on its first visit and then stays, like the tabs themselves.
  const [visited3d,setVisited3d]=createSignal<Model3d[]>([]);
  const [models3d,setModels3d]=createSignal<Model3d[]>([]);
  const [chosen3d,setChosen3d]=createSignal<Model3d>(storedModel3d());
  const model3d=()=>models3d().length>0;
  const chosen=():Model3d=>models3d().includes(chosen3d())?chosen3d():(models3d()[0]??chosen3d());
  // Character and model are separate choices: Aoi is a character, not one of Hime's models.
  const character=():Character3d=>modelCharacter[chosen()];
  // Live2D and life are Hime's; Aoi only has her 3D model.
  const shownCharacter=():Character3d=>tab()==='front3d'?character():'hime';
  const faceModel=():FaceModel=>tab()==='front'?'live2d':chosen();
  const faceModels=():FaceModel[]=>shownCharacter()==='aoi'?['aoi']
    :['live2d',...models3d().filter(model=>modelCharacter[model]==='hime')];
  const [lastFace,setLastFace]=createSignal<'front'|'front3d'>('front');
  const [himeModel,setHimeModel]=createSignal<Model3d>(storedModel3d()==='aoi'?'113':storedModel3d());
  function visit3d(model:Model3d){setVisited3d(list=>list.includes(model)?list:[...list,model])}
  function choose3d(model:Model3d){
    setChosen3d(model);visit3d(model);
    if(model!=='aoi')setHimeModel(model);
    try { localStorage.setItem(model3dKey,model); } catch { /* 保存領域が無効 */ }
  }
  function chooseCharacter(next:Character3d){
    if(next==='aoi'){choose3d('aoi');select('front3d','aoi');return}
    const model=models3d().includes(himeModel())?himeModel():(models3d().find(m=>m!=='aoi')??himeModel());
    choose3d(model);
    if(tab()==='life')select('front3d',model);
  }
  function chooseFaceModel(model:FaceModel){
    if(model==='live2d'){select('front');return}
    choose3d(model);select('front3d',model);
  }
  const [doing,setDoing]=createSignal('');
  const [engaged,setEngaged]=createSignal(false);
  const [welcomeUntil,setWelcomeUntil]=createSignal(-Infinity);
  const [viewing,setViewing]=createSignal(false);
  const [feeling,setFeeling]=createSignal<Feeling|undefined>();
  // The character engine answers for this conversation: talk there instead of the local stand-in lines.
  const [linked,setLinked]=createSignal(false);
  let touches=Promise.resolve(), hiddenAt=0;
  const [view,setView]=createSignal<View>({zoom:1.28,offset:0,editing:false,selected:'desk'});
  const models={front:pageView(),front3d:pageView(),front3d112:pageView(),front3d113:pageView(),front3db:pageView()};
  const [inRoom113,setInRoom113]=createSignal(false);
  const using113=()=>tab()==='front3d'&&chosen()==='113';
  const living=()=>tab()==='life'||(using113()&&inRoom113());
  const model=()=>tab()==='front3d'?model3dPage():models.front;
  const model3dPage=()=>models[model3dPages[chosen()]];
  // Each 3D model reports its own way of spending time; the panel follows the chosen one.
  const [life108,setLife108]=createSignal<FrontLife>({now:'home',doing:'',choices:[]});
  const [life112,setLife112]=createSignal<FrontLife>({now:'home',doing:'',choices:[]});
  const [life113,setLife113]=createSignal<FrontLife>({now:'home',doing:'',choices:[]});
  const life3d=()=>chosen()==='113'?life113():chosen()==='112'?life112():chosen()==='108'?life108():{now:'home',doing:'',choices:[]};
  const [voiceEnabled,setVoiceEnabledState]=createSignal(storedBool(voiceEnabledKey,true));
  const [r18,setR18State]=createSignal<R18State>(loadR18());
  const setR18=(next:R18State)=>{setR18State(next);saveR18(next)};
  const [voiceVolume,setVoiceVolumeState]=createSignal(storedVolume());
  const [talkZoom,setTalkZoomState]=createSignal(storedBool(talkZoomKey,true));
  const muted=()=>!voiceEnabled();
  const speaking=()=>voiceEnabled();
  const [action,setAction]=createSignal<Reaction>(neutral);
  const [hidden,setHidden]=createSignal(false);
  // A line belongs to the page shown when it was said: another page does not repeat it later.
  const [say,setSay]=createSignal<FrontSay&{to:Tab}|undefined>();
  const sayOn=(page:Tab)=>{const line=say();return line?.to===page?line:undefined};
  const [said,setSaid]=createSignal<FrontSaid&{to:Tab}|undefined>();
  const saidOn=(page:Tab)=>{const done=said();return done&&(done.clear||done.to===page)?done:undefined};
  const [linesData,setLinesData]=createSignal<CompanionLinesPayload|null>(null);
  const [lineMap,setLineMap]=createSignal<LineMap|undefined>(undefined);
  const [moment,setMoment]=createSignal<CompanionMomentPayload|null>(null);
  let lastSpokenText='';
  let frontSeq=0, speechToken=0, idleIndex=0, nextIdle=Date.now()+IDLE_AFTER_MS;
  function emitSaid(clear=false, target:Tab=tab()){
    if(clear||target!=='life')setSaid({to:target,seq:++frontSeq,...(clear?{clear:true}:{})});
  }
  const lineCharacter='meika_hime';
  async function reloadLines(){
    if(props.session==='offline')return;
    const data=await fetchCompanionLines(lineCharacter).catch(()=>null);
    if(!data)return;
    setLinesData(data);
    setLineMap(buildLineMap(data.lines));
  }
  function markLineUsed(id?:string){
    if(!id||props.session==='offline')return;
    void useCompanionLines(lineCharacter,[id]).catch(()=>{});
  }
  /** The words stay on screen until her voice has said them. */
  function voiceLine(text:string,id:string){
    const asked=Date.now(), to=tab(), line=Object.values(lineMap()??{}).flat().find(l=>l.id===id);
    let mySeq=frontSeq;
    void voice.speakLine(text,id,()=>{
      if(untrack(tab)===to&&to!=='life'&&Date.now()-asked>400){
        mySeq=++frontSeq;
        setSay({to,seq:mySeq,text,mood:'neutral',strength:.4,gesture:'none',voiced:true,...(line?.face?{face:line.face}:{})});
      }
    }).finally(()=>{if(frontSeq===mySeq)emitSaid(false,to)});
  }
  /** She said a line on the page. Without a recording there, the room gives it her voice. */
  function lineSaid(id:string,text:string,recorded:boolean){
    lastSpokenText=text;markLineUsed(id);
    if(speaking()&&(!recorded||mic.enabled())&&!pending)voiceLine(text,id);
  }
  function pickSceneLine(scene:string,vars?:Record<string,string|number>):PickedLine|null{
    const picked=pickFromScene(scene,lineMap()??null,lastSpokenText,vars);
    if(picked){lastSpokenText=picked.text;markLineUsed(picked.id);}
    return picked;
  }
  const [listening,setListening]=createSignal(false);
  const [error,setError]=createSignal('');
  const [focus,setFocus]=createSignal({x:0,y:0,until:0});
  const [burst,setBurst]=createSignal({at:-Infinity,contact:false});
  const voice=createCompanionVoice(text=>setDraft(t=>t+text),untrack(voiceVolume));
  const mic=createConversationMic({
    turn:()=>props.turn?.(), session:()=>props.session, embedded:untrack(()=>!!props.turn),
    blocked:()=>!root?.getClientRects().length||listening()||voice.phase()!=='idle', send:text=>send(text)
  });
  function setVoiceEnabled(next:boolean){
    setVoiceEnabledState(next);
    try { localStorage.setItem(voiceEnabledKey,next?'1':'0'); } catch { /* 保存領域が無効 */ }
    if(!next){
      voice.mute();
      if(say()?.voiced)emitSaid(false);
    }
  }
  function setVoiceVolume(next:number){
    const clamped=Number.isFinite(next)?Math.max(0,Math.min(1,next)):1;
    setVoiceVolumeState(clamped);
    voice.setVolume(clamped);
    try { localStorage.setItem(voiceVolumeKey,String(clamped)); } catch { /* 保存領域が無効 */ }
  }
  function setTalkZoom(next:boolean){
    setTalkZoomState(next);
    try { localStorage.setItem(talkZoomKey,next?'1':'0'); } catch { /* 保存領域が無効 */ }
  }
  const preview=createDialogue(untrack(()=>props.binding));
  const reply:CharacterBinding=(input,signal)=>linked()&&props.session&&!props.binding?talkIn(props.session,undefined,hearProgress,r18().enabled)(input,signal):preview(input,signal);
  let sync:ReturnType<typeof connectRoom>|undefined;
  let pending:AbortController|undefined, lifeHints:LifeHints={};
  let root!:HTMLElement, transcript:HTMLDivElement|undefined;
  let capture:()=>Promise<Blob>=()=>Promise.reject(new Error('準備中です。'));
  let end=0,turn=0,lastInteraction=Date.now(),paused=false,quiet=false;
  let nextInvite=lastInteraction+150000;
  const life=()=>room().life;
  const media=()=>{const p=panel();return p==='share'||p==='works'||p==='album'?p:undefined};
  function commit(change:Partial<Room>){
    receive({...current,...change});sync?.save(current);
  }
  function tick(){
    const now=feeling();
    commit({life:advanceLife(current.life,Date.now(),paused,{...(now?{mood:now.tone,energy:now.energy}:{}),...lifeHints})});
  }
  function activity(a:Activity){
    tick();commit({life:chooseActivity(current.life,a,Date.now())});
  }
  const asleep=()=>/眠ってる|うとうと|お昼寝/.test(doing());
  function open(p:Panel) {
    const was=panel();
    if(p==='room'&&tab()==='front')select('life');
    if(p!=='share')setViewing(false);
    if(p!=='talk'&&['starting','recording','recognizing'].includes(voice.phase()))interrupt();
    setPanel(p);
    if(p!=='room')setView(v=>({...v,editing:false}));
    if(p==='talk'){scroll();refocus('textarea',matchMedia('(hover: hover)').matches)}
    else refocus(p?'aside button':`nav [data-panel="${was}"]`);
  }
  /** The pressed button may have gone with its panel: the keyboard goes on from what took its place. */
  function refocus(target:string,always=false){
    setTimeout(()=>{
      const at=document.activeElement;
      if(always||!at||at===document.body)root?.querySelector<HTMLElement>(target)?.focus({preventScroll:true});
    });
  }
  function scroll(){
    queueMicrotask(()=>{if(transcript)transcript.scrollTop=transcript.scrollHeight});
  }
  function add(text:string,self=false){
    if(!text)return;
    setMessages(rows=>[...rows.slice(-99),{self,text}]);scroll();
  }
  function interrupt(){
    ++speechToken;
    clearTimeout(settling);
    pending?.abort();pending=undefined;early=undefined;
    voice.cancel();setListening(false);setAction(neutral);setSay(undefined);emitSaid(true);setEngaged(false);
    lastInteraction=Date.now();end=0;
    if(paused){tick();paused=false}
  }
  function perform(r:Reaction,hold=2500,log=false,passive=false,extra?:{id?:string|undefined;face?:string|undefined;motion?:string|undefined}){
    if(!passive){lastInteraction=Date.now();nextIdle=lastInteraction+IDLE_AFTER_MS;}
    setEngaged(!passive&&(!!r.text||r.gesture!=='none'));
    const to=tab();
    if(to!=='life'&&(r.text||r.gesture==='pet'||r.gesture==='highfive'||r.gesture==='touch'))
      setSay({to,seq:++frontSeq,text:r.text,mood:r.mood,strength:r.strength,gesture:r.gesture,
        ...(extra?.face?{face:extra.face}:{}),...(extra?.motion?{motion:extra.motion}:{}),...(speaking()&&r.text?{voiced:true}:{})});
    const mySeq=frontSeq;
    end=Date.now()+hold;
    setAction(r);
    if(log)add(r.text);
    if(speaking()&&r.text){
      ++speechToken;
      if(extra?.id)voiceLine(r.text,extra.id);
      else void voice.speak(r.text).finally(()=>{if(frontSeq===mySeq)emitSaid(false,to)});
    }
    // A celebration starts on the good news. A silent invitation alone is
    // not an achievement; contact gets its own smaller, palm-centred burst.
    if(r.gesture==='touch'||(r.mood==='happy'&&r.strength>=.8&&(log||r.gesture==='give'))){
      setBurst({at:performance.now(),contact:r.gesture==='touch'});
    }
  }
  function touch(c:Contact){
    const invited=action().gesture==='highfive';
    const r=react(c,invited);
    const {session}=props;
    // One at a time in touch order, exactly as the front model records them.
    if(tab()==='life'&&session&&!(invited&&c.part==='hand'))touches=touches.then(()=>sendTouch(session,touchRecord(c))).catch(()=>{});
    if(invited&&c.part==='hand'&&voice.phase()==='playing')voice.cancel();
    else if(voice.phase()!=='idle'||pending){
      setFocus({x:c.direction*.3,y:c.part==='hand'?.7:-.4,until:performance.now()+850});
      return;
    }
    if(c.part==='head')setFocus({x:0,y:c.direction*.5,until:performance.now()+800});
    perform(r,r.gesture==='highfive'?6600:1950);
  }
  function offer(gift:Room['gift']){
    commit({gift,scene:'home'});open('');
    if(gift!=='none'&&voice.phase()==='idle')perform({text:'ありがとう！',mood:'happy',gesture:'give',strength:.8});
  }
  /** Opens the room, or comes back to it: she walks up to the visitor first. */
  function welcome(text:string){
    setWelcomeUntil(performance.now()+Math.max(5200,1700+text.length*150));
    perform({text,mood:'happy',gesture:'wave',strength:.68},Math.max(5200,1700+text.length*150));
  }
  function select(next:Tab,model?:Model3d){
    // 113 keeps a single renderer (including its camera and current speech) across both tabs.
    if(next==='life'&&using113()){setInRoom113(true);return}
    setInRoom113(false);
    if(next!=='life')setLastFace(next);
    if(next===tab())return;
    setTab(next);
    // The room's own settings have nothing to change on the front page.
    if(next==='front'&&panel()==='room')open('');
    if(next==='front3d'){visit3d(model??chosen());return}
    if(next==='front'||visited())return;
    setVisited(true);
    if(!pending&&!mic.enabled()&&voice.phase()==='idle')welcome(arrivalLine(new Date()));
  }
  async function shoot(){
    if(using113()){
      const frame=root.querySelector<HTMLIFrameElement>('[data-model="113"] iframe');
      const page=frame?.contentWindow as (Window & {captureRoom?:()=>Promise<Blob>})|null;
      if(!page?.captureRoom)throw new Error('準備中です。');
      return page.captureRoom();
    }
    if(tab()!=='life'){select('life');await new Promise(done=>setTimeout(done,1500))}
    return capture();
  }
  function shared(kind:string){
    setViewing(!!kind);
    if(kind&&!pending&&voice.phase()==='idle')perform({text:sharingLine(kind),mood:'happy',gesture:'nod',strength:.55},3400);
  }
  function use(item:Item){
    if(item==='frame'){open('album');return}
    if(item==='plant'){open('room');return}
    activity(item==='shelf'?'read':item==='sofa'?'rest':'write');
  }
  function point(x:number,y:number){
    const b=root.getBoundingClientRect();
    setFocus({x:bound((x-b.left)/b.width*2-1,-1,1),y:bound((y-b.top)/b.height*2-1,-1,1),until:performance.now()+2300});
    if(!pending&&voice.phase()==='idle')perform({...neutral,gesture:'point',strength:.6},2200);
  }
  /** The act of one sentence, at the moment its voice starts. */
  function actSentence(s:string,i:number,mood:Mood,given?:Gesture,voiced=true){
    const act=expressionFor(s,mood), gesture=i===0?(given??act.gesture??'nod'):(act.gesture??'nod');
    setListening(false);
    setAction({text:s,mood:act.mood,strength:act.strength,gesture});
    end=Math.max(end,Date.now()+bound(900+s.length*110,1600,6000));
    if(tab()!=='life')
      setSay({to:tab(),seq:++frontSeq,text:s,mood:act.mood,strength:act.strength,
        gesture,face:act.expression,motion:act.motion,voiced});
    if(i===0&&act.mood==='happy'&&act.strength>=.8){
      setBurst({at:performance.now(),contact:false});
    }
  }
  /** Re-anchors the caption until late-arriving voice ends without repeating the gesture. */
  function reviveCaption(s:string,mood:Mood){
    const act=expressionFor(s,mood);
    end=Math.max(end,Date.now()+bound(900+s.length*110,1600,6000));
    setAction(prev=>({...prev,text:s}));
    if(tab()!=='life')
      setSay({to:tab(),seq:++frontSeq,text:s,mood:act.mood,strength:act.strength,
        gesture:'none',face:act.expression,voiced:true,captionOnly:true});
  }
  function finishSpeech(reason:'done'|'failed'|'aborted', target:Tab, token:number){
    if(token!==speechToken)return;
    setListening(false);
    emitSaid(reason==='aborted',target);
  }
  /** She starts on the first sentence while the rest is still being written. */
  let early:{voice:NonNullable<ReturnType<typeof voice.speakAnswer>>;said:number}|undefined;
  function hearWriting(written:string,settled=false){
    const list=finishedSentences(written,spoken,settled);
    if(list.length<=(early?.said??0)||!speaking())return;
    if(!early){
      const mood=feelingMood(), to=tab(), token=++speechToken;
      const answer=voice.speakAnswer({
        onSentence:(i,s,voiced)=>{if(token===speechToken)actSentence(s,i,mood,undefined,voiced)},
        onLateVoice:(_i,s)=>{if(token===speechToken)reviveCaption(s,mood)},
        onMute:()=>{if(token===speechToken)emitSaid(false,to)},
        onEnd:reason=>finishSpeech(reason,to,token),
      });
      if(!answer)return;
      early={voice:answer,said:0};
    }
    early.voice.add(list.slice(early.said));early.said=list.length;
  }
  let settling:ReturnType<typeof setTimeout>|undefined;
  function hearProgress(written:string){
    clearTimeout(settling);hearWriting(written);
    settling=setTimeout(()=>hearWriting(written,true),350);
  }
  const feelingMood=():Mood=>{const now=feeling();return now&&now.mood!=='neutral'?now.mood:'neutral'};
  function answered(answer:Reply){
    clearTimeout(settling);
    const begun=early?.voice.active?early:undefined;early=undefined;
    if(begun){
      if(answer.activity)activity(answer.activity);
      const list=splitSentences(answer.text);
      quiet=false;add(answer.text);
      lastInteraction=Date.now();nextIdle=lastInteraction+IDLE_AFTER_MS;setEngaged(true);
      end=Math.max(end,Date.now()+1700);
      begun.voice.add(list.slice(begun.said));begun.voice.end();
      return;
    }
    if(answer.hints)lifeHints=answer.hints;
    if(answer.activity)activity(answer.activity);
    quiet=!answer.text;
    const hold=answer.gesture==='highfive'?7000:bound(1100+answer.text.length*85,1700,8500);
    const sentences=splitSentences(answer.text);
    const firstText=sentences[0]??answer.text;
    const firstAct=expressionFor(firstText,answer.mood);
    const firstReaction:Reaction={
      text:firstText,
      mood:firstAct.mood,
      gesture:answer.gesture??firstAct.gesture??'nod',
      strength:answer.gesture==='highfive'?1:firstAct.strength,
    };
    lastInteraction=Date.now();nextIdle=lastInteraction+IDLE_AFTER_MS;
    setEngaged(!!answer.text||firstReaction.gesture!=='none');
    add(answer.text);
    if(speaking()&&sentences.length>0){
      const to=tab(), token=++speechToken;
      void voice.speakSentences(sentences,{
        onSentence:(i,s,voiced)=>{if(token===speechToken)actSentence(s,i,answer.mood,answer.gesture,voiced)},
        onLateVoice:(_i,s)=>{if(token===speechToken)reviveCaption(s,answer.mood)},
        onMute:()=>{if(token===speechToken)emitSaid(false,to)},
        onEnd:reason=>finishSpeech(reason,to,token),
      });
      return;
    }
    setListening(false);
    if(tab()!=='life'&&(firstText||firstReaction.gesture==='pet'||firstReaction.gesture==='highfive'||firstReaction.gesture==='touch'))
      setSay({to:tab(),seq:++frontSeq,text:firstText,mood:firstReaction.mood,strength:firstReaction.strength,
        gesture:firstReaction.gesture,face:firstAct.expression,motion:firstAct.motion,voiced:false});
    end=Date.now()+hold;
    setAction({...firstReaction,text:answer.text});
    if(firstReaction.mood==='happy'&&firstReaction.strength>=.8){
      setBurst({at:performance.now(),contact:false});
    }
  }
  // Beside the chat: she waits while an answer is written, then acts it out.
  let waiting=false;
  let heard=untrack(()=>props.turn?.()?.reply?.id);
  createEffect(()=>props.turn?.(),next=>untrack(()=>{
    if(!next)return;
    if(next.busy!==waiting){
      waiting=next.busy;
      clearTimeout(settling);
      if(waiting){
        early=undefined;interrupt();tick();paused=true;setListening(true);
        if(next.resident)thinkAloud();
      }else{
        // The finished answer adds its last words within moments; without one she stops here.
        settling=setTimeout(()=>{early?.voice.end();early=undefined;setListening(false)},8000);
        if(!(speaking()&&next.resident&&!next.reply?.failed)){
          setListening(false);
        }
        if(paused){tick();paused=false}
      }
    }
    if(next.busy&&next.resident&&next.writing)hearProgress(next.writing);
    const saidReply=next.reply;
    if(!saidReply||saidReply.id===heard)return;
    heard=saidReply.id;
    if(!next.resident||saidReply.failed){early?.voice.end();early=undefined;setListening(false);return}
    const local=replyTo({text:saidReply.input,activity:life().activity,progress:life().progress,works:life().works,turn:turn++});
    answered(answerWith(saidReply.text,local,feeling()));
  }));
  // Another conversation: what she felt and was saying belongs to the last one.
  // Keep listening and early speech when a brand-new conversation receives its first session id.
  let prevSession=untrack(()=>props.session);
  createEffect(()=>props.session,nextSession=>untrack(()=>{
    const prev=prevSession;
    prevSession=nextSession;
    const currentTurn=props.turn?.();
    const sameNewConversation=!prev&&!!nextSession&&(currentTurn
      ? (waiting||currentTurn.busy||!!early)&&(!currentTurn.session||currentTurn.session===nextSession)
      : !!pending);
    if(sameNewConversation)return;
    mic.stop();
    interrupt();setFeeling(undefined);setLive(undefined);setLinked(false);
  }),{defer:true});
  /** A word from the stock fills the wait. The answer lets it finish. */
  function thinkAloud(){
    if(tab()==='life')return;
    const line=pickSceneLine('wait');
    if(line)perform({text:line.text,mood:'neutral',gesture:'nod',strength:.4},4500,false,true,line);
  }
  async function send(spoken?:string){
    const text=(spoken??draft()).trim();
    if(!text)return;
    interrupt();if(!spoken)setDraft('');setError('');add(text,true);
    const controller=pending=new AbortController();
    tick();paused=true;setListening(true);
    thinkAloud();
    try{
      const answer=await reply({text,activity:life().activity,progress:life().progress,works:life().works,turn:turn++},controller.signal);
      if(controller.signal.aborted)return;
      answered(answer);
    }catch{
      if(!controller.signal.aborted){interrupt();setError('返答を取得できませんでした。');setDraft(v=>v||text);setMessages(rows=>rows.at(-1)?.self?rows.slice(0,-1):rows)}
    }finally{if(pending===controller)pending=undefined}
  }

  onSettled(()=>{
    sync=connectRoom(props.owner,receive,setStatus);
    void hasModel3d().then(setModels3d);
    if(speaking())void voice.warm();
    const greet=pickSceneLine(greetingSceneFor(new Date()));
    if(greet)perform({text:greet.text,mood:'happy',gesture:'wave',strength:.68},3500,true,false,greet);
    if(props.session!=='offline'){
      void reloadLines();
      void markCompanionSeen(lineCharacter).catch(()=>{});
      void fetchCompanionMoment(lineCharacter).then(data=>{
        setMoment(data);
        if(data.away_seconds!==null&&data.away_seconds>=6*3600&&!pending&&voice.phase()==='idle'){
          const ret=pickSceneLine(returnSceneFor(data.away_seconds));
          if(ret)perform({text:ret.text,mood:'happy',gesture:'wave',strength:.7},4200,false,true,ret);
        }else{
          const topic=momentLine(data,lineMap()??null,lastSpokenText);
          if(topic&&!pending&&voice.phase()==='idle'){
            lastSpokenText=topic.text;
            markLineUsed(topic.id);
            perform({text:topic.text,mood:'happy',gesture:'nod',strength:.6},4200,false,true,topic);
          }
        }
      }).catch(()=>{});
    }
    const clock=setInterval(()=>{
      const now=Date.now();
      if(action().gesture==='highfive'&&voice.phase()==='playing')end=Math.max(end,now+2800);
      const writing=waiting||!!props.turn?.()?.composing;
      if(now>=end&&end&&voice.phase()==='idle'&&!pending&&!waiting){
        if(paused){tick();paused=false}
        setAction(neutral);setEngaged(false);end=0;
      }
      if(!quiet&&!writing&&!hidden()&&!document.hidden&&!panel()&&!draft()&&now>=nextIdle&&
        now-lastInteraction>=IDLE_AFTER_MS&&!mic.enabled()&&voice.phase()==='idle'&&!pending){
        if(tab()!=='life'){
          const idle=momentLine(moment(),lineMap()??null,lastSpokenText)
            ?? pickSceneLine('idle.general');
          if(idle){
            lastSpokenText=idle.text;
            markLineUsed(idle.id);
            perform({text:idle.text,gesture:'nod',mood:'neutral',strength:.4},4200,false,true,idle);
          }
        }else{
          perform({text:lifeLine(life().activity,doing(),idleIndex++),gesture:'nod',mood:'neutral',strength:.4},4200,false,true);
        }
        nextIdle=now+IDLE_EVERY_MS;
      }
      if(!quiet&&!writing&&!hidden()&&!document.hidden&&!panel()&&!draft()&&now>=nextInvite&&
        now-lastInteraction>45000&&!asleep()&&voice.phase()==='idle'&&!pending){
        // A single silent offer. Ignoring it produces neither a reminder nor a chat turn.
        perform({text:'',gesture:'highfive',mood:'happy',strength:.55},6000);
        nextInvite=now+900000;
      }
    },250);
    const timer=setInterval(tick,4000);
    function key(e:KeyboardEvent){
      if(e.key!=='Escape'||e.defaultPrevented||e.isComposing||document.querySelector('dialog[open]'))return;
      if(mic.enabled())mic.stop();
      else if(hidden())reveal();
      else if(voice.phase()!=='idle'||pending||listening()||early||action().text)interrupt();
      else if(!document.fullscreenElement)open('');
    }
    function visibility(){
      if(document.hidden||root.closest('[hidden],[inert]')){
        mic.stop();interrupt();tick();
        hiddenAt||=Date.now();
        if(media()==='share')open('');
      }else if(hiddenAt){
        const away=Date.now()-hiddenAt;hiddenAt=0;
        // Back after a real absence, not after a glance at another window.
        if(away>=20*60000&&tab()==='life'){tick();welcome(arrivalLine(new Date(),true))}
      }
    }
    // The narrow chat layout can hide the entire room using only CSS.
    const size=typeof ResizeObserver==='undefined'?undefined:new ResizeObserver(entries=>{
      if(entries.some(({contentRect})=>!contentRect.width||!contentRect.height))mic.stop();
    });
    size?.observe(root);
    const observer=new MutationObserver(visibility);
    for(let el=root.parentElement;el;el=el.parentElement){
      observer.observe(el,{attributes:true,attributeFilter:['inert','hidden']});
    }
    document.addEventListener('visibilitychange',visibility);
    window.addEventListener('keydown',key);
    return ()=>{
      size?.disconnect();observer.disconnect();
      clearInterval(clock);clearInterval(timer);
      window.removeEventListener('keydown',key);document.removeEventListener('visibilitychange',visibility);
    };
  });
  onCleanup(()=>{pending?.abort();clearTimeout(settling);voice.dispose();sync?.close()});
  function zoom(d:number){setView(v=>({...v,zoom:bound(v.zoom+d,.82,2.2)}))}
  function changeView(zoom:number,offset:number,standing=false){setView(v=>({...v,zoom,offset,rise:0,standing,editing:false}))}
  function move(k:Item,p:{x:number;z:number}){
    setView(v=>({...v,selected:k}));commit({decor:{...room().decor,[k]:p}});
  }
  function hide(){mic.stop();open('');setHidden(true);refocus('[data-reveal]')}
  function reveal(){setHidden(false);refocus('header [data-hide]')}
  function pop(){
    const url=new URL(location.href);url.hash='/chat//companion-window';
    window.open(url.href,'_blank','popup,noopener,noreferrer,width=840,height=740');
  }
  // 部屋 comes last: it is not on the front page, and nothing else moves when it comes and goes.
  const tools=[['talk','talk','会話'],['touch','hand','ふれあい'],['lines','spark','セリフ'],['share','screen','共有'],['works','palette','作品'],['album','camera','アルバム'],['view','eye','表示'],['room','home','部屋']] as const;
  const doingNow=()=>tab()==='life'?room().scene==='home'&&doing()||activities[life().activity]:tab()==='front3d'?life3d().doing:'';
  function openMind(){mic.stop();open('');setMind(true)}
  const title=()=>tools.find(([key])=>key===panel())?.[2];
  function make(kind:'music'|'draw'){
    activity(kind);commit({life:finishWork(current.life,kind,Date.now())});open('works');
  }
  return <section ref={root} class={css.room} aria-label="キャラクターモード" data-window={props.standalone||undefined}
    data-hidden={hidden()||undefined} data-plain={using113()&&!living()||undefined} data-tab={tab()} data-model3d={chosen()} data-side={!!panel()||undefined} data-mind={mind()||undefined}>
    <Show when={!using113()}><Scenery room={room()}/></Show>
    <div class={css.stage} data-standing={view().standing||undefined}>
      <Show when={visited()}><div class={css.life}>
        <Stage owner={props.owner} room={room()} view={view()} action={action()}
          attending={engaged()||listening()||voice.phase()!=='idle'} watching={media()==='share'&&viewing()} welcomeUntil={welcomeUntil()}
          feeling={feeling()} energy={feeling()?.energy} doing={setDoing}
          failed={()=>{select('front');setVisited(false);setError('この環境では生活の部屋を表示できません。WebGL 2 の対応を確認してください。')}}
          focus={focus()} burst={burst()} sample={voice.sample} touch={touch} zoom={zoom} pan={to=>setView(v=>({...v,...to}))} move={move} use={use} ready={fn=>{capture=fn}}/>
      </div></Show>
      <div class={css.frontWrap}>
        <Show keyed when={props.session || 'offline'}>{session => <Front session={session} say={sayOn('front')} said={saidOn('front')} bars={!hidden()} muted={muted()||mic.enabled()}
          lines={lineMap()} onLineUsed={lineSaid}
          mouth={voice.sample} speaking={voice.phase()==='playing'} thinking={listening()} typing={!!draft().trim()}
          talkingZoom={talkZoom()&&voice.phase()==='playing'}
          control={move=>{models.front.move=move}} viewed={models.front.setView} state={value=>{setLinked(!!value);setLive(value);setFeeling(feelingOf(value))}}/>}</Show>
      </div>
      <For each={visited3d()}>{model=><div class={css.model3d} data-model={model}>
        <Show keyed when={props.session || 'offline'}>{session => <Front page={model3dPages[model]} session={session}
          say={chosen()===model&&model!=='aoi'?sayOn('front3d'):undefined}
          said={chosen()===model&&model!=='aoi'?saidOn('front3d'):undefined}
          bars={!hidden()} muted={muted()||(model!=='113'&&mic.enabled())}
          lines={lineMap()} onLineUsed={lineSaid}
          mouth={chosen()===model&&model!=='aoi'?voice.sample:undefined}
          speaking={chosen()===model&&model!=='aoi'&&voice.phase()==='playing'}
          thinking={chosen()===model&&model!=='aoi'&&listening()}
          typing={chosen()===model&&model!=='aoi'&&!!draft().trim()}
          talkingZoom={chosen()===model&&model!=='aoi'&&talkZoom()&&voice.phase()==='playing'}
          control={move=>{models[model3dPages[model]].move=move}} viewed={models[model3dPages[model]].setView}
          room={model==='113'?{scene:inRoom113()?'home':'plain',light:room().light,weather:room().weather}:undefined} r18={model==='113'?r18():undefined} lived={model==='113'?setLife113:model==='112'?setLife112:setLife108}/>}</Show>
      </div>}</For>
      <RefreshOnReturn run={() => sync?.reload()} />
      <Show when={(!panel()||panel()!=='talk')&&action().text}>
        <div class={css.caption} role="status">{action().text}</div>
      </Show>
    </div>
    <Show when={!hidden()&&r18().enabled&&tab()==='front3d'&&chosen()==='113'}>
      <R18Storage state={r18()} change={setR18}/>
    </Show>
    <Show when={!hidden()} fallback={<button class={css.reveal} data-reveal onClick={reveal} aria-label="操作を表示"><Icon name="menu"/>操作を表示</button>}>
      <HeartPlate modelLabel={using113()?'character-01':undefined} page={props.page} session={props.session} live={live()} doing={doingNow()} refresh={looked()} open={openMind}/>
      <header class={css.bar}>
        <button onClick={()=>props.back()} aria-label="チャットに戻る" title="チャットに戻る"><Icon name="back"/></button>
        <div class={css.tabs} role="tablist" aria-label="表示切替">
          <button role="tab" aria-selected={!living()?'true':'false'} aria-pressed={!living()?'true':'false'} onClick={()=>select(lastFace())}>対面</button>
          <button role="tab" aria-selected={living()?'true':'false'} aria-pressed={living()?'true':'false'} onClick={()=>select('life')}>生活</button>
        </div>
        <Show when={models3d().includes('aoi')} fallback={<strong>{using113()?'character-01':'鳴花ヒメ'}</strong>}>
          <select class={css.characterSelect} aria-label="キャラクター" title="キャラクター" value={shownCharacter()}
            onChange={e=>chooseCharacter(e.currentTarget.value as Character3d)}>
            <For each={Object.keys(characterLabels) as Character3d[]}>{key=><option value={key}>{using113()&&key==='hime'?'character-01':characterLabels[key]}</option>}</For>
          </select>
        </Show>
        <Show when={tab()!=='life'&&model3d()}>
          <select class={css.modelSelect} aria-label="モデル" value={faceModel()}
            onChange={e=>chooseFaceModel(e.currentTarget.value as FaceModel)}>
            <For each={faceModels()}>{model=><option value={model}>{faceModelLabels[model]}</option>}</For>
          </select>
        </Show>

        <Show when={props.turn?.()?.resident===false&&props.turn?.()?.name}>{name=><span>{name()}（会話欄のみ）</span>}</Show>
        <button aria-label="音声入力" disabled={!mic.enabled()&&props.page?.capabilities?.features.voice_input===false}
          title={mic.enabled()?'マイクをオフにする':'連続音声入力を開始'}
          aria-pressed={mic.enabled()?'true':'false'} data-recording={mic.phase()==='recording'||undefined}
          onClick={mic.toggle}><Icon name="mic"/></button>
        <button aria-label="読み上げ" title={speaking()?'読み上げを停止':'読み上げを再開'} aria-pressed={speaking()?'true':'false'} onClick={()=>{
          const next=!speaking();
          setVoiceEnabled(next);
          if(next&&action().text)void voice.speak(action().text);
        }}><Icon name={speaking()?'headset':'headsetOff'}/></button>
        <R18Menu state={r18()} change={setR18}/>
        <button data-hide title="操作を隠す" aria-label="操作を隠す" onClick={hide}><Icon name="panel"/></button>
      </header>
      <nav class={css.tools} aria-label="部屋の操作">
        <For each={tools.filter(([key])=>(key!=='room'||tab()!=='front')&&(key!=='talk'||!props.turn))}>{([key,icon,label])=>
          <><button data-panel={key} aria-pressed={panel()===key?'true':'false'} onClick={()=>open(panel()===key?'':key)}>
            <Glyph name={icon}/><span>{label}</span>
          </button>
          <Show when={key==='touch'&&props.page}>
            <button data-panel="mind" aria-haspopup="dialog" onClick={openMind}><Glyph name="heart"/><span>記憶と状態</span></button>
          </Show></>}</For>
      </nav>
      <Show when={mind()&&props.page}>{page=>
        <Mind page={page()} session={props.session} close={()=>{setMind(false);setLooked(n=>n+1);refocus('[data-panel=mind]',true)}}/>}
      </Show>
      <Show keyed when={media()}>{mode=><Media owner={props.owner} works={life().works} mode={mode}
        point={point} close={()=>open('')} capture={shoot} viewing={shared} removeWork={id=>commit({life:removeWork(life(),id)})}/>}</Show>
      <Show when={panel()&&!media()}>
        <aside class={css.side} aria-label={title()}>
          <header><Glyph name={tools.find(([key])=>key===panel())?.[1]??'spark'}/><strong>{title()}</strong>
            <button aria-label="パネルを閉じる" onClick={()=>open('')}><Icon name="close"/></button></header>
          <Show when={panel()==='talk'}>
            <div ref={el=>{transcript=el}} class={css.log} role="log">
              <For each={messages()}>{line=><p data-self={line.self||undefined}>
                <small>{line.self?'あなた':using113()?'character-01':'ヒメ'}</small>{line.text}
              </p>}</For>
              <Show when={listening()}><span class={css.dots} role="status" aria-label="考え中"><i/><i/><i/></span></Show>
            </div>
            <form class={css.compose} onSubmit={e=>{e.preventDefault();void send()}}>
              <textarea aria-label={using113()?'character-01 に話しかける':'ヒメに話しかける'} rows={2} maxlength={4000} value={draft()} placeholder={using113()?'character-01 に話しかける…':'ヒメに話しかける…'}
                onInput={e=>setDraft(e.currentTarget.value)} onKeyDown={e=>{
                  if(e.key==='Enter'&&!e.isComposing&&e.keyCode!==229&&!e.shiftKey){e.preventDefault();void send()}
                }}/>
              <div>
                <Show when={voice.phase()!=='idle'||listening()||action().text}>
                  <button type="button" onClick={()=>{mic.stop();interrupt()}}>中断</button>
                </Show>
                <button type="submit" disabled={!draft().trim()} aria-label="送信"><Icon name="arrow"/></button>
              </div>
            </form>
          </Show>
          <div class={css.body} data-hidden={panel()==='talk'||undefined}>
          <Show when={panel()==='lines'}>
            <LinesPanel character={lineCharacter} data={linesData()} reload={reloadLines}
              preview={item=>perform({text:item.text,mood:'neutral',gesture:'nod',strength:.5},3200,false,false,item)}/>
          </Show>
          <Show when={panel()==='room'&&tab()==='front3d'}>
            <section class={css.group}><h3>過ごし方</h3>
            <div class={css.choice} data-count="2" role="group" aria-label="過ごし方">
              <For each={life3d().choices}>{({id,label})=>
                <button aria-pressed={life3d().now===id?'true':'false'} onClick={()=>model3dPage().move({life:id})}><span>{label}</span></button>}</For>
            </div></section>
          </Show>
          <Show when={panel()==='room'&&tab()==='life'}>
            <Choice label="場所" labels={scenes} value={room().scene} art={scene=><SceneThumb scene={scene} room={room()}/>}
              change={scene=>{commit({scene});changeView(1,0)}}/>
            <Choice label="光" labels={lights} glyphs={lightGlyphs} value={room().light} change={light=>commit({light})}/>
            <Choice label="天気" labels={skies} glyphs={skyGlyphs} value={room().weather} change={weather=>commit({weather})}/>
            <Show when={room().scene==='home'}>
              <section class={css.group} data-card>
                <button class={css.wide} aria-pressed={view().editing?'true':'false'} onClick={()=>setView(v=>({...v,editing:!v.editing,offset:0,rise:0}))}>
                  <Glyph name="sofa"/>{view().editing?'配置を終える':'模様替え'}</button>
                <Choice label="家具" labels={furniture} disabled={!view().editing} value={view().editing?view().selected:undefined} change={selected=>setView(v=>({...v,selected}))}/>
                <button class={css.wide} disabled={!view().editing} onClick={()=>commit({decor:{}})}>標準の配置に戻す</button>
              </section>
            </Show>
          </Show>
          <Show when={panel()==='touch'}>
            <section class={css.group}><h3>手で応える</h3>
              <div class={css.deeds}>
                <button onClick={()=>touch({part:'head',duration:800,distance:88,direction:1,count:1})}><Glyph name="heart"/><span>頭を撫でる</span></button>
                <button onClick={()=>touch({part:'hand',duration:150,distance:0,direction:0,count:1})}><Glyph name="hand"/><span>{action().gesture==='highfive'?'手を合わせる':'ハイタッチ'}</span></button>
              </div>
            </section>
            <section class={css.group}><h3>一緒に過ごす</h3>
              <div class={css.deeds}>
                <button onClick={()=>make('draw')}><Glyph name="palette"/><span>一枚描いてもらう</span></button>
                <button onClick={()=>make('music')}><Glyph name="music"/><span>一曲作ってもらう</span></button>
              </div>
            </section>
            <Show when={tab()==='life'}>
              <Choice label="活動" labels={activities} glyphs={activityGlyphs} value={life().activity} change={activity}/>
              <Choice label="机に置く" labels={gifts} value={room().gift} change={offer} art={gift=>
                <span class={css.gift}><Show when={gift!=='none'} fallback={<Glyph name="close"/>}><img alt="" src={scenery('gift-'+gift)}/></Show></span>}/>
            </Show>
          </Show>
          <Show when={panel()==='view'}>
            <Show when={tab()==='life'} fallback={<>
              <Show when={tab()!=='front3d'||chosen()==='108'||using113()}>
              <section class={css.group}><h3>見る範囲</h3>
              <div class={css.choice} data-count={tab()==='front3d'&&(!using113()||living())?5:4} role="group" aria-label="表示範囲">
                <For each={(Object.keys(ranges) as FrontRange[]).filter(key=>key!=='room'||(tab()==='front3d'&&(!using113()||living())))}>{key=>
                  <button aria-pressed={model().view().view===key?'true':'false'} onClick={()=>model().move({view:key})}><span>{ranges[key]}</span></button>}</For>
              </div>
              <label>拡大<input type="range" min={tab()==='front3d'?'-.7':'0'} max="1.78" step=".01" value={Math.log(model().view().zoom)}
                onInput={e=>model().move({zoom:Math.exp(e.currentTarget.valueAsNumber)})}/></label>
              <label class={css.check}><input type="checkbox" checked={talkZoom()} onChange={e=>setTalkZoom(e.currentTarget.checked)}/>発話ズーム</label>
              </section>
              <section class={css.group}><h3>声</h3>
              <label>音量<input type="range" min="0" max="1" step=".05" value={voiceVolume()}
                onInput={e=>setVoiceVolume(e.currentTarget.valueAsNumber)}/></label>
              </section>
              </Show>
            </>}>
              <section class={css.group}><h3>見る距離</h3>
              <div class={css.choice} data-count="2" role="group" aria-label="表示範囲">
                <For each={distances}>{([label,distance,offset,standing])=>
                  <button aria-pressed={view().zoom===distance&&view().offset===offset&&!view().rise&&!!view().standing===standing?'true':'false'}
                    onClick={()=>changeView(distance,offset,standing)}><span>{label}</span></button>}</For>
              </div>
              <label>拡大<input type="range" min=".82" max="2.2" step=".02" value={view().zoom} onInput={e=>zoom(e.currentTarget.valueAsNumber-view().zoom)}/></label>
              <label>左右<input type="range" min="-450" max="450" value={view().offset} onInput={e=>setView(v=>({...v,offset:e.currentTarget.valueAsNumber}))}/></label>
              <label>上下<input type="range" min="-300" max="300" value={-(view().rise??0)} onInput={e=>setView(v=>({...v,rise:-e.currentTarget.valueAsNumber}))}/></label>
              </section>
            </Show>
            <section class={css.group}><h3>画面</h3>
              <Show when={!props.standalone}><button class={css.wide} onClick={pop}><Icon name="external"/>別窓に開く</button></Show>
              <button class={css.wide} onClick={()=>void (document.fullscreenElement?document.exitFullscreen():root.requestFullscreen()).catch(()=>setError('全画面に切り替えられません。'))}><Glyph name="screen"/>全画面切替</button>
              <p class={css.wide} role="status">{status() || '自動で保存されます'}</p>
            </section>
          </Show>
          </div>
        </aside>
      </Show>
      <Show when={mic.error()||voice.error()||error()}><button class={css.problem} onClick={()=>{mic.clearError();voice.cancel();setError('')}}>{mic.error()||voice.error()||error()}　×</button></Show>
    </Show>
  </section>;
}
