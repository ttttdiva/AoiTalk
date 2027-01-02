import type { Item } from '../space';
import type { Room } from '../sync';
import { scenery } from './poses';
import data from './scenery.json';

export type Light = 'day'|'evening'|'night';
/** The painted room in stage units. `floor` is where the wall meets the boards. */
export const wall = data.wall;
/** Furniture in room units, standing on its own spot. */
export const fixtures = data.fixtures as unknown as Record<Item,{width:number;height:number}> & {
  desk:{width:number;height:number;/** Height of the far edge of the top. */top:number;/** How deep the top is drawn. */depth:number};
  frame:{width:number;height:number;canvas:[number,number,number,number]};
};
export const giftArt = data.gifts as Record<Exclude<Room['gift'],'none'>,{width:number;height:number;x:number}>;

const shades:Record<Light,string> = {day:'',evening:'#ffe0c0',night:'#b7a6d3'};

/** Loaded once, then shaded for the time of day. */
export class Pictures {
  private readonly images = new Map<string,HTMLImageElement|null>();
  private readonly shaded = new Map<string,HTMLCanvasElement>();
  get(name:string,light:Light = 'day'):HTMLImageElement|HTMLCanvasElement|undefined {
    if (!this.images.has(name)) {
      const url = scenery(name);
      this.images.set(name,null);
      if (url) {
        const image = new Image();
        image.src = url;
        void image.decode().then(()=>{this.images.set(name,image)},()=>{});
      }
    }
    const image = this.images.get(name);
    if (!image) return;
    if (light==='day') return image;
    const key = name+'/'+light;
    let canvas = this.shaded.get(key);
    if (!canvas) {
      canvas = document.createElement('canvas');canvas.width=image.width;canvas.height=image.height;
      const c = canvas.getContext('2d')!;
      c.drawImage(image,0,0);
      c.globalCompositeOperation='multiply';c.fillStyle=shades[light];c.fillRect(0,0,canvas.width,canvas.height);
      c.globalCompositeOperation='destination-in';c.drawImage(image,0,0);
      this.shaded.set(key,canvas);
    }
    return canvas;
  }
}
