import type { Contact } from '../pose';
import type { Item } from '../space';
import type { Living, Hit } from './stage';

interface Room {
  living:Living;
  /** The furniture being arranged, or nothing while living normally. */
  editing:()=>Item|undefined;
  reduced:()=>boolean;
  touch:(contact:Contact)=>void;
  zoom:(amount:number)=>void;
  /** Moves the view with a drag, in CSS pixels. */
  pan:(dx:number,dy:number)=>void;
  /** Brings the view back to her. */
  home:()=>void;
  move:(item:Item,p:{x:number;z:number})=>void;
  use:(item:Item)=>void;
}

/**
 * Turns pointers on the canvas into touches, furniture and the view. The Web and the mobile page share it.
 * A drag beside her moves the view; with the middle or right button, or two fingers, it does so anywhere.
 */
export function bindPointers(canvas:HTMLCanvasElement,room:Room):()=>void {
  const {living} = room;
  const pointers = new Map<number,{x:number;y:number}>();
  let pinch = 0, middle = {x:0,y:0};
  let pan:{id:number;x:number;y:number;from:{x:number;y:number};moved:boolean}|undefined, pressed = {at:-1e6,x:0,y:0};
  let drag:{start:number;id:number;x:number;y:number;left:number;from:number;travel:number;hit:Hit;asleep:boolean}|undefined;
  let recent:number[] = [];
  const distance = ()=>{
    const [a,b] = [...pointers.values()];
    return a&&b?Math.hypot(a.x-b.x,a.y-b.y):0;
  };
  const between = ()=>{
    const [a,b] = [...pointers.values()];
    return a&&b?{x:(a.x+b.x)/2,y:(a.y+b.y)/2}:middle;
  };
  function down(e:PointerEvent) {
    if (e.button>2||pan&&e.pointerType==='mouse') return;
    if (e.button===1) e.preventDefault();
    canvas.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
    if (pointers.size>1) {drag=pan=undefined;living.carry();pinch=distance();middle=between();return}
    drag = {start:e.timeStamp,id:e.pointerId,x:e.clientX,y:e.clientY,left:e.clientX,from:e.clientY,travel:0,
      hit:living.hit(e.clientX,e.clientY),asleep:living.asleep};
    // Her body answers to touches and furniture being arranged is carried. Everything else is a handle of the view.
    if (e.button!==0||!drag.hit.part&&!(room.editing()&&drag.hit.item)) pan = {id:e.pointerId,x:e.clientX,y:e.clientY,from:{x:e.clientX,y:e.clientY},moved:e.button!==0};
    if (e.button!==0) drag = undefined;
  }
  function move(e:PointerEvent) {
    if (pointers.has(e.pointerId)) pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
    if (pointers.size>1) {
      const d = distance(), at = between();
      room.zoom((d-pinch)/270);room.pan(at.x-middle.x,at.y-middle.y);
      pinch = d;middle = at;return;
    }
    if (pan?.id===e.pointerId) {
      // A press is not a drag yet: a small slip still chooses the furniture under it.
      if (!pan.moved&&Math.hypot(e.clientX-pan.from.x,e.clientY-pan.from.y)<6) return;
      pan.moved = true;drag = undefined;
      room.pan(e.clientX-pan.x,e.clientY-pan.y);
      pan.x = e.clientX;pan.y = e.clientY;
      canvas.style.cursor = 'grabbing';
      return;
    }
    const hit = living.hit(e.clientX,e.clientY);
    if (drag&&drag.id===e.pointerId) {
      drag.travel += Math.hypot(e.clientX-drag.x,e.clientY-drag.y);
      drag.x = e.clientX;drag.y = e.clientY;
      const held = drag.hit.item;
      if (room.editing()&&held&&drag.travel>=6) living.carry(held,living.under(e.clientX,e.clientY,drag.hit.grip));
    }
    if (!room.reduced()) living.watch(e.clientX,e.clientY);
    canvas.style.cursor = hit.part||hit.item?'pointer':'grab';
  }
  function up(e:PointerEvent) {
    pointers.delete(e.pointerId);
    if (pan?.id===e.pointerId) {
      const {moved,from} = pan;
      pan = undefined;
      if (moved) {canvas.style.cursor='grab';return}
      if (e.type==='pointerup'&&drag&&!drag.hit.item&&!room.editing()) {
        if (e.timeStamp-pressed.at<350&&Math.hypot(from.x-pressed.x,from.y-pressed.y)<24) room.home();
        pressed = {at:e.timeStamp,...from};
      }
    }
    const d = drag;
    if (!d||d.id!==e.pointerId) return;
    drag = undefined;
    living.carry();
    if (e.type!=='pointerup') return;
    const selected = room.editing();
    if (selected) {
      // A press alone only picks the furniture. On the floor it says where the chosen piece goes.
      const held = d.hit.item, still = held&&d.travel<6;
      if (held||d.hit.onFloor) room.move(held??selected,living.under(still?d.left:e.clientX,still?d.from:e.clientY,d.hit.grip));
    }
    else if (d.hit.part) {
      recent = [...recent.filter(at=>e.timeStamp-at<7000),e.timeStamp].slice(-16);
      room.touch({part:d.hit.part,duration:e.timeStamp-d.start,distance:d.travel,direction:Math.sign(e.clientY-d.from),
        count:recent.length,asleep:d.asleep});
    } else if (d.hit.item&&d.travel<10) room.use(d.hit.item);
  }
  function wheel(e:WheelEvent) {e.preventDefault();room.zoom(-Math.sign(e.deltaY)*.07)}
  function reset() {living.carry();drag=pan=undefined;pointers.clear()}
  canvas.addEventListener('pointerdown',down);canvas.addEventListener('pointermove',move);
  canvas.addEventListener('pointerup',up);canvas.addEventListener('pointercancel',up);
  canvas.addEventListener('lostpointercapture',up);canvas.addEventListener('contextmenu',event=>event.preventDefault());
  canvas.addEventListener('wheel',wheel,{passive:false});
  const resize = new ResizeObserver(reset);
  resize.observe(canvas);
  window.addEventListener('blur',reset);
  return ()=>{resize.disconnect();window.removeEventListener('blur',reset)};
}
