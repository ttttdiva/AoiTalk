import { createEffect, createSignal, For, Show } from 'solid-js';
import { api, type ScreenProps } from '../../platform';
import { findHime } from './Front';
import { Glyph } from './Glyph';
import { himeSlug } from './voice';
import type { CompanionReaction } from './feeling';
import css from './heart.module.css';

type Levels = Record<string,number>;
/** The parts of a conversation's character state that the plate shows. */
interface State {
  policy:{enabled:boolean; engine?:string};
  projection:null|{
    vellium?:{
      state:{emotions:{mood:number}; relationships:{target:string;effective:Levels}[]};
      salient:{key:string;value:number}[];
      data:{memories:{content:string;pinned:boolean}[]};
    };
    state?:{emotions:Levels; mood:number; relationships:Record<string,Levels>; memories:{text:string;archived:boolean}[]};
  };
}
export interface Heart {
  emotion:string; strength:number; mood:number;
  affection?:number|undefined; trust?:number|undefined;
  memory?:string|undefined; memories:number;
  /** The conversation it was read from, when that is not the open one. */
  from?:string|undefined;
}

const words:Record<string,string> = {
  happiness:'うれしい', joy:'うれしい', excitement:'わくわく', affection:'なごんでる', embarrassment:'照れてる', curiosity:'気になる',
  sadness:'かなしい', loneliness:'さみしい', anger:'むっとしてる', jealousy:'やきもち', frustration:'もやもや',
  anxiety:'そわそわ', fear:'こわい', stress:'おつかれ', boredom:'たいくつ',
};
export const wordOf = (emotion:string|null|undefined, strength:number)=>strength>=.2&&words[emotion??'']||'おだやか';
const moodWord = (mood:number)=>mood>.45?'とてもごきげん':mood>.12?'ごきげん':mood<-.45?'元気がない':mood<-.12?'すこし沈みぎみ':'いつもどおり';
const unit = (value:number)=>Math.max(0,Math.min(1,value));

/** Reads either engine's state. Undefined when this conversation keeps no record. */
export function heartOf(state:State, from?:string):Heart|undefined {
  const {vellium,state:classic} = state.projection??{};
  if (!state.policy.enabled) return;
  if (vellium) {
    const top = vellium.salient[0], bond = vellium.state.relationships.find(row=>row.target==='user')?.effective;
    const {memories} = vellium.data;
    return {emotion:top?.key??'',strength:unit(top?.value??0),mood:vellium.state.emotions.mood,
      affection:bond?.['affection'],trust:bond?.['trust'],memory:memories.at(-1)?.content,memories:memories.length,from};
  }
  if (!classic || state.policy.engine==='vellium') return;
  const [emotion,level] = Object.entries(classic.emotions).sort((a,b)=>b[1]-a[1])[0]??['',0];
  const bond = Object.values(classic.relationships)[0], memories = classic.memories.filter(row=>!row.archived);
  const share = (value:number|undefined)=>value===undefined?undefined:value/100;
  return {emotion,strength:unit(level/100),mood:classic.mood/100,affection:share(bond?.['affection']),trust:share(bond?.['trust']),
    memory:memories.at(-1)?.text,memories:memories.length,from};
}

/** The open conversation first; without a record there, her newest recorded one. */
export async function readHeart(session:string|undefined, signal:AbortSignal):Promise<Heart|undefined> {
  if (session) {
    const own = await findHime(session,signal).catch(()=>null);
    const found = own&&heartOf(await api<State>(own.path,{signal}));
    if (found) return found;
  }
  const {character_options} = await api<{character_options:{slug:string;name:string;character_type?:string}[]}>('/api/characters',{signal});
  const slug = himeSlug(character_options.filter(row=>row.character_type==='roleplay'));
  const {character,conversations} = await api<{character:{id:string}; conversations:{id:string;title:string;recording:boolean}[]}>(
    '/api/character-state-conversations?character='+encodeURIComponent(slug),{signal});
  const last = conversations.find(row=>row.recording&&row.id!==session);
  if (!last) return;
  return heartOf(await api<State>(`/api/conversations/${encodeURIComponent(last.id)}/character-engine/${encodeURIComponent(character.id)}`,{signal}),
    last.title||'無題の会話');
}

function Level(props:{label:string; value:number|undefined; kind:'heart'|'trust'}) {
  const value = ()=>unit(props.value??0);
  return <div class={css.level} data-kind={props.kind} data-empty={props.value===undefined||undefined}>
    <dt>{props.label}</dt>
    <dd><span class={css.pips} aria-hidden="true"><For each={[0,1,2,3,4]}>{at=>
      <i style={{'--fill':unit(value()*5-at)*100+'%'}}/>}</For></span>
      <b>{props.value===undefined?'—':Math.round(value()*100)}</b></dd>
  </div>;
}

/**
 * Her name, how she feels and what she remembers, always in sight.
 * Nothing is estimated here: every value is the character engine's own.
 */
export function HeartPlate(props:{
  modelLabel?:string|undefined;
  page?:ScreenProps|undefined; session?:string|undefined; live?:(CompanionReaction&{generation?:number})|null|undefined;
  doing:string; refresh:number; open:()=>void;
}) {
  const [heart,setHeart] = createSignal<Heart|undefined>();
  const [phase,setPhase] = createSignal<'loading'|'ready'|'none'|'error'>('loading');
  createEffect(()=>({session:props.session,generation:props.live?.generation,refresh:props.refresh,on:!!props.page}),({session,on})=>{
    if (!on) {setPhase('none');return}
    const controller = new AbortController();
    readHeart(session,controller.signal).then(value=>{
      if (controller.signal.aborted) return;
      setHeart(value);setPhase(value?'ready':'none');
    },()=>{if (!controller.signal.aborted) {setHeart(undefined);setPhase('error')}});
    return ()=>controller.abort();
  });
  // The polled reaction is newer than the last full read.
  const emotion = ()=>props.live?.emotion??heart()?.emotion;
  const strength = ()=>unit(props.live?.strength??heart()?.strength??0);
  const bond = ()=>props.live?.relationship?.effective;
  const known = ()=>phase()==='ready'||!!props.live;
  const memory = ()=>heart()?.memory??(phase()==='loading'?'思い出しています…'
    :phase()==='error'?'いまは読み込めませんでした。'
    :phase()==='none'?'記録なし':'まだ思い出はありません。');
  return <div class={css.plate} data-plate data-phase={phase()}>
    <div class={css.name}><strong>{props.modelLabel??'鳴花ヒメ'}</strong><span>{props.doing}</span></div>
    <button class={css.card} disabled={!props.page} aria-label={(props.modelLabel??'ヒメ')+'の気持ちと記憶'} aria-haspopup="dialog" onClick={()=>props.open()}>
      <span class={css.feeling} data-known={known()||undefined}>
        <Glyph name="heart"/>
        <span><b>{known()?wordOf(emotion(),strength()):'…'}</b>
          <small>{known()?moodWord(props.live?.mood??heart()?.mood??0):'気持ちの記録なし'}</small></span>
      </span>
      <dl>
        <Level label="好意" kind="heart" value={bond()?.['affection']??heart()?.affection}/>
        <Level label="信頼" kind="trust" value={bond()?.['trust']??heart()?.trust}/>
      </dl>
      <span class={css.memory}>
        <small>おぼえていること<Show when={heart()?.memories}>{count=><i>{count()}</i>}</Show></small>
        <q>{memory()}</q>
        <small class={css.from}>{phase()!=='ready'?'\u00a0':heart()?.from?`「${heart()!.from}」の会話から`:'いまの会話から'}</small>
      </span>
    </button>
  </div>;
}
