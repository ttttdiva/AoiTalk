import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { afterEach, expect, test, vi } from 'vitest';
import { createSignal } from 'solid-js';
import { HeaderStatus } from './HeaderStatus';

function Status(props:Pick<Parameters<typeof HeaderStatus>[0],'admin'|'online'|'capabilities'|'onRestart'>) {
  const [open,setOpen]=createSignal(false);
  const [up,setUp]=createSignal<boolean>();
  let anchor!:HTMLButtonElement;
  return <><button ref={anchor} data-health={up()?'up':'down'} onClick={()=>setOpen(true)}
    aria-label={'サーバーの状態、'+(up()===undefined?'確認中':up()?'正常':'応答なし')}/>
    <HeaderStatus {...props} anchor={anchor} open={open()} close={()=>setOpen(false)} connection={setUp}/></>;
}

afterEach(()=>vi.unstubAllGlobals());

const capabilities = {profile:'personal', features:{voice_input:true,tts_output:true}};
test.each([true,false])('APIの応答と管理権限に従ってマイクの変更を制御する admin=%s',async admin=>{
  const changes:unknown[] = [];
  const fetchMock = vi.fn<typeof fetch>(async(url,init)=>{
    if (String(url).endsWith('/api/health')) return Response.json({status:'ok'});
    if (String(url).endsWith('/api/voice_status')) return Response.json({ready:true,recording:true,rms:32768});
    if (init?.method==='PATCH') changes.push(JSON.parse(String(init.body)));
    return Response.json({features:{local_mic:changes.length>0,tts:true},application_features:capabilities.features,status:'updated'});
  });
  vi.stubGlobal('fetch',fetchMock);
  render(()=><Status capabilities={capabilities} online admin={admin}/>);
  const trigger = await screen.findByRole('button',{name:/サーバーの状態、正常/});
  expect(trigger).toHaveTextContent(/^$/);
  expect(fetchMock).toHaveBeenCalledOnce();
  fireEvent.click(trigger);
  const mic = await screen.findByRole('button',{name:'ローカルマイク'});
  await waitFor(()=>expect(mic).toHaveAttribute('aria-pressed','false'));
  expect(await screen.findByText('録音中')).toBeVisible();
  expect(screen.getByLabelText('マイク入力レベル')).toHaveAttribute('aria-valuenow','1');
  expect(screen.getByRole('button',{name:/TTS/})).toHaveAttribute('aria-pressed','true');
  if (admin) {
    fireEvent.click(mic);
    await waitFor(()=>expect(mic).toHaveAttribute('aria-pressed','true'));
    expect(changes).toEqual([{feature:'local_mic',enabled:true}]);
  } else {
    expect(mic).toBeDisabled();
    expect(changes).toEqual([]);
  }
});

test('ブラウザーがオンラインでもAPI異常時には緑色の接続表示をしない',async()=>{
  vi.stubGlobal('fetch',vi.fn(async()=>Response.json({status:'degraded'},{status:503})));
  render(()=><Status capabilities={capabilities} online admin/>);
  const trigger = await screen.findByRole('button',{name:/サーバーの状態、応答なし/});
  expect(trigger).toHaveAttribute('data-health','down');
  fireEvent.click(trigger);
  expect(screen.queryByRole('button',{name:'ローカルマイク'})).toBeNull();
});

test.each([true,false])('サーバー管理に限り再起動操作を提示する admin=%s',async admin=>{
  const onRestart=vi.fn();
  const caller=vi.fn<typeof fetch>(async url=>String(url)==='/api/health' ? Response.json({status:'ok'}) :
    Response.json({features:{},application_features:{}}));
  vi.stubGlobal('fetch',caller);
  render(()=><Status capabilities={{profile:'personal',features:{}}} online admin={admin} onRestart={onRestart}/>);
  fireEvent.click(await screen.findByRole('button',{name:/サーバーの状態、正常/}));
  if(admin){
    const restart=await screen.findByRole('button',{name:'サーバーを再起動'});
    await waitFor(()=>expect(restart).toBeEnabled());
    expect(screen.queryByRole('switch')).toBeNull();
    expect(restart).toHaveAttribute('aria-keyshortcuts','Alt+Shift+R');
    expect(caller.mock.calls.some(([url])=>String(url).includes('/api/users/me/settings'))).toBe(false);
    fireEvent.click(restart);expect(onRestart).toHaveBeenCalledOnce();
  }else{
    expect(screen.queryByRole('region',{name:'サーバー管理'})).toBeNull();
    expect(screen.queryByRole('button',{name:'ローカルLLMを停止'})).toBeNull();
    expect(onRestart).not.toHaveBeenCalled();
  }
  expect(caller.mock.calls.some(([url])=>String(url).includes('/api/admin/restart'))).toBe(false);
});

test('ローカルLLM停止は確認なしの1クリックで全停止し結果を表示する',async()=>{
  const calls:unknown[] = [];
  const confirm=vi.fn(()=>true);
  vi.stubGlobal('confirm',confirm);
  const caller=vi.fn<typeof fetch>(async(url,init)=>{
    if (String(url)==='/api/health') return Response.json({status:'ok'});
    if (String(url)==='/api/llm/local-runtime/stop') {
      calls.push(JSON.parse(String(init?.body)));
      return Response.json({stopped:1,already_stopped:false,configured:true,
        configured_model:'edama',runtimes:[{runtime:'llama_cpp',model:'edama'}]});
    }
    return Response.json({features:{},application_features:{}});
  });
  vi.stubGlobal('fetch',caller);
  render(()=><Status capabilities={{profile:'personal',features:{}}} online admin onRestart={vi.fn()}/>);
  fireEvent.click(await screen.findByRole('button',{name:/サーバーの状態、正常/}));
  const stop=await screen.findByRole('button',{name:'ローカルLLMを停止'});
  await waitFor(()=>expect(stop).toBeEnabled());
  fireEvent.click(stop);
  expect(await screen.findByText(/ローカルLLMを停止しました（edama）。/)).toBeVisible();
  expect(screen.getByText(/メインモデル\s+edama/)).toBeVisible();
  expect(calls).toEqual([{confirm:true}]);
  // 確認ポップアップは廃止されている。
  expect(confirm).not.toHaveBeenCalled();
});

test('実行中のローカルLLMが無ければその旨を明確に表示する',async()=>{
  const caller=vi.fn<typeof fetch>(async(url,init)=>{
    if (String(url)==='/api/health') return Response.json({status:'ok'});
    if (String(url)==='/api/llm/local-runtime/stop')
      return Response.json({stopped:0,already_stopped:true,configured:false,runtimes:[]});
    return Response.json({features:{},application_features:{}});
  });
  vi.stubGlobal('fetch',caller);
  render(()=><Status capabilities={{profile:'personal',features:{}}} online admin onRestart={vi.fn()}/>);
  fireEvent.click(await screen.findByRole('button',{name:/サーバーの状態、正常/}));
  const stop=await screen.findByRole('button',{name:'ローカルLLMを停止'});
  await waitFor(()=>expect(stop).toBeEnabled());
  fireEvent.click(stop);
  expect(await screen.findByText('起動中のローカルLLMはありませんでした。')).toBeVisible();
});

test('生成中で停止できない場合は失敗として別の状態を表示する',async()=>{
  const caller=vi.fn<typeof fetch>(async(url,init)=>{
    if (String(url)==='/api/health') return Response.json({status:'ok'});
    if (String(url)==='/api/llm/local-runtime/stop')
      return Response.json({stopped:0,already_stopped:false,configured:false,runtimes:[],
        busy:[{runtime:'basalt',model:'glimmer'}]});
    return Response.json({features:{},application_features:{}});
  });
  vi.stubGlobal('fetch',caller);
  render(()=><Status capabilities={{profile:'personal',features:{}}} online admin onRestart={vi.fn()}/>);
  fireEvent.click(await screen.findByRole('button',{name:/サーバーの状態、正常/}));
  const stop=await screen.findByRole('button',{name:'ローカルLLMを停止'});
  await waitFor(()=>expect(stop).toBeEnabled());
  fireEvent.click(stop);
  const alert=await screen.findByRole('alert');
  expect(alert).toHaveTextContent(/生成中のため停止できませんでした（glimmer）。/);
  // 停止完了でも既に無い場合でもないことを示す表示になっている。
  expect(screen.queryByText('起動中のローカルLLMはありませんでした。')).toBeNull();
  expect(screen.queryByText(/ローカルLLMを停止しました/)).toBeNull();
});

test('停止中はボタンが停止中の表示になり二重実行されない',async()=>{
  let release:((value:Response)=>void)|undefined;
  const caller=vi.fn<typeof fetch>(async(url,init)=>{
    if (String(url)==='/api/health') return Response.json({status:'ok'});
    if (String(url)==='/api/llm/local-runtime/stop')
      return new Promise<Response>(resolve=>{release=resolve;});
    return Response.json({features:{},application_features:{}});
  });
  vi.stubGlobal('fetch',caller);
  render(()=><Status capabilities={{profile:'personal',features:{}}} online admin onRestart={vi.fn()}/>);
  fireEvent.click(await screen.findByRole('button',{name:/サーバーの状態、正常/}));
  const stop=await screen.findByRole('button',{name:'ローカルLLMを停止'});
  await waitFor(()=>expect(stop).toBeEnabled());
  fireEvent.click(stop);
  const stopping=await screen.findByRole('button',{name:'ローカルLLMを停止中…'});
  expect(stopping).toBeDisabled();
  fireEvent.click(stopping);
  expect(caller.mock.calls.filter(([url])=>String(url).endsWith('/api/llm/local-runtime/stop'))).toHaveLength(1);
  release?.(Response.json({stopped:0,already_stopped:true,configured:false,runtimes:[]}));
  expect(await screen.findByText('起動中のローカルLLMはありませんでした。')).toBeVisible();
  expect(await screen.findByRole('button',{name:'ローカルLLMを停止'})).toBeEnabled();
});

test('API異常時でもサーバーの再起動ボタンは押せる',async()=>{
  const onRestart=vi.fn();
  vi.stubGlobal('fetch',vi.fn(async()=>Response.json({status:'degraded'},{status:503})));
  render(()=><Status capabilities={capabilities} online admin onRestart={onRestart}/>);
  fireEvent.click(await screen.findByRole('button',{name:/サーバーの状態、応答なし/}));
  fireEvent.click(await screen.findByRole('button',{name:'サーバーを再起動'}));
  expect(onRestart).toHaveBeenCalledOnce();
});
