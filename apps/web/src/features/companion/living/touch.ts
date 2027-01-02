import type { Part } from '../pose';
import { HEAD, type PoseInfo } from './poses';

/** Which part a plate pixel belongs to. Transparent pixels are filtered by the caller. */
export function partAt(info:PoseInfo,x:number,y:number,palm:boolean):Part {
  const unit = HEAD/info.scale, c = Math.cos(info.tilt), s = Math.sin(info.tilt);
  const near = (p:readonly [number,number],r:number)=>Math.hypot(x-p[0],y-p[1])<r*unit;
  if (info.hands.some(p=>near(p,palm?1.15:.62))) return 'hand';
  const dx = (x-info.eye[0])/unit, dy = (y-info.eye[1])/unit;
  // Upright head space: the face may lie on a cushion.
  const qx = dx*c+dy*s, qy = dy*c-dx*s, side = Math.abs(qx);
  if (qy<-1.25 && side>.45 && side<2.2 && qy<-1.1-(side<.9?.35:0)) return 'horn';
  if (qy<1.45 && side<3) return qy>-.4 && side<1.25 && qy<1.15?'cheek':qy<.1||side<1.2?'head':'lock';
  if (side>1.5 && qy<2.4) return 'lock';
  if (side>1.35) return 'sleeve';
  return qy<3.9?'chest':qy<6.4?'hip':'leg';
}
