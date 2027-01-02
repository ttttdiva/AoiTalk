import { fireEvent, render, screen } from '@solidjs/testing-library';
import { createSignal, flush, untrack } from 'solid-js';
import type { RoomTurn } from '../chat/roomLink';
import { afterEach, expect, test, vi } from 'vitest';
import { createLife } from './life';
import Companion from './Companion';
import { react, touchRecord } from './pose';
import { project, unproject } from './space';
import type { Room } from './sync';

const { save, close, cancel, mute }=vi.hoisted(()=>({save:vi.fn(),close:vi.fn(),cancel:vi.fn(),mute:vi.fn()}));
vi.mock('./sync',()=>({
  connectRoom(_owner:string,receive:(room:Room)=>void) {
    receive({life:createLife(Date.now()),scene:'home',gift:'none',decor:{},light:'auto',weather:'auto'});
    return { save,close,reload:vi.fn() };
  },
}));
vi.mock('./Stage',()=>({Stage:()=>null}));
const { move, move3d, has3d } = vi.hoisted(()=>({move:vi.fn(),move3d:vi.fn(),has3d:vi.fn(async()=>[] as string[])}));
let viewed:((view:object)=>void)|undefined, lived:((life:object)=>void)|undefined;
const sayLog = vi.hoisted(()=>[] as {page:string; seq:number; text:string; voiced?:boolean|undefined}[]);
vi.mock('./Front',()=>({hasModel3d:has3d,model3dPages:{'108':'front3d','112':'front3d112','113':'front3d113','aoi':'front3db'},readReaction:async()=>null,Front:(props:{page?:string; room?:{scene:string}; say?:{seq:number;text:string;voiced?:boolean}|undefined; said?:{seq:number;clear?:boolean}|undefined; thinking?:boolean; control?:(fn:unknown)=>void;
  viewed?:(view:object)=>void; lived?:(life:object)=>void; muted?:boolean})=>{
  untrack(()=>{
    if(props.page){props.control?.(move3d);lived=props.lived}
    else{props.control?.(move);viewed=props.viewed}
  });
  let lastSeq = -1;
  return <div data-scene={props.room?.scene} data-testid={props.page??'front'} data-muted={props.muted?'true':'false'}
    data-thinking={props.thinking?'true':'false'}
    data-said-seq={props.said?.seq??0}
    data-said-clear={props.said?.clear?'true':'false'}>{props.page?'立体':'正面'}モデル<q>{(()=>{
      const s=props.say;
      if(s&&s.seq!==lastSeq){lastSeq=s.seq;sayLog.push({page:props.page??'front',seq:s.seq,text:s.text,voiced:s.voiced})}
      return s?.text;
    })()}</q></div>;
}}));
const phase = vi.hoisted(()=>vi.fn(()=> 'idle'));
const speak = vi.hoisted(()=>vi.fn(async()=>{}));
const speakLine = vi.hoisted(()=>vi.fn(async()=>{}));
const speakSentences = vi.hoisted(()=>vi.fn(async(s:readonly string[], o?:{onSentence?:(i:number,s:string,voiced?:boolean)=>void; onEnd?:(reason:string)=>void})=>{ s.forEach((line,i)=>o?.onSentence?.(i,line,true)); o?.onEnd?.('done'); }));
const speakAnswer = vi.hoisted(()=>vi.fn((_o?:{onSentence?:(i:number,s:string,voiced?:boolean)=>void; onEnd?:(reason:string)=>void})=>undefined as unknown));
const warm = vi.hoisted(()=>vi.fn(async()=>{}));
const setVolume = vi.hoisted(()=>vi.fn());
vi.mock('./voice',()=>({createCompanionVoice:()=>({cancel,mute,dispose:cancel,error:()=>'',phase,speak,speakLine,speakSentences,speakAnswer,warm,volume:()=>1,setVolume,sample:()=>({open:0,form:0,speaking:false})})}));
afterEach(()=>{phase.mockReturnValue('idle');sayLog.length=0;vi.useRealTimers();vi.clearAllMocks()});

function click(name:string){
  fireEvent.click(screen.getByRole('button',{name}));flush();
}
test('キャラクターモードは対面タブから開き、生活タブと会話UIを併用できる',()=>{
  render(()=><Companion standalone={false} owner="one" back={()=>{}}/>);
  flush();
  expect(screen.getByRole('tab',{name:'対面'})).toHaveAttribute('aria-selected','true');
  expect(screen.getAllByRole('tab').map(node=>node.textContent)).toEqual(['対面','生活']);
  expect(screen.getAllByText('正面モデル').length).toBeGreaterThan(0);
  // 正面に部屋の設定は効かないので、生活タブだけに出す。
  expect(screen.queryByRole('button',{name:'部屋'})).toBeNull();
  fireEvent.click(screen.getByRole('tab',{name:'生活'}));flush();
  expect(screen.getByRole('button',{name:'部屋'})).toBeVisible();
  expect(screen.getByRole('tab',{name:'生活'})).toHaveAttribute('aria-selected','true');
  expect(screen.getAllByText('正面モデル').length).toBeGreaterThan(0);
  expect(screen.queryByText('仮モデル')).toBeNull();
});
test('3Dモデルは配られている時だけ対面のプルダウンに出し、選んでから読み込み、台詞はその画面だけに渡す',async()=>{
  const plain=render(()=><Companion standalone={true} owner="one" back={()=>{}}/>);
  await Promise.resolve();flush();
  expect(screen.queryByLabelText('モデル')).toBeNull();
  plain.unmount();
  has3d.mockResolvedValueOnce(['108']);
  render(()=><Companion standalone={true} owner="one" back={()=>{}}/>);
  const select=await screen.findByLabelText('モデル') as HTMLSelectElement;
  expect(screen.getAllByRole('tab').map(node=>node.textContent)).toEqual(['対面','生活']);
  expect(select.value).toBe('live2d');
  expect([...select.options].map(option=>option.textContent)).toEqual(['Live2D','3D・108']);
  expect(screen.queryByTestId('front3d')).toBeNull();
  const line=(page:string)=>screen.getByTestId(page).querySelector('q')!.textContent;
  expect(line('front')).not.toBe('');
  fireEvent.change(select,{target:{value:'108'}});flush();
  expect(screen.getByRole('tab',{name:'対面'})).toHaveAttribute('aria-selected','true');
  expect(line('front3d')).toBe('');
  click('ふれあい');click('頭を撫でる');
  expect(line('front3d')).not.toBe('');
  expect(line('front')).toBe('');
  fireEvent.change(select,{target:{value:'live2d'}});flush();
  expect(screen.getByTestId('front3d')).toBeInTheDocument();
  expect(line('front')).toBe('');
});
test('3Dモデルの部屋パネルで過ごし方を、表示パネルで部屋全体を選べる',async()=>{
  has3d.mockResolvedValueOnce(['108']);
  render(()=><Companion standalone={true} owner="one" back={()=>{}}/>);
  const select=await screen.findByLabelText('モデル') as HTMLSelectElement;
  fireEvent.change(select,{target:{value:'108'}});flush();
  click('部屋');
  expect(screen.getByRole('tab',{name:'対面'})).toHaveAttribute('aria-selected','true');
  expect(screen.queryByLabelText('天気')).toBeNull();
  lived!({now:'auto',doing:'読書',choices:[{id:'home',label:'会話に戻る'},{id:'auto',label:'おまかせ'},{id:'read',label:'本を読む'}]});flush();
  expect(screen.getByRole('button',{name:'おまかせ'})).toHaveAttribute('aria-pressed','true');
  expect(screen.getByText('読書')).toBeVisible();
  click('本を読む');
  expect(move3d).toHaveBeenLastCalledWith({life:'read'});
  click('表示');click('部屋全体');
  expect(move3d).toHaveBeenLastCalledWith({view:'room'});
  expect(move).not.toHaveBeenCalled();
});
test('キャラクターとモデルは別のプルダウンで切り替え、選択を覚える',async()=>{
  localStorage.clear();
  has3d.mockResolvedValueOnce(['108','112','113','aoi']);
  render(()=><Companion standalone={true} owner="one" back={()=>{}}/>);
  const select=await screen.findByLabelText('モデル') as HTMLSelectElement;
  const character=screen.getByLabelText('キャラクター') as HTMLSelectElement;
  // 既定は鳴花ヒメのLive2D。モデル側に琴葉葵は入っていない。
  expect(character.value).toBe('hime');
  expect([...character.options].map(option=>option.textContent)).toEqual(['鳴花ヒメ','琴葉葵']);
  expect(select.value).toBe('live2d');
  expect([...select.options].map(option=>option.textContent)).toEqual(['Live2D','3D・108','3D・112','3D・113']);
  fireEvent.change(select,{target:{value:'113'}});flush();
  expect(select.value).toBe('113');
  expect(screen.getByTestId('front3d113')).toBeInTheDocument();
  expect(localStorage.getItem('aoitalk-companion-model3d')).toBe('113');
  fireEvent.change(select,{target:{value:'112'}});flush();
  expect(select.value).toBe('112');
  expect(screen.getByTestId('front3d112')).toBeInTheDocument();
  expect(screen.queryByTestId('front3d')).toBeNull();
  fireEvent.change(select,{target:{value:'108'}});flush();
  expect(select.value).toBe('108');
  expect(screen.getByTestId('front3d')).toBeInTheDocument();
  expect(localStorage.getItem('aoitalk-companion-model3d')).toBe('108');
  // 琴葉葵へ切り替えるとモデルは彼女の3D・112だけになり、選択が保存される。
  fireEvent.change(character,{target:{value:'aoi'}});flush();
  expect(character.value).toBe('aoi');
  expect(select.value).toBe('aoi');
  expect([...select.options].map(option=>option.textContent)).toEqual(['3D・112']);
  expect(screen.getByTestId('front3db')).toBeInTheDocument();
  expect(localStorage.getItem('aoitalk-companion-model3d')).toBe('aoi');
  // 鳴花ヒメへ戻ると、前に選んでいた108に戻る。読み込んだページは残る。
  fireEvent.change(character,{target:{value:'hime'}});flush();
  expect(character.value).toBe('hime');
  expect(select.value).toBe('108');
  expect(screen.getByTestId('front3d')).toBeInTheDocument();
  expect(screen.getByTestId('front3db')).toBeInTheDocument();
  // 生活ではモデル選択を出さず、対面へ戻ると選んでいたモデルに戻る。
  fireEvent.click(screen.getByRole('tab',{name:'生活'}));flush();
  expect(screen.queryByLabelText('モデル')).toBeNull();
  fireEvent.click(screen.getByRole('tab',{name:'対面'}));flush();
  expect((screen.getByLabelText('モデル') as HTMLSelectElement).value).toBe('108');
  localStorage.clear();
});
test('113は同じページのまま背景と表示範囲を切り替え、再入場でも読み上げ設定を保つ',async()=>{
  localStorage.clear();
  has3d.mockResolvedValueOnce(['113']);
  const ui=render(()=><Companion standalone owner="one" back={()=>{}}/>);
  fireEvent.change(await screen.findByLabelText('モデル'),{target:{value:'113'}});flush();
  const page=screen.getByTestId('front3d113');
  expect(page).toHaveAttribute('data-scene','plain');
  click('表示');click('膝上');
  expect(move3d).toHaveBeenLastCalledWith({view:'knee'});
  fireEvent.click(screen.getByRole('tab',{name:'生活'}));flush();
  expect(page).toHaveAttribute('data-scene','home');
  click('部屋全体');
  expect(move3d).toHaveBeenLastCalledWith({view:'room'});
  fireEvent.click(screen.getByRole('tab',{name:'対面'}));flush();
  expect(screen.getByTestId('front3d113')).toBe(page);
  expect(page).toHaveAttribute('data-scene','plain');
  expect(screen.getByLabelText('モデル')).toHaveValue('113');
  click('読み上げ');
  ui.unmount();
  render(()=><Companion standalone owner="one" back={()=>{}}/>);flush();
  expect(screen.getByLabelText('読み上げ')).toHaveAttribute('aria-pressed','false');
  localStorage.clear();
});
test('112でも部屋パネルで過ごし方を選べる',async()=>{
  localStorage.clear();
  has3d.mockResolvedValueOnce(['108','112']);
  render(()=><Companion standalone={true} owner="one" back={()=>{}}/>);
  const select=await screen.findByLabelText('モデル') as HTMLSelectElement;
  fireEvent.change(select,{target:{value:'112'}});flush();
  // 112が過ごし方を返したら、部屋パネルに選択肢が出る。
  lived!({now:'home',doing:'',choices:[{id:'home',label:'会話に戻る'},{id:'sit',label:'座る'},{id:'walk',label:'歩く'}]});flush();
  click('部屋');
  expect(screen.getByRole('button',{name:'会話に戻る'})).toHaveAttribute('aria-pressed','true');
  click('座る');
  expect(move3d).toHaveBeenLastCalledWith({life:'sit'});
  localStorage.clear();
});
test('会話欄の横の部屋は入力欄を重ねず、新しい返事を演じる',async()=>{
  const [turn,setTurn]=createSignal<RoomTurn>({session:'s1',busy:false,composing:false,resident:true,name:'鳴花ヒメ'});
  render(()=><Companion standalone={false} owner="one" session="s1" back={()=>{}} turn={turn}/>);
  flush();
  expect(screen.queryByRole('button',{name:'会話'})).toBeNull();
  expect(screen.queryByRole('textbox')).toBeNull();
  setTurn({session:'s1',busy:false,composing:false,resident:true,name:'鳴花ヒメ',
    reply:{id:'r1',text:'おかえりなさい',input:'ただいま',failed:false}});
  flush();
  await vi.waitFor(()=>expect(screen.getByTestId('front').querySelector('q')!.textContent).toBe('おかえりなさい'));
});
test('会話欄の横の部屋は、鳴花ヒメ以外の返事を演じない',async()=>{
  const [turn,setTurn]=createSignal<RoomTurn>({session:'s2',busy:false,composing:false,resident:false,name:'葵'});
  render(()=><Companion standalone={false} owner="one" session="s2" back={()=>{}} turn={turn}/>);
  flush();
  expect(screen.getByText('葵（会話欄のみ）')).toBeInTheDocument();
  setTurn({session:'s2',busy:false,composing:false,resident:false,name:'葵',
    reply:{id:'r2',text:'葵の返事',input:'ただいま',failed:false}});
  flush();
  await Promise.resolve();flush();
  expect(screen.getByTestId('front').querySelector('q')!.textContent).not.toBe('葵の返事');
});
test.each(['starting','recording','recognizing'])('録音操作中に会話から離れたら中止する %s', state=>{
  render(()=><Companion standalone={false} owner="one" back={()=>{}}/>);
  flush();phase.mockReturnValue(state);cancel.mockClear();
  click('表示');
  expect(cancel).toHaveBeenCalledOnce();
});
test('作業中の挨拶は催促しない。触れ合いを見送って同じ活動に戻る',()=>{
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-06-15T10:00:00+09:00'));
  const randomSpy = vi.spyOn(Math, 'random').mockReturnValue(0);
  try {
  const root=render(()=><Companion standalone={true} owner="person" back={()=>{}}/>);
  flush();
  expect(screen.getByRole('status').textContent).toMatch(/おはよ|朝だね|やっほー|こんにちは|こんばんは|おかえり|こんな時間|深夜|おひさま|おやつ|ぽかぽか|夜更かし|今日も|お昼/);
  vi.advanceTimersByTime(4100);flush();
  expect(screen.queryByRole('status')).toBeNull();
  click('ふれあい'); click('ハイタッチ');
  expect(screen.getByText('手を合わせる')).toBeVisible();
  vi.advanceTimersByTime(8000);flush();
  expect(screen.getByText('ハイタッチ')).toBeVisible();
  expect(save.mock.lastCall?.[0].life.activity).toBe('write');
  expect(screen.queryByRole('button',{name:'ぬいぐるみ'})).toBeNull();
  fireEvent.click(screen.getByRole('tab',{name:'生活'}));flush();
  click('ぬいぐるみ');
  expect(save.mock.lastCall?.[0].gift).toBe('plush');
  root.unmount();flush();
  expect(close).toHaveBeenCalledOnce();
  expect(cancel).toHaveBeenCalled();
  } finally { randomSpy.mockRestore(); }
});
test('チャット全体が非表示になればマイクを解放する',async()=>{
  const mounted=render(()=><div><Companion standalone={false} owner="person" back={()=>{}}/></div>);
  flush();phase.mockReturnValue('recording');cancel.mockClear();
  mounted.container.firstElementChild!.setAttribute('hidden','');
  await Promise.resolve();flush();
  expect(cancel).toHaveBeenCalledOnce();
});
test('入力中・IME変換確定は送らず、割り込み後に遅れた応答を捨てる',async()=>{
  const binding=vi.fn(async()=>({text:'古い返答',mood:'happy' as const}));
  render(()=><Companion standalone={false} owner="one" back={()=>{}} binding={binding}/>);
  flush();
  const input=screen.getByRole('textbox');
  fireEvent.input(input,{target:{value:'質問です'}});flush();
  fireEvent.keyDown(input,{key:'Enter',isComposing:true});
  expect(binding).not.toHaveBeenCalled();
  click('送信');click('中断');
  await Promise.resolve();await Promise.resolve();flush();
  expect(binding).toHaveBeenCalledOnce();
  expect(screen.queryByText('古い返答')).toBeNull();
});
test('招待の音声が終わる前にも手を合わせられる',()=>{
  render(()=><Companion standalone={true} owner="person" back={()=>{}}/>);flush();
  click('ふれあい');click('ハイタッチ');
  phase.mockReturnValue('playing');click('手を合わせる');
  expect(screen.getByRole('status')).toHaveTextContent('やった');
});
test('一枚描くと作品と活動が同時に反映される',()=>{
  render(()=><Companion standalone={true} owner="person" back={()=>{}}/>);flush();
  click('ふれあい');click('一枚描いてもらう');
  expect(save.mock.lastCall?.[0].life.activity).toBe('draw');
  expect(save.mock.lastCall?.[0].life.works).toHaveLength(1);
});
test('手を合わせる向き・繰り返し・眠っている時の接触を区別する',()=>{
  const hand={part:'hand' as const,duration:130,distance:2,count:1,direction:0};
  const first=()=>0;
  expect(react(hand,false,first).gesture).toBe('highfive');
  expect(react(hand,true,first).gesture).toBe('touch');
  expect(react({...hand,part:'horn',count:4},false,first).mood).toBe('annoyed');
  expect(react({...hand,asleep:true},true,first)).toMatchObject({mood:'surprised',gesture:'none'});
});
test('エンジンへ残す接触の意味は正面モデルと同じ',()=>{
  const c={part:'head' as const,duration:400,distance:60,count:1,direction:1};
  expect(touchRecord(c)).toEqual({part:'head',reaction:'accept'});
  expect(touchRecord({...c,distance:600})).toEqual({part:'head',reaction:'rough'});
  expect(touchRecord({...c,part:'leg'})).toEqual({part:'hip',reaction:'guard'});
  expect(touchRecord({...c,count:4})).toEqual({part:'head',reaction:'avoid'});
});
test('カメラ位置が変化しても同じ床の点に置ける',()=>{
  for(const offset of [-250,0,250]){
    const p=project({x:123,z:152},offset);
    const result=unproject(p.x,p.y,offset);
    expect(result.x).toBeCloseTo(123);
    expect(result.z).toBeCloseTo(152);
  }
});

test('表示パネルは開いているタブの画面だけを動かし、今の範囲を示す',()=>{
  localStorage.clear();
  render(()=><Companion standalone={true} owner="one" back={()=>{}}/>);flush();
  click('表示');
  expect(screen.getByRole('button',{name:'膝上'})).toHaveAttribute('aria-pressed','true');
  expect(screen.queryByRole('button',{name:'部屋全体'})).toBeNull();
  click('顔');
  expect(move).toHaveBeenLastCalledWith({view:'face'});
  viewed!({view:'',zoom:2});flush();
  expect(screen.getByRole('button',{name:'膝上'})).toHaveAttribute('aria-pressed','false');
  expect(Number((screen.getByLabelText('拡大') as HTMLInputElement).value)).toBeCloseTo(Math.log(2),1);
  expect(screen.getByTestId('front')).toHaveAttribute('data-muted','false');
  fireEvent.click(screen.getByRole('button',{name:'読み上げ'}));flush();
  expect(screen.getByTestId('front')).toHaveAttribute('data-muted','true');
  expect(localStorage.getItem('aoitalk-companion-voice-enabled')).toBe('0');
  fireEvent.input(screen.getByLabelText('音量'),{target:{value:'0.5'}});flush();
  expect(setVolume).toHaveBeenCalledWith(0.5);
  expect(localStorage.getItem('aoitalk-companion-voice-volume')).toBe('0.5');
  fireEvent.click(screen.getByRole('tab',{name:'生活'}));flush();
  expect(screen.getByRole('button',{name:'いつもの距離'})).toHaveAttribute('aria-pressed','true');
  expect(screen.queryByRole('button',{name:'上半身'})).toBeNull();
  click('部屋');
  fireEvent.click(screen.getByRole('tab',{name:'対面'}));flush();
  expect(screen.queryByRole('complementary')).toBeNull();
  localStorage.clear();
});

test('放置すると独り言を言い、操作で止まる',()=>{
  vi.useFakeTimers();
  render(()=><Companion standalone={true} owner="person" back={()=>{}}/>);
  flush();
  vi.advanceTimersByTime(92000);flush();
  expect(screen.getByRole('status').textContent).toMatch(/ふふ|フレーズ|伸び|お話|お茶|髪|静か|作品/);
});

test('返事を書き終わっても1文目の声が鳴るまで考え中を続け、鳴った瞬間に消す',()=>{
  localStorage.clear();
  let triggerSentence: ((i:number,s:string,voiced?:boolean)=>void)|undefined;
  speakSentences.mockImplementationOnce(async (_sentences, opts)=>{ triggerSentence = opts?.onSentence; });
  const [turn,setTurn]=createSignal<RoomTurn>({session:'s1',busy:false,composing:false,resident:true,name:'鳴花ヒメ'});
  render(()=><Companion standalone={false} owner="one" session="s1" back={()=>{}} turn={turn}/>);
  flush();
  setTurn({session:'s1',busy:true,composing:false,resident:true,name:'鳴花ヒメ'});
  flush();
  expect(screen.getByTestId('front')).toHaveAttribute('data-thinking','true');
  setTurn({session:'s1',busy:false,composing:false,resident:true,name:'鳴花ヒメ',
    reply:{id:'r1',text:'おかえり！',input:'ただいま',failed:false}});
  flush();
  // 1文目の声がまだ鳴っていないので考え中は続いたまま。
  expect(screen.getByTestId('front')).toHaveAttribute('data-thinking','true');
  triggerSentence?.(0,'おかえり！',true);
  flush();
  expect(screen.getByTestId('front')).toHaveAttribute('data-thinking','false');
});

test('途中の文字が来ない返事で声オンなら1文目の字幕としぐさは声と同時に1回だけ出す',()=>{
  localStorage.clear();
  let triggerSentence: ((i:number,s:string,voiced?:boolean)=>void)|undefined;
  speakSentences.mockImplementationOnce(async (_sentences, opts)=>{ triggerSentence = opts?.onSentence; });
  const [turn,setTurn]=createSignal<RoomTurn>({session:'s1',busy:false,composing:false,resident:true,name:'鳴花ヒメ'});
  render(()=><Companion standalone={false} owner="one" session="s1" back={()=>{}} turn={turn}/>);
  flush();
  sayLog.length=0;
  setTurn({session:'s1',busy:false,composing:false,resident:true,name:'鳴花ヒメ',
    reply:{id:'r1',text:'おかえりなさい！',input:'ただいま',failed:false}});
  flush();
  // 声が鳴る前にはまだ出さない。
  expect(sayLog.filter(s=>s.text==='おかえりなさい！')).toHaveLength(0);
  triggerSentence?.(0,'おかえりなさい！',true);
  flush();
  expect(sayLog.filter(s=>s.text==='おかえりなさい！')).toHaveLength(1);
});

test('中断操作（Esc・会話切替）で考え中の点と字幕を消し、声オフは考え中を保つ',()=>{
  localStorage.clear();
  const [session,setSession]=createSignal('s1');
  const [turn,setTurn]=createSignal<RoomTurn>({session:'s1',busy:false,composing:false,resident:true,name:'鳴花ヒメ'});
  render(()=><Companion standalone={false} owner="one" session={session()} back={()=>{}} turn={turn}/>);
  flush();
  // 1. 声オフでは声だけ止め、考え中と字幕は消さない
  setTurn({session:'s1',busy:true,composing:false,resident:true,name:'鳴花ヒメ'});flush();
  expect(screen.getByTestId('front')).toHaveAttribute('data-thinking','true');
  fireEvent.click(screen.getByRole('button',{name:'読み上げ'}));flush();
  expect(mute).toHaveBeenCalled();
  expect(screen.getByTestId('front')).toHaveAttribute('data-thinking','true');
  expect(screen.getByTestId('front')).toHaveAttribute('data-said-clear','false');
  // 声を戻して会話切替
  fireEvent.click(screen.getByRole('button',{name:'読み上げ'}));flush();
  setTurn({session:'s1',busy:false,composing:false,resident:true,name:'鳴花ヒメ'});flush();
  setTurn({session:'s1',busy:true,composing:false,resident:true,name:'鳴花ヒメ'});flush();
  expect(screen.getByTestId('front')).toHaveAttribute('data-thinking','true');
  setSession('s2');flush();
  expect(screen.getByTestId('front')).toHaveAttribute('data-thinking','false');
  expect(screen.getByTestId('front')).toHaveAttribute('data-said-clear','true');
  // Esc で中断
  setTurn({session:'s2',busy:false,composing:false,resident:true,name:'鳴花ヒメ'});flush();
  setTurn({session:'s2',busy:true,composing:false,resident:true,name:'鳴花ヒメ'});flush();
  phase.mockReturnValue('playing');
  fireEvent.keyDown(window,{key:'Escape'});flush();
  expect(screen.getByTestId('front')).toHaveAttribute('data-thinking','false');
  expect(screen.getByTestId('front')).toHaveAttribute('data-said-clear','true');
  localStorage.clear();
});
