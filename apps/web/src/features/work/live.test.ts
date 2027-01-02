import { test, expect, vi } from 'vitest';
import { listen } from './live';
import { createWork } from './store';
import { createFake } from './fake';

test('複数の会話で受けた同じ断片は一度だけ渡し、再接続で読み直す',async()=>{
  vi.useFakeTimers();
  const controller=new AbortController();
  const work=createWork('user',createFake().api);
  const apply=vi.spyOn(work,'apply');
  const refresh=vi.spyOn(work,'reconnect').mockResolvedValue();
  const fetch=vi.spyOn(window,'fetch');
  const join=()=>{
    const socket=new EventTarget();
    window.dispatchEvent(new CustomEvent('aoitalk-session-socket',{detail:socket}));
    socket.dispatchEvent(new Event('open'));
    return socket;
  };
  try {
    listen(work,controller.signal);
    const first=join(),second=join();
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetch).not.toHaveBeenCalled();
    const data=JSON.stringify({type:'chat.stream',chat_id:'voice',run_id:'1',delta:'続き'});
    for (const socket of [first,second]) socket.dispatchEvent(new MessageEvent('message',{data}));
    expect(apply).toHaveBeenCalledTimes(1);
    first.dispatchEvent(new Event('close'));
    expect(refresh).toHaveBeenCalledTimes(2);
    second.dispatchEvent(new MessageEvent('message',{data}));
    expect(apply).toHaveBeenCalledTimes(2);
    controller.abort();
    second.dispatchEvent(new MessageEvent('message',{data}));
    expect(apply).toHaveBeenCalledTimes(2);
  } finally {
    controller.abort();work.dispose();vi.restoreAllMocks();vi.useRealTimers();
  }
});