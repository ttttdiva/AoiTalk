// The shipped front page script, run against a stubbed model: what one touch or one line does.
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { expect, test, vi } from 'vitest';

const root = resolve(__dirname,'../../../../..');
const source = (path:string) => readFileSync(resolve(root,path),'utf8').replace(/\r/g,'');
const script = source('resources/companion-front/home.js');
const catalogue = JSON.parse(source('resources/companion-front/lines.json')) as {
  scenes: { key:string; face:string; motion:string; seeds:(string|{text:string;face?:string;motion?:string})[] }[];
};
const companionSeeds = Object.fromEntries(
  catalogue.scenes.filter(s=>s.key.startsWith('touch.')).map(s=>[
    s.key,
    s.seeds.map(item=>typeof item==='string'
      ? {text:item, face:s.face, motion:s.motion}
      : {text:item.text, face:item.face??s.face, motion:item.motion??s.motion}),
  ]),
);
interface Spot { zone:string; kind:string; side:number }

async function run(spot:Spot|null, parented=true, emotion={feeling:0,strength:0}, more:object={}) {
  const canvas = {setPointerCapture:()=>{}, addEventListener:()=>{}, style:{cursor:''}} as
    Record<string,unknown> & {onwheel?:(e:unknown)=>void; onpointerdown?:(e:unknown)=>void; onpointermove?:(e:unknown)=>void; onpointerup?:(e:unknown)=>void};
  const line = {textContent:'', innerHTML:'', dataset:{} as Record<string,string>};
  const mute = {setAttribute:()=>{}, textContent:'', onclick:undefined as ((e:unknown)=>void)|undefined};
  const nodes:Record<string,unknown> = {canvas, output:line, '#mute':mute};
  const posted = vi.fn(), recorded = vi.fn();
  const window:Record<string,unknown> & {receiveSay?:(v:object)=>void; receiveLines?:(v:object)=>void} = {innerHeight:100, frontVoice:{}, companionSeeds,
    AoiTouch:{record:recorded}};
  const parent = parented ? {postMessage:posted} : window;
  let level = 1;
  const dir = {expression:'normal', busy:false, pointer:{inside:false}, setPointer:()=>{}, touch:vi.fn(), stroke:vi.fn(),
    setExpression:vi.fn((name:string)=>{dir.expression=name})};
  const hime = {dir, point:(x:number,y:number)=>[x,y], pick:()=>spot, refuse:vi.fn(), play:vi.fn(), view:vi.fn(()=>{level=1}), frame:vi.fn(),
    pan:vi.fn(), level:()=>level, zoom:vi.fn((factor:number)=>{level=Math.max(1,level*factor)}), ...more};
  let now = 1000, frame:((now:number)=>void)|undefined;
  new Function('window','parent','document','addEventListener','removeEventListener','matchMedia',
    'requestAnimationFrame','performance','AoiHime','projectReaction',script)(
    window, parent, {querySelector:(key:string)=>nodes[key], querySelectorAll:()=>[], body:{style:{}}}, ()=>{}, ()=>{},
    ()=>({matches:false}), (f:(now:number)=>void)=>{frame=f;return 0}, {now:()=>now}, {load:async()=>hime},
    ()=>({...emotion,pause:0}));
  await vi.waitFor(()=>expect(canvas.onpointerup).toBeTypeOf('function'));
  const at = (x:number,y=0) => ({isPrimary:true,button:0,pointerId:7,offsetX:x,offsetY:y});
  function touch(path=[0]) {
    canvas.onpointerdown!(at(path[0]!));
    for (const x of path.slice(1)) { now += 300; canvas.onpointermove!(at(x)); }
    now += 200;
    canvas.onpointerup!(at(path.at(-1)!));
  }
  return {posted, recorded, line, mute, hime, window, touch, canvas, tick:(ms=16)=>{now+=ms;frame!(now)}};
}
const spot = (kind:string, side='') => ({zone:kind+side,kind,side:side==='L'?-1:1});

test.each([
  ['head',[0],'head','accept'],
  ['cheek',[0],'cheek','rough'],
  ['cheek',[0,60,0,60],'cheek','accept'],
  ['nose',[0],'cheek','rough'],
  ['hand',[0,400],'hand','rough'],
  ['shoulder',[0],'sleeve','accept'],
  ['ear',[0],'lock','accept'],
  ['body',[0],'chest','guard'],
  ['skirt',[0],'hip','guard'],
] as const)('正面のタッチ %s %o を %s／%s として親へ伝える',async(kind,path,part,reaction)=>{
  const {posted,recorded,line,hime,touch} = await run(spot(kind,'L'));
  touch([...path]);
  expect(posted.mock.calls).toEqual([[{type:'companion-touch',part,reaction},'*']]);
  expect(recorded).not.toHaveBeenCalled();
  expect(line.textContent).not.toBe('');
  expect(hime.dir.touch).toHaveBeenCalledWith(kind+'L',-1);
});

test('続けて触ると断る反応に変わる',async()=>{
  const {posted,hime,touch} = await run(spot('head'));
  for (let i=0;i<4;i++) touch();
  expect(posted.mock.calls.map(call=>call[0].reaction)).toEqual(['accept','accept','accept','avoid']);
  expect(hime.dir.touch).toHaveBeenCalledTimes(3);
  expect(hime.refuse).toHaveBeenCalledTimes(1);
});

test('記録対象でない靴と、何もない所は親へ送らない',async()=>{
  const shoe = await run(spot('shoe'));
  shoe.touch();
  expect(shoe.line.textContent).not.toBe('');
  const none = await run(null);
  none.touch();
  expect(none.line.textContent).toBe('');
  expect(shoe.posted).not.toHaveBeenCalled();
  expect(none.posted).not.toHaveBeenCalled();
});

test('親のないAndroidの画面はAoiTouchへ渡す',async()=>{
  const {posted,recorded,touch} = await run(spot('hair'),false);
  touch();
  expect(posted).not.toHaveBeenCalled();
  expect(JSON.parse(recorded.mock.calls[0]![0])).toEqual({type:'companion-touch',part:'lock',reaction:'accept'});
});

test('会話の返答は字幕・表情・動き・口に出て、終わると元の感情へ戻る',async()=>{
  const {line,hime,window,tick} = await run(null,true,{feeling:7,strength:.8});
  tick();
  expect(hime.dir.expression).toBe('sad');
  expect(hime.frame.mock.lastCall![1]).toBeNull();
  window.receiveSay!({text:'やっほー！',mood:'happy',strength:.55,gesture:'wave'});
  expect(line.textContent).toBe('やっほー！');
  expect(hime.play).toHaveBeenLastCalledWith('wave');
  tick();
  expect(hime.dir.expression).toBe('soft');
  expect(hime.frame.mock.lastCall![1]).toBeGreaterThan(0);
  tick(13000);
  expect(hime.dir.expression).toBe('sad');
  expect(hime.frame.mock.lastCall![1]).toBeNull();
});

test('しぐさだけの指示は字幕を出さずに動く',async()=>{
  const {line,hime,window} = await run(null);
  window.receiveSay!({text:'',mood:'happy',strength:.7,gesture:'pet'});
  expect(hime.dir.touch).toHaveBeenCalledWith('head',1);
  window.receiveSay!({text:'',mood:'happy',strength:.55,gesture:'highfive'});
  expect(hime.play).toHaveBeenCalledWith('wave');
  expect(line.textContent).toBe('');
});

test('ホイールはカーソルの位置へ拡大し、親の表示欄へ倍率を伝える',async()=>{
  const {posted,hime,canvas,window} = await run(null);
  const preventDefault = vi.fn();
  const wheel = (deltaY:number,ctrlKey=false) => canvas.onwheel!({deltaY,deltaMode:0,offsetX:40,offsetY:70,ctrlKey,preventDefault});
  wheel(-100,true);
  expect(preventDefault).not.toHaveBeenCalled();
  wheel(-100);
  expect(preventDefault).toHaveBeenCalledOnce();
  expect(hime.zoom.mock.lastCall).toEqual([expect.closeTo(1.17,1),40,70]);
  expect(posted).toHaveBeenLastCalledWith({type:'companion-zoom',view:'',zoom:expect.closeTo(1.17,1)},'*');
  wheel(100);
  expect(posted).toHaveBeenLastCalledWith({type:'companion-zoom',view:'full',zoom:expect.closeTo(1,3)},'*');
  (window.receiveView as (v:object)=>void)({view:'face'});
  expect(hime.view).toHaveBeenLastCalledWith('face');
  expect(posted).toHaveBeenLastCalledWith({type:'companion-zoom',view:'face',zoom:1},'*');
  (window.receiveView as (v:object)=>void)({zoom:2});
  expect(hime.zoom.mock.lastCall![0]).toBe(2);
});

test('背景のドラッグで見る場所を動かし、体の上では触れる。ダブルクリックで全身へ戻る',async()=>{
  const {hime,canvas,posted,touch,line} = await run(null);
  touch([0,30,90]);
  expect(hime.pan.mock.calls).toEqual([[30,0],[60,0]]);
  expect(posted).toHaveBeenLastCalledWith({type:'companion-zoom',view:'',zoom:1},'*');
  expect(line.textContent).toBe('');
  const press = (timeStamp:number)=>{
    const e = {button:0,pointerId:7,offsetX:20,offsetY:20,timeStamp,type:'pointerup'};
    canvas.onpointerdown!(e);canvas.onpointerup!(e);
  };
  press(1000);
  expect(hime.view).not.toHaveBeenCalled();
  press(1200);
  expect(hime.view).toHaveBeenLastCalledWith('full');

  const body = await run(spot('head'));
  body.touch([0,30,90]);
  expect(body.hime.pan).not.toHaveBeenCalled();
  // The right button moves the view even from her body, and two fingers move and zoom it.
  const at = (pointerId:number,offsetX:number,button=0)=>({button,pointerId,offsetX,offsetY:0,timeStamp:0,type:'pointerup'});
  body.hime.dir.touch.mockClear();
  body.canvas.onpointerdown!(at(1,0,2));body.canvas.onpointermove!(at(1,40));body.canvas.onpointerup!(at(1,40));
  expect(body.hime.pan).toHaveBeenLastCalledWith(40,0);
  expect(body.hime.dir.touch).not.toHaveBeenCalled();
  body.canvas.onpointerdown!(at(1,0));body.canvas.onpointerdown!(at(2,100));
  body.canvas.onpointermove!(at(2,220));
  expect(body.hime.pan).toHaveBeenLastCalledWith(60,0);
  expect(body.hime.zoom.mock.lastCall![0]).toBeCloseTo(2.2);
});

test('3Dでは背景のドラッグで回し、右ボタンで見る場所を動かし、過ごし方を親とやりとりする',async()=>{
  let now = 'home';
  const turn = vi.fn(), choices = [{id:'home',label:'会話'},{id:'read',label:'読書'}];
  const more = {turn, ranges:['full','upper','face','room'], lives:choices, living:()=>({now,doing:now==='read'?'読書':''}),
    live:vi.fn((id:string)=>{now=id;(hime as unknown as {onLive:()=>void}).onLive()})};
  const {hime,canvas,posted,touch,window,tick} = await run(null,true,undefined,more);
  expect(posted).toHaveBeenLastCalledWith({type:'companion-life',now:'home',doing:'',choices},'*');
  touch([0,30,90]);
  expect(turn.mock.calls).toEqual([[30,0],[60,0]]);
  expect(hime.pan).not.toHaveBeenCalled();
  const at = (offsetX:number)=>({button:2,pointerId:1,offsetX,offsetY:0,timeStamp:0,type:'pointerup'});
  canvas.onpointerdown!(at(0));canvas.onpointermove!(at(40));canvas.onpointerup!(at(40));
  expect(hime.pan).toHaveBeenLastCalledWith(40,0);
  const receive = window.receiveView as (v:object)=>void;
  receive({life:'read'});
  expect(more.live).toHaveBeenLastCalledWith('read');
  expect(posted).toHaveBeenCalledWith({type:'companion-life',now:'read',doing:'読書',choices},'*');
  expect(hime.view).toHaveBeenLastCalledWith('room');
  tick(60000);
  expect(hime.play).not.toHaveBeenCalled();
  receive({life:'home'});
  expect(hime.view).toHaveBeenLastCalledWith('full');
});

test('同じ部位を続けて3回触ると段階が変わり、同じセリフを繰り返さず、id付きなら使用通知を送る',async()=>{
  const {posted,line,mute,window,touch} = await run(spot('head'));
  mute.onclick!({currentTarget:mute});
  window.receiveLines!({
    'touch.head.first': [{id:'id-1',text:'一回目の台詞だよ！',face:'smile',motion:'joy'}],
    'touch.head.again': [{id:'id-2',text:'二回目の台詞だよ！',face:'sparkle',motion:'dance'}],
    'touch.head.many': [{id:'id-3',text:'三回目の台詞だよ！',face:'shy',motion:'shake'}],
  });
  touch();
  expect(line.textContent).toBe('一回目の台詞だよ！');
  touch();
  expect(line.textContent).toBe('二回目の台詞だよ！');
  touch();
  expect(line.textContent).toBe('三回目の台詞だよ！');
  const used = posted.mock.calls.filter(c=>c[0].type==='companion-line-used').map(c=>c[0].id);
  expect(used).toEqual(['id-1','id-2','id-3']);
});

test('部位別の台詞はすべて正本 lines.json に定義されている',()=>{
  expect(Object.keys(companionSeeds).length).toBeGreaterThanOrEqual(20);
  for (const [scene, items] of Object.entries(companionSeeds)) {
    expect(items.length, scene).toBeGreaterThanOrEqual(5);
  }
});

test.each(['build_companion_front.mjs','build_companion_front3d.mjs','build_companion_front3d112.mjs','build_companion_front3d113.mjs','build_companion_front3db.mjs'])('配布物は正本から作ったものと同じ内容 %s',name=>{
  expect(()=>execFileSync(process.execPath,[resolve(root,'scripts',name),'--check'],
    {stdio:'pipe',windowsHide:true})).not.toThrow();
});

test('voiced:trueの字幕と表情は文字数時間を超えてもcompanion-saidまで残り、完了後は遅い方で消え、上限60秒で必ず消える',async()=>{
  vi.useFakeTimers();
  try {
    const {line,hime,window,tick} = await run(null,true,{feeling:7,strength:.8});
    const receiveSaid = (window as {receiveSaid?:(v:object)=>void}).receiveSaid;
    expect(receiveSaid).toBeTypeOf('function');
    // 4秒の声（文字数時間は3200ms）: 4000ms経ってもまだ残る
    window.receiveSay!({text:'やっほー！',mood:'happy',strength:.55,gesture:'wave',voiced:true});
    tick(4000);
    vi.advanceTimersByTime(4000);
    expect(line.textContent).toBe('やっほー！');
    expect(hime.dir.expression).toBe('soft');
    // companion-said後、0.4秒で消える
    receiveSaid!({});
    vi.advanceTimersByTime(350);
    expect(line.textContent).toBe('やっほー！');
    tick(450);
    vi.advanceTimersByTime(100);
    expect(line.textContent).toBe('');
    expect(hime.dir.expression).toBe('sad');
    // 短い声（1000ms）: companion-said後も表示から3200msまでは残る
    window.receiveSay!({text:'うん！',mood:'happy',strength:.55,gesture:'nod',voiced:true});
    tick(1000);
    vi.advanceTimersByTime(1000);
    receiveSaid!({});
    vi.advanceTimersByTime(1500);
    expect(line.textContent).toBe('うん！');
    vi.advanceTimersByTime(800);
    expect(line.textContent).toBe('');
    // 通知が来なければ60秒で必ず消える
    window.receiveSay!({text:'待ってるよ',mood:'happy',strength:.55,gesture:'nod',voiced:true});
    vi.advanceTimersByTime(59000);
    expect(line.textContent).toBe('待ってるよ');
    vi.advanceTimersByTime(1100);
    expect(line.textContent).toBe('');
    // clear:true で即消える
    window.receiveSay!({text:'消えるよ',mood:'happy',strength:.55,gesture:'nod',voiced:true});
    receiveSaid!({clear:true});
    expect(line.textContent).toBe('');
  } finally { vi.useRealTimers(); }
});

test('3D・113で対面と生活を切り替えても頭撫で・表示範囲・音声停止を同じモデルに届ける',async()=>{
  vi.useFakeTimers();
  try {
    const record = vi.fn(), playMotion = vi.fn(), setView = vi.fn();
    const room3d = {
      ready: Promise.resolve(), on: false,
      set({on}:{on:boolean}) { this.on = on; },
      stage: { controls: {getDistance:()=>3,addEventListener:vi.fn()}, cam:{kind:'full'} },
      zoomBase:3, onpet:undefined as (()=>void)|undefined,
    };
    const win = {
      room3d, AoiTouch:{record},
      hime:{ready:Promise.resolve(),on:vi.fn(),playMotion,setView,stopMouth:vi.fn(),setExpression:vi.fn()},
    } as Record<string,unknown>;
    win.parent = win;
    const resume = vi.fn(()=>Promise.resolve()), decodeAudioData = vi.fn();
    class AudioContext { resume=resume; decodeAudioData=decodeAudioData; }
    new Function('window','parent','document','addEventListener','AudioContext',source('resources/companion-front3d113/home.js'))(
      win, win, {getElementById:()=>null,documentElement:{classList:{add:vi.fn()}},body:{classList:{add:vi.fn()}}},
      vi.fn(),AudioContext);
    const room = win.receiveRoom as (v:object)=>void, view = win.receiveView as (v:object)=>void;
    room({scene:'plain'});
    view({view:'knee'});
    await vi.advanceTimersByTimeAsync(150);
    expect(room3d.on).toBe(false);
    expect(setView).toHaveBeenCalledWith('knee');
    expect(record).toHaveBeenCalledWith(JSON.stringify({type:'companion-zoom',view:'full',zoom:1}));
    (win.receiveLines as (v:object)=>void)({'touch.head.first':[{id:'test',text:'うれしい！'}]});
    room3d.onpet!();
    expect(record).toHaveBeenCalledWith(JSON.stringify({type:'companion-touch',part:'head',reaction:'accept'}));
    expect(record).toHaveBeenCalledWith(JSON.stringify({type:'companion-line-used',id:'test',text:'うれしい！',recorded:false}));
    room({scene:'home'});
    expect(room3d.on).toBe(true);
    view({view:'room'});
    expect(setView).toHaveBeenLastCalledWith('room');
    room3d.onpet!();
    expect(playMotion.mock.calls).toEqual([['pat'],['pat']]);
    room({scene:'plain'});
    expect(room3d.on).toBe(false);
    view({view:'room'});
    expect(setView).toHaveBeenLastCalledWith('full');
    const voice = win.giveVoice as (text:string,clip:string)=>Promise<void>;
    const enable = win.receiveVoiceEnabled as (enabled:boolean)=>void;
    record.mockClear();
    const pending = voice('テスト','AA==');
    enable(false);
    await pending;
    await voice('消音中','AA==');
    expect(resume).toHaveBeenCalledOnce();
    expect(record.mock.calls).toEqual([true,false].map(playing=>[JSON.stringify({type:'companion-speaking',playing})]));
  } finally { vi.useRealTimers(); }
});

test('3D・113のsayはvoiced:trueで擬似口パクを動かさず、字幕終了もcompanion-saidに従う',async()=>{
  vi.useFakeTimers();
  try {
    const script113 = source('resources/companion-front3d113/home.js');
    const caption = {textContent:'', style:{bottom:''}};
    const listeners: Record<string, ((e:unknown)=>void)[]> = {};
    const hime = {
      ready: Promise.resolve(),
      on: vi.fn(),
      setExpression: vi.fn(),
      playMotion: vi.fn(),
      stopMotion: vi.fn(),
      playMouth: vi.fn(),
      stopMouth: vi.fn(),
      setView: vi.fn(),
    };
    const win: Record<string,unknown> = {
      hime,
      AoiTouch: {record: vi.fn()},
      parent: undefined,
    };
    win.parent = win;
    let now = 1000;
    new Function('window','parent','document','addEventListener','performance',script113)(
      win, win,
      {
        getElementById: (id:string) => id === 'caption' ? caption : null,
        documentElement: {classList:{add:()=>{}}},
        body: {classList:{add:()=>{}, remove:()=>{}, contains:()=>true}},
      },
      (type:string, fn:(e:unknown)=>void) => { listeners[type] = [...(listeners[type] ?? []), fn]; },
      {now: () => now},
    );
    await vi.advanceTimersByTimeAsync(150);
    const receiveSay = win.receiveSay as (v:object)=>void;
    const receiveSaid = win.receiveSaid as ((v:object)=>void)|undefined;
    expect(receiveSaid).toBeTypeOf('function');
    // voiced:true では playMouth を呼ばない
    receiveSay({text:'声ありの台詞',mood:'happy',strength:.7,gesture:'nod',voiced:true});
    expect(hime.playMouth).not.toHaveBeenCalled();
    expect(caption.textContent).toBe('声ありの台詞');
    now += 4000;
    vi.advanceTimersByTime(4000);
    expect(caption.textContent).toBe('声ありの台詞');
    receiveSaid!({});
    vi.advanceTimersByTime(350);
    expect(caption.textContent).toBe('声ありの台詞');
    vi.advanceTimersByTime(100);
    expect(caption.textContent).toBe('');
    // voiced:false では従来どおり擬似口パクを動かす
    receiveSay({text:'声なしの台詞',mood:'happy',strength:.7,gesture:'nod',voiced:false});
    expect(hime.playMouth).toHaveBeenCalledOnce();
    // captionOnly:true は遅れて声が来た時用。モーションを二度再生せず、字幕だけ声の終わりまで出す
    hime.playMotion.mockClear();
    receiveSay({text:'これは二十四文字を超える長い遅着台詞でもモーションを再再生しない',mood:'happy',strength:.7,gesture:'nod',voiced:true,captionOnly:true});
    expect(hime.playMotion).not.toHaveBeenCalled();
    expect(caption.textContent).toBe('これは二十四文字を超える長い遅着台詞でもモーションを再再生しない');
    now += 4000;
    vi.advanceTimersByTime(4000);
    expect(caption.textContent).toBe('これは二十四文字を超える長い遅着台詞でもモーションを再再生しない');
    receiveSaid!({});
    vi.advanceTimersByTime(15000);
    expect(caption.textContent).toBe('');
  } finally { vi.useRealTimers(); }
});

test('Live2DのreceiveSayはcaptionOnly:trueでしぐさを再生せず字幕を声の終わりまで保つ',async()=>{
  vi.useFakeTimers();
  try {
    const {line,hime,window,tick} = await run(null,true,{feeling:0,strength:0});
    const receiveSaid = (window as {receiveSaid?:(v:object)=>void}).receiveSaid!;
    // 6秒先出しで字幕が出て、文字数時間で消えた後
    window.receiveSay!({text:'お待たせ！',mood:'happy',strength:.6,gesture:'nod',voiced:false});
    expect(hime.play).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(4000);
    expect(line.textContent).toBe('');
    // 遅れて声が鳴り始めた時は captionOnly:true で字幕だけ出し、hime.play を再度呼ばない
    hime.play.mockClear();
    window.receiveSay!({text:'お待たせ！',mood:'happy',strength:.6,gesture:'nod',voiced:true,captionOnly:true});
    expect(hime.play).not.toHaveBeenCalled();
    expect(line.textContent).toBe('お待たせ！');
    tick(5000);
    vi.advanceTimersByTime(5000);
    expect(line.textContent).toBe('お待たせ！');
    receiveSaid({});
    vi.advanceTimersByTime(500);
    expect(line.textContent).toBe('');
  } finally { vi.useRealTimers(); }
});

async function run113Embedded(options?: { readyAfter?: boolean }) {
  const script113 = source('resources/companion-front3d113/home.js');
  const caption = {
    textContent: '',
    innerHTML: '',
    dataset: {} as Record<string, string>,
    style: { bottom: '' },
  };
  const listeners: Record<string, ((e: unknown) => void)[]> = {};
  let resolveReady!: () => void;
  const readyPromise = options?.readyAfter
    ? new Promise<void>(r => { resolveReady = r; })
    : Promise.resolve();
  const hime = {
    ready: readyPromise,
    on: vi.fn(),
    setExpression: vi.fn(),
    playMotion: vi.fn(),
    stopMotion: vi.fn(),
    playMouth: vi.fn(),
    stopMouth: vi.fn(),
    setView: vi.fn(),
  };
  const parent = { postMessage: vi.fn() };
  const win: Record<string, unknown> = { hime, parent };
  let now = 1000;
  new Function('window', 'parent', 'document', 'addEventListener', 'performance', script113)(
    win, parent,
    {
      getElementById: (id: string) => id === 'caption' ? caption : null,
      documentElement: { classList: { add: () => {} } },
      body: { classList: { add: () => {}, remove: () => {}, contains: () => true } },
    },
    (type: string, fn: (e: unknown) => void) => { listeners[type] = [...(listeners[type] ?? []), fn]; },
    { now: () => now },
  );
  await vi.advanceTimersByTimeAsync(150);
  const emit = (data: object) => {
    for (const fn of listeners.message ?? []) fn({ data, source: parent });
  };
  return {
    win,
    parent,
    caption,
    hime,
    emit,
    advanceTime: (ms: number) => { now += ms; vi.advanceTimersByTime(ms); },
    markReady: async () => { resolveReady(); await Promise.resolve(); await Promise.resolve(); },
  };
}

test('3D・113はWebの枠の中でも字幕を出し、voiced:trueはcompanion-saidまで残り擬似口パクを動かさない', async () => {
  vi.useFakeTimers();
  try {
    const { caption, hime, emit, advanceTime } = await run113Embedded();
    emit({ type: 'companion-say', text: 'Web枠の返事だよ', mood: 'happy', strength: 0.7, gesture: 'nod', voiced: true });
    expect(caption.textContent).toBe('Web枠の返事だよ');
    expect(hime.playMouth).not.toHaveBeenCalled();
    advanceTime(5000);
    expect(caption.textContent).toBe('Web枠の返事だよ');
    emit({ type: 'companion-said' });
    advanceTime(350);
    expect(caption.textContent).toBe('Web枠の返事だよ');
    advanceTime(100);
    expect(caption.textContent).toBe('');
    emit({ type: 'companion-layout', bottom: 42 });
    expect(caption.style.bottom).toBe('60px');
  } finally { vi.useRealTimers(); }
});

test('3D・113はcompanion-stateで考え中の印としぐさを出し、ひとこと終了後やclear:trueでも考え中なら戻す', async () => {
  vi.useFakeTimers();
  try {
    const { caption, hime, emit, advanceTime } = await run113Embedded();
    emit({ type: 'companion-state', thinking: true, typing: false, talkingZoom: false });
    expect(caption.dataset.thinking).toBe('true');
    expect(caption.innerHTML).toContain('aria-label="考え中"');
    expect(hime.playMotion).toHaveBeenCalledWith('think', expect.objectContaining({ hold: expect.any(Number) }));

    // 待つ間のひとことが出ている時はそれを見せ、消えた後も考え中なら「…」に戻す
    emit({ type: 'companion-say', text: 'ちょっと待ってね', mood: 'neutral', strength: 0.5, gesture: 'none', voiced: false });
    expect(caption.dataset.thinking).toBeUndefined();
    expect(caption.textContent).toBe('ちょっと待ってね');
    advanceTime(5000);
    expect(caption.dataset.thinking).toBe('true');
    expect(caption.innerHTML).toContain('aria-label="考え中"');

    // 返事の1文目が出たら「…」は残さない
    emit({ type: 'companion-say', text: 'お待たせ！答えはこれだよ', mood: 'happy', strength: 0.7, gesture: 'nod', voiced: true });
    expect(caption.dataset.thinking).toBeUndefined();
    expect(caption.textContent).toBe('お待たせ！答えはこれだよ');
    emit({ type: 'companion-state', thinking: false, typing: false, talkingZoom: false });
    expect(caption.textContent).toBe('お待たせ！答えはこれだよ');

    // 話している途中で次の発言を送り、clear:true が届いても考え中なら「…」が残る
    emit({ type: 'companion-state', thinking: true, typing: false, talkingZoom: false });
    expect(caption.dataset.thinking).toBe('true');
    emit({ type: 'companion-said', clear: true });
    expect(caption.dataset.thinking).toBe('true');
    expect(caption.innerHTML).toContain('aria-label="考え中"');

    // 考え中が終われば消える
    emit({ type: 'companion-state', thinking: false, typing: false, talkingZoom: false });
    expect(caption.dataset.thinking).toBeUndefined();
    expect(caption.textContent).toBe('');
  } finally { vi.useRealTimers(); }
});

test('3D・113はready前にcompanion-stateが届いても落ちず、ready後に考え中を反映する', async () => {
  vi.useFakeTimers();
  try {
    const { caption, hime, emit, markReady } = await run113Embedded({ readyAfter: true });
    expect(() => emit({ type: 'companion-state', thinking: true, typing: false, talkingZoom: false })).not.toThrow();
    expect(caption.dataset.thinking).toBe('true');
    expect(caption.innerHTML).toContain('aria-label="考え中"');
    expect(hime.playMotion).not.toHaveBeenCalled();

    await markReady();
    expect(hime.playMotion).toHaveBeenCalledWith('think', expect.objectContaining({ hold: expect.any(Number) }));
  } finally { vi.useRealTimers(); }
});

test('Live2Dは考え中のひとこと時間切れやclear:trueでも「…」に戻し、返事の字幕が出ている時に考え中が終わっても字幕を消さない', async () => {
  vi.useFakeTimers();
  try {
    const { line, window, tick } = await run(null, true, { feeling: 0, strength: 0 });
    const receiveState = (window as { receiveState?: (v: object) => void }).receiveState!;
    const receiveSaid = (window as { receiveSaid?: (v: object) => void }).receiveSaid!;

    receiveState({ thinking: true, typing: false, talkingZoom: false });
    expect(line.dataset.thinking).toBe('true');
    expect(line.innerHTML).toContain('aria-label="考え中"');

    // ひとことが出て時間切れになっても、考え中なら「…」に戻る
    window.receiveSay!({ text: 'ちょっと待ってね', mood: 'neutral', strength: 0.5, gesture: 'none', voiced: false });
    expect(line.dataset.thinking).toBeUndefined();
    expect(line.textContent).toBe('ちょっと待ってね');
    tick(5000);
    vi.advanceTimersByTime(5000);
    expect(line.dataset.thinking).toBe('true');
    expect(line.innerHTML).toContain('aria-label="考え中"');

    // 返事の1文目の字幕が出ている時に考え中が終わっても、字幕は残る
    window.receiveSay!({ text: 'お待たせ！答えはこれだよ', mood: 'happy', strength: 0.7, gesture: 'nod', voiced: true });
    expect(line.dataset.thinking).toBeUndefined();
    expect(line.textContent).toBe('お待たせ！答えはこれだよ');
    receiveState({ thinking: false, typing: false, talkingZoom: false });
    expect(line.textContent).toBe('お待たせ！答えはこれだよ');

    // 返事が終わると空になる
    receiveSaid({});
    vi.advanceTimersByTime(10000);
    expect(line.dataset.thinking).toBeUndefined();
    expect(line.textContent).toBe('');

    // 考え中の割り込み(clear:true)でも「…」を残し、考え中が終わったら空になる
    receiveState({ thinking: true, typing: false, talkingZoom: false });
    expect(line.dataset.thinking).toBe('true');
    receiveSaid({ clear: true });
    expect(line.dataset.thinking).toBe('true');
    expect(line.innerHTML).toContain('aria-label="考え中"');
    receiveState({ thinking: false, typing: false, talkingZoom: false });
    expect(line.dataset.thinking).toBeUndefined();
    expect(line.textContent).toBe('');
  } finally { vi.useRealTimers(); }
});

test('3D・113は考え中が終わると「考える」を止め、返事のしぐさやタッチ反応はどちらの順番でも止めない', async () => {
  vi.useFakeTimers();
  try {
    const script113 = source('resources/companion-front3d113/home.js');
    const caption = {
      textContent: '',
      innerHTML: '',
      dataset: {} as Record<string, string>,
      style: { bottom: '' },
    };
    const listeners: Record<string, ((e: unknown) => void)[]> = {};
    const himeListeners: Record<string, ((e: unknown) => void)[]> = {};
    const emitHime = (type: string, detail: unknown) => {
      for (const fn of himeListeners[type] ?? []) fn(detail);
    };
    let resolveThink: ((v: { ok: boolean; interrupted: boolean }) => void) | null = null;
    const hime = {
      ready: Promise.resolve(),
      on: vi.fn((type: string, fn: (e: unknown) => void) => {
        himeListeners[type] = [...(himeListeners[type] ?? []), fn];
      }),
      setExpression: vi.fn(),
      playMotion: vi.fn((name: string) => {
        emitHime('motionstart', { name });
        if (name === 'think') {
          return new Promise<{ ok: boolean; interrupted: boolean }>(resolve => {
            resolveThink = resolve;
          });
        }
        return Promise.resolve({ ok: true, interrupted: false });
      }),
      stopMotion: vi.fn(() => {
        emitHime('motionend', { name: 'think', interrupted: true });
        resolveThink?.({ ok: true, interrupted: true });
        resolveThink = null;
      }),
      playMouth: vi.fn(),
      stopMouth: vi.fn(),
      setView: vi.fn(),
    };
    const parent = { postMessage: vi.fn() };
    const win: Record<string, unknown> = { hime, parent };
    let now = 1000;
    new Function('window', 'parent', 'document', 'addEventListener', 'performance', script113)(
      win, parent,
      {
        getElementById: (id: string) => id === 'caption' ? caption : null,
        documentElement: { classList: { add: () => {} } },
        body: { classList: { add: () => {}, remove: () => {}, contains: () => true } },
      },
      (type: string, fn: (e: unknown) => void) => { listeners[type] = [...(listeners[type] ?? []), fn]; },
      { now: () => now },
    );
    await vi.advanceTimersByTimeAsync(150);
    const emit = (data: object) => {
      for (const fn of listeners.message ?? []) fn({ data, source: parent });
    };

    // 1. 短い返事(しぐさ無し)では考え中が終わった時に stopMotion で「考える」を解く
    emit({ type: 'companion-state', thinking: true });
    expect(hime.playMotion).toHaveBeenCalledWith('think', expect.objectContaining({ hold: 60 }));
    emit({ type: 'companion-say', text: 'うん！', mood: 'neutral', strength: 0.5, gesture: 'none', voiced: true });
    emit({ type: 'companion-state', thinking: false });
    expect(hime.stopMotion).toHaveBeenCalledTimes(1);

    // 2. companion-say(しぐさあり) → companion-state(false) の順でも、返事のしぐさは止めない
    hime.playMotion.mockClear();
    hime.stopMotion.mockClear();
    emit({ type: 'companion-state', thinking: true });
    emit({ type: 'companion-say', text: 'やっほー！', mood: 'happy', strength: 0.7, gesture: 'nod', voiced: true });
    expect(hime.playMotion).toHaveBeenLastCalledWith('nod', expect.objectContaining({ expression: false }));
    emit({ type: 'companion-state', thinking: false });
    expect(hime.stopMotion).not.toHaveBeenCalled();

    // 3. companion-state(false) → companion-say(しぐさあり) の順では「考える」を止めてから返事のしぐさを始める
    hime.playMotion.mockClear();
    hime.stopMotion.mockClear();
    emit({ type: 'companion-state', thinking: true });
    emit({ type: 'companion-state', thinking: false });
    expect(hime.stopMotion).toHaveBeenCalledTimes(1);
    emit({ type: 'companion-say', text: 'お待たせ！', mood: 'happy', strength: 0.7, gesture: 'wave', voiced: true });
    expect(hime.playMotion).toHaveBeenLastCalledWith('wave', expect.objectContaining({ expression: false }));

    // 4. タッチ反応など別の動きが始まった後に考え中が終わっても、それを止めない
    hime.stopMotion.mockClear();
    emit({ type: 'companion-state', thinking: true });
    emitHime('motionstart', { name: 'poke' });
    emit({ type: 'companion-state', thinking: false });
    expect(hime.stopMotion).not.toHaveBeenCalled();
  } finally { vi.useRealTimers(); }
});
