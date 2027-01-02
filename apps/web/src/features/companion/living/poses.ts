import data from './poses.json';
import type { Eye } from './expression';

/** One drawn pose. Positions are pixels of its plate; `scale` turns a pixel into room units. */
export interface PoseInfo {
  size:[number,number];
  /** The point that stands on the character's spot: soles, or the far edge of the desk top. */
  foot:[number,number];
  eye:[number,number];
  scale:number;
  tilt:number;
  /** How freely locks and sleeves swing. */
  sway:number;
  face?:[number,number,number,number];
  mouth?:[number,number];
  /** The two eyes from left to right, in heads of `unit` pixels around `eye`. */
  eyes?:{unit:number;tilt:number;of:[Eye,Eye]};
  hands:[number,number][];
}
export type PoseName = keyof typeof data;
export const poses = data as unknown as Record<PoseName,PoseInfo>;
/** Room units between the eyes. Every plate is scaled to the same head. */
export const HEAD = 27.8;

const files = import.meta.glob<string>('./assets/*.webp',{query:'?url',import:'default',eager:true});
const url = (name:string)=>files[`./assets/${name}.webp`];
export const plate = (name:PoseName)=>url(name)!;
export const faces = (name:PoseName)=>poses[name].face?url(name+'-face'):undefined;
/** The white, the iris, its shape and the opening of the eyes on the plate itself. */
export const eyes = (name:PoseName)=>poses[name].eyes?url(name+'-eyes'):undefined;
export const scenery = (name:string)=>url(name);
