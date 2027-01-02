import type { Mood } from './dialogue';

/** CompanionReaction v1 as the character engine returns it. */
export interface CompanionReaction {
  version:number; session_id:string; character_id:string;
  emotion?:string|null; strength?:number|null; mood?:number|null; values?:Record<string,number>|null;
  generation?:number; relationship?:{effective:Record<string,number>}|null;
}
export interface Feeling { mood:Mood; strength:number; tone:number; energy:number }

const moods:Record<string,Mood> = {
  happiness:'happy', excitement:'happy', embarrassment:'shy', affection:'shy',
  anger:'annoyed', jealousy:'annoyed', frustration:'annoyed',
  sadness:'sad', loneliness:'sad', anxiety:'sad', fear:'sad', stress:'sad',
};

/** Reads Vellium's state for the room. Nothing is accumulated or kept on this side. */
export function feelingOf(state:CompanionReaction|null|undefined):Feeling|undefined {
  if (!state || state.version!==1) return;
  const v = (name:string)=>Math.max(0,Math.min(1,state.values?.[name]??0));
  const strength = Math.max(0,Math.min(1,state.strength??0));
  const tone = Math.max(-1,Math.min(1,state.mood??0));
  // Weak feelings leave the calm face; the closed-eyed laugh is kept for her answers.
  const mood = strength>=.4?moods[state.emotion??'']??'neutral':'neutral';
  return {
    mood, strength:Math.min(.7,strength), tone,
    energy:Math.max(0,Math.min(1,.6+tone*.15+v('excitement')*.3+v('curiosity')*.15-v('sadness')*.25-v('stress')*.25-v('boredom')*.2)),
  };
}
