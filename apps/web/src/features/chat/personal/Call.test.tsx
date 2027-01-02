import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { afterEach, expect, test, vi } from 'vitest';
import { createSignal, flush } from 'solid-js';
import { invalidateRequests } from '../../../platform';
import type { ChatMessage } from '../conversation';
import type { ToolContext } from '../tools';
import { createVoicePlayback } from '../../characters/playback';
import { createCall } from './Call';
import { liveRoot, type Mode } from './CallProtocol';

class Peer {
  static all: Peer[] = [];
  constructor() { Peer.all.push(this); }
  addTrack = vi.fn();
  close = vi.fn();
  channel = {
    onopen: () => {},
    onmessage: (_event:{data:string}) => {},
    onclose: () => {},
    send:vi.fn(),
    close:vi.fn(),
    readyState:'open',
  };
  createDataChannel = vi.fn(() => this.channel);
  createOffer = vi.fn(async () => ({type:'offer',sdp:'sdp-offer'}));
  setLocalDescription = vi.fn(async () => {});
  setRemoteDescription = vi.fn(async () => { this.channel.onopen(); });
  emit(data:object) { this.channel.onmessage({data:JSON.stringify(data)}); flush(); }
}
const conversation = {id:'chat1', project_id:'work', character_name:'葵'};
const active = (mode:Mode = 'realtime_native', id = 'call1') => ({
  id, live_session_id:id, voice_session_id:id, mode, status:'active', session_id:'chat1',
  conversation_session_id:'chat1', actor:{id:'owner'}, project_id:'work',
});
const success = () => Response.json({success:true});
const button = (name:string) => screen.getByRole('button',{name});
const click = (name:string) => { fireEvent.click(button(name)); flush(); };
const choose = (value:Mode) => {
  fireEvent.change(screen.getByLabelText('通話方式'),{target:{value}});
  flush();
};
function mount(
  response?:(path:string,init:RequestInit) => Response | Promise<Response> | undefined,
  profile = 'personal',
) {
  const request = vi.fn(async (url:string, init:RequestInit) => {
    const path = url.replace(/^\/at\//u, '/');
    const result = response?.(path,init);
    if (result) return result;
    if (path === liveRoot) return Response.json({session:active()});
    if (path === '/api/live-voice/sdp' || path.endsWith('/webrtc')) return Response.json({sdp:'answer'});
    if (path === '/api/voice-sessions') {
      const mode = JSON.parse(String(init.body)).mode;
      return Response.json({session:active(mode),voice_session_id:'call1'});
    }
    if (path.endsWith('/call1') && !init.method) return Response.json({session:active()});
    return success();
  });
  const track = { enabled:true, stop:vi.fn() };
  const stream = {getTracks:() => [track],getAudioTracks:() => [track]};
  const getUserMedia = vi.fn(async () => stream);
  vi.stubGlobal('RTCPeerConnection',Peer);
  vi.stubGlobal('navigator',{...navigator,mediaDevices:{getUserMedia}});
  vi.stubGlobal('fetch',request);
  const [assistant, setAssistant] = createSignal<ChatMessage>();
  const [online,setOnline] = createSignal(true);
  const host:ToolContext = {
    id:() => conversation.id, actor:() => 'owner', lock:vi.fn(), last:assistant, assistant,
    projectContext:() => false, restoreProjectContext:vi.fn(), refreshHistory:vi.fn(), live:() => false, available:online,
    session:() => conversation, settings:() => ({}),
    capabilities:() => ({ profile,features:{ voice_input:true,tts_output:true } }),
    online, working:() => false, disabled:() => false, setSession:vi.fn(), setSettings:vi.fn(),
    append:vi.fn(), draft:()=>'', open:vi.fn(), navigate:vi.fn(), openSession:vi.fn(),
    manage:vi.fn(), reloadMessages:vi.fn(), accepted:vi.fn(),
  };
  const playback = createVoicePlayback();
  const view = render(() => {
    const call = createCall(host,playback);
    return <>{call.action()}{call.menu()}{call.panel()}</>;
  });
  const byPath = (path:string) => request.mock.calls.filter(([url]) => url.endsWith(path));
  const begin = (mode:Mode = 'realtime_native') => {
    click('音声通話');
    choose(mode);
    click('通話を開始');
  };
  return {host, request, begin, track, getUserMedia, stream, setAssistant, setOnline, byPath, ...view};
}

afterEach(() => {
  Peer.all = [];
  history.replaceState(null,'','/');
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test('会話IDと通話IDを分離し、SDPを認証経路だけに送り、イベント本文を転送しない', async () => {
  history.replaceState(null,'','/at/');
  const {host, request, getUserMedia, track, byPath} = mount();
  click('音声通話');
  expect(getUserMedia).not.toHaveBeenCalled();
  choose('realtime_native');
  const start = button('通話を開始');
  fireEvent.click(start);
  fireEvent.click(start);
  flush();
  await screen.findByText('ミュート');
  expect(getUserMedia).toHaveBeenCalledOnce();
  const peer = Peer.all[0]!;
  expect(peer.createDataChannel).toHaveBeenCalledWith('oai-events');
  expect(peer.setRemoteDescription).toHaveBeenCalledWith({type:'answer',sdp:'answer'});
  expect(JSON.parse(String(byPath(liveRoot)[0]![1].body))).toEqual({
    provider:'openai_realtime',conversation_session_id:'chat1',character_name:'葵',project_id:'work',include_project_context:false,
  });
  expect(JSON.parse(String(byPath('/sdp')[0]![1].body))).toEqual({sdp:'sdp-offer',session_id:'call1'});
  const event = {type:'response.created',event_id:'ev1',session:{client_secret:'secret'}};
  peer.emit(event);
  peer.emit(event);
  peer.emit({type:'response.output_audio_transcript.delta',delta:'字幕'});
  peer.emit({type:'response.output_text.delta',delta:'重複'});
  peer.emit({type:'response.function_call_arguments.done',arguments:'secret'});
  expect(screen.getByText(/字幕/u)).toBeInTheDocument();
  expect(screen.queryByText(/重複/u)).not.toBeInTheDocument();
  expect(byPath('/call1/events').map(([,init]) => JSON.parse(String(init.body))))
    .toEqual([{type:'response.created',source:'browser',event_id:'ev1'}]);
  click('ミュート');
  expect(track.enabled).toBe(false);
  click('ミュートを解除');
  expect(track.enabled).toBe(true);
  click('応答を中断');
  expect(peer.channel.send).toHaveBeenCalledWith('{"type":"response.cancel"}');
  click('通話を終了');
  await screen.findByText('再接続');
  expect(byPath('/call1/end')).toHaveLength(1);
  expect(host.lock).toHaveBeenLastCalledWith(false);
  expect(track.stop).toHaveBeenCalledOnce();
  expect(peer.close).toHaveBeenCalledOnce();
  expect(peer.channel.close).toHaveBeenCalledOnce();
  peer.emit({type:'response.created',event_id:'stale'});
  for (const [url,init] of request.mock.calls) {
    expect(url).toMatch(/^\/at\/api\//u);
    expect(init.credentials).toBe('same-origin');
    expect(new Headers(init.headers).get('X-AoiTalk-Client')).toBe('workspace');
    expect(String(init.body)).not.toMatch(/secret|字幕|重複|stale/u);
  }
  click('再接続');
  await screen.findByText('ミュート');
  expect(Peer.all).toHaveLength(2);
  Peer.all[1]!.channel.onclose();
  await screen.findByText('再接続');
  expect(byPath('/call1/end')).toHaveLength(2);
});

test('マイク許可の待機中に取り消すと、遅れて返されたトラックも解放する',async () => {
  const {begin, getUserMedia, stream, track, request} = mount();
  const pending = Promise.withResolvers<typeof stream>();
  getUserMedia.mockReturnValueOnce(pending.promise);
  begin();
  click('接続をキャンセル');
  pending.resolve(stream);
  await waitFor(() => expect(track.stop).toHaveBeenCalledOnce());
  expect(request).not.toHaveBeenCalled();
});

test('作成要求の応答を待たずに録音を停止し、遅れて作成された通話だけを終了する',async () => {
  const pending = Promise.withResolvers<Response>();
  const {begin,track,byPath} = mount(path => path === liveRoot ? pending.promise : undefined);
  begin();
  await waitFor(() => expect(byPath(liveRoot)).toHaveLength(1));
  click('接続をキャンセル');
  expect(track.stop).toHaveBeenCalledOnce();
  pending.resolve(Response.json({session:active()}));
  await screen.findByText('再接続');
  expect(byPath('/call1/end')).toHaveLength(1);
  expect(Peer.all).toHaveLength(0);
});

test('再読込した接続中の通話は本人の分だけ表示し、終了前に再認可する', async () => {
  const {byPath} = mount(path => {
    if (path === liveRoot) return Response.json({sessions:[active(),{...active('pipeline','foreign'),actor:{id:'other'}}]});
    if (path.endsWith('/call1')) return Response.json({session:{...active(),actor:{id:'other'}}});
  });
  vi.spyOn(window,'confirm').mockReturnValue(true);
  click('通話と会話履歴');
  await screen.findByText('この通話を終了');
  click('この通話を終了');
  await screen.findByRole('alert');
  expect(byPath('/call1')).toHaveLength(1);
  expect(byPath('/end')).toHaveLength(0);
});

test('認可SDPで403の場合は接続を閉じ、エラー本文を表示しない', async () => {
  const {begin,track} = mount(path => path.endsWith('/sdp') ? Response.json({detail:'secret'},{status:403}) : undefined);
  begin();
  expect(await screen.findByRole('alert')).toHaveTextContent('権限');
  expect(screen.queryByText(/secret/u)).not.toBeInTheDocument();
  expect(track.stop).toHaveBeenCalledOnce();
  expect(Peer.all[0]?.setRemoteDescription).not.toHaveBeenCalled();
});

test('別のアカウントへの変更時にマイクと明細を同期破棄し、新しい認証主体で後処理を送らない', async () => {
  const {begin,track,byPath} = mount();
  begin();
  await screen.findByText('ミュート');
  Peer.all[0]!.emit({type:'response.output_text.delta',delta:'非公開'});
  invalidateRequests();
  flush();
  expect(track.stop).toHaveBeenCalledOnce();
  expect(screen.queryByText(/非公開/u)).not.toBeInTheDocument();
  expect(byPath('/end')).toHaveLength(0);
});

test('Enterpriseでは通話の入口やマイク要求を生成しない', () => {
  const {request,getUserMedia} = mount(undefined,'enterprise');
  expect(screen.queryByLabelText('音声通話')).not.toBeInTheDocument();
  expect(screen.queryByText('通話と会話履歴')).not.toBeInTheDocument();
  expect(getUserMedia).not.toHaveBeenCalled();
  expect(request).not.toHaveBeenCalled();
});

test('キャラクター音声は認証済みソケットから再生し、完了した現行世代だけを確認する', async () => {
  history.replaceState(null,'','/at/');
  class AudioSocket {
    static OPEN = 1;
    static instance: AudioSocket;
    readyState = 1;
    onmessage = (_event:{data:unknown}) => {};
    onopen = () => {};
    send = vi.fn();
    close = vi.fn();
    constructor(readonly url:string) {
      AudioSocket.instance = this;
      queueMicrotask(() => this.onopen());
    }
    emit(message:object) { this.onmessage({data:JSON.stringify(message)}); }
    frame(name:string,sequence:number) {
      this.emit({type:'audio.segment',generation_id:name,sequence});
      this.onmessage({data:new ArrayBuffer(42)});
    }
  }
  const sources:{onended:() => void;stop:ReturnType<typeof vi.fn>}[] = [];
  const close = vi.fn(async () => {});
  class TestAudio {
    close = close;
    resume = async () => {};
    currentTime = 0;
    decodeAudioData = async () => ({duration:1,sampleRate:24_000,getChannelData:() => new Float32Array(32)});
    createBufferSource() {
      const source = {connect:vi.fn(),start:vi.fn(),disconnect:vi.fn(),stop:vi.fn(),onended:() => {}};
      sources.push(source);
      return source;
    }
  }
  vi.stubGlobal('AudioContext',TestAudio);
  vi.stubGlobal('WebSocket',AudioSocket);
  const {begin,byPath} = mount();
  begin('realtime_character_tts');
  await screen.findByText('ミュート');
  expect(byPath('/call1/webrtc')).toHaveLength(1);
  const socket = AudioSocket.instance;
  expect(socket.url).toBe('ws://' + location.host + '/at/api/voice-sessions/call1/audio');
  socket.emit({type:'audio.generation', generation_id:'old'});
  socket.frame('old',0);
  await waitFor(() => expect(sources).toHaveLength(1));
  socket.emit({type:'audio.clear',generation_id:'old'});
  socket.emit({type:'audio.generation',generation_id:'new'});
  socket.frame('old',1);
  socket.frame('new',1);
  socket.frame('new',1);
  await waitFor(() => expect(sources).toHaveLength(2));
  expect(sources[0]!.stop).toHaveBeenCalledOnce();
  sources[0]!.onended();
  expect(socket.send).not.toHaveBeenCalled();
  sources[1]!.onended();
  await waitFor(() => expect(socket.send).toHaveBeenCalledOnce());
  expect(JSON.parse(String(socket.send.mock.calls[0]![0]))).toEqual({type:'audio.ack',generation_id:'new',sequence:1});
  click('応答を中断');
  expect(byPath('/call1/interrupt')).toHaveLength(1);
  expect(Peer.all[0]?.channel.send).not.toHaveBeenCalled();
  click('通話を終了');
  await screen.findByText('再接続');
  expect(byPath('/call1').map(([,init]) => init.method)).toContain('DELETE');
  expect(socket.close).toHaveBeenCalledOnce();
  expect(close).toHaveBeenCalledOnce();
});

test('交互通話では確定した同じ会話の返答だけを読み上げ、録り直しと終了で音声を破棄する', async () => {
  let started = 0;
  class Recorder {
    static isTypeSupported(type:string) { return type === 'audio/webm'; }
    state = 'inactive';
    ondataavailable = (_event:{data:Blob}) => {};
    onstop = () => {};
    start() { this.state = 'recording'; started++; }
    stop() {
      this.state = 'inactive';
      this.ondataavailable({data:new Blob(['fake'])});
      this.onstop();
    }
  }
  class Player extends EventTarget {
    onended = () => {};
    play() { queueMicrotask(() => this.onended()); return Promise.resolve(); }
    pause = vi.fn();
  }
  vi.stubGlobal('MediaRecorder', Recorder);
  vi.stubGlobal('Audio',Player);
  const revoke = vi.fn();
  vi.stubGlobal('URL',class extends URL {
    static override createObjectURL = () => 'blob:test';
    static override revokeObjectURL = revoke;
  });
  const {begin,byPath,setAssistant,track,host} = mount((url,init) => {
    if (url.endsWith('/pipeline/transcriptions')) return Response.json({text:'予定を確認'});
    if (url.endsWith('/dispatch')) return Response.json({
      success:true,queued:true,session_id:'chat1',agent_run_id:'turn-a',
      client_message_id:JSON.parse(String(init.body)).client_message_id,
    });
    if (url.endsWith('/pipeline/speech')) return Response.json({audio_base64:'YWJj'});
  });
  begin('pipeline');
  await screen.findByText('録音を送る');
  expect(started).toBe(1);
  click('録り直す');
  await waitFor(() => expect(started).toBe(2));
  expect(byPath('/transcriptions')).toHaveLength(0);
  click('録音を送る');
  await waitFor(() => expect(host.refreshHistory).toHaveBeenCalled());
  expect(byPath('/call1/pipeline/transcriptions')).toHaveLength(1);
  expect(JSON.parse(String(byPath('/chat1/dispatch')[0]![1].body))).toMatchObject({
    message:'予定を確認',project_id:'work',include_project_context:false,
  });
  const result = {id:'reply',session_id:'chat1',role:'assistant',content:'午後は空いています'};
  setAssistant({...result,metadata:{agent_run_id:'turn-b'}});
  flush();
  expect(byPath('/speech')).toHaveLength(0);
  setAssistant({...result,metadata:{agent_run_id:'turn-a'}});
  flush();
  await waitFor(() => expect(started).toBe(3));
  expect(revoke).toHaveBeenCalledWith('blob:test');
  expect(byPath('/call1/pipeline/speech')).toHaveLength(1);
  click('通話を終了');
  await screen.findByText('再接続');
  expect(track.stop).toHaveBeenCalledOnce();
  expect(byPath('/transcriptions')).toHaveLength(1);
});

test('通話中の認証失効を状態照会で検出して自動再接続を行わない', async () => {
  const {begin,track,byPath} = mount((url,init) =>
    url.endsWith('/call1') && !init.method ? Response.json({detail:'internal'},{status:403}) : undefined);
  begin();
  await screen.findByText('ミュート');
  expect(await screen.findByRole('alert',{}, { timeout: 4000 })).toHaveTextContent('権限');
  expect(track.stop).toHaveBeenCalledOnce();
  expect(byPath(liveRoot)).toHaveLength(1);
  expect(byPath('/sdp')).toHaveLength(1);
});
