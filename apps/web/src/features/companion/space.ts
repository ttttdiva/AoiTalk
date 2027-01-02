import type { Room } from './sync';

export const layout = {
  desk:{x:0,z:290}, sofa:{x:-440,z:90}, shelf:{x:480,z:50},
  plant:{x:-745,z:130}, frame:{x:715,z:130},
};
export type Item = keyof typeof layout;
export const furniture:Record<Item,string> = {desk:'机',sofa:'ソファ',shelf:'本棚',plant:'観葉植物',frame:'写真立て'};
export const bound = (v:number,min:number,max:number)=>Math.min(max,Math.max(min,v));
/** How far from the middle furniture may stand. */
export const EDGE = 780;
type Point = {x:number;z:number};
/** `offset` and `rise` are how far the view was moved from her, to the right and down, in room units. */
export interface View { zoom:number; offset:number; rise?:number; editing:boolean; selected:Item; standing?:boolean }

// Perspective from a camera 320 units above the floor, looking along -z.
// Coordinates stay in the room when a viewport, camera or pose changes.
export function project(p:Point,offset=0) {
  const scale = 740/(1130-p.z);
  return {x:800+(p.x-offset)*scale,y:355+320*scale,scale};
}
export function unproject(x:number,y:number,offset=0):Point {
  const z = bound(1130-740/Math.max(.1,(y-355)/320),0,500);
  // Above or below the floor the nearest row counts, at its own scale.
  return {x:bound((x-800)*(1130-z)/740+offset,-EDGE,EDGE),z};
}
/** How much of the top of the stage a bar hides. A bar at the side, clear of the middle, hides nothing. */
export const covered = (bar:DOMRect,stage:DOMRect)=>{
  const middle = stage.left+stage.width/2;
  return bar.left<middle&&bar.right>middle?Math.max(0,bar.bottom-stage.top):0;
};
export const place = (room:Room,key:Item):Point=>room.decor[key]??layout[key];
