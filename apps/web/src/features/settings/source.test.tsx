import {render,waitFor} from '@solidjs/testing-library';
import {flush} from 'solid-js';
import {afterEach,expect,test,vi} from 'vitest';
import {ApiError} from '../../platform';
import {createAutosave} from './autosave';
import {createSources} from './source';

afterEach(()=>{vi.unstubAllGlobals();vi.useRealTimers();});

test('同じ取得は共有し、最大4本、更新中も表示を維持',async()=>{
  const releases:(()=>void)[]=[];
  const fetch=vi.fn(()=>new Promise<Response>(resolve=>releases.push(()=>resolve(Response.json({value:1})))));
  vi.stubGlobal('fetch',fetch);
  const sources=createSources();
  const first=sources.get('/api/a');
  expect(sources.get('/api/a')).toBe(first);
  for (let i=0;i<4;i++) sources.get('/api/'+i);
  await Promise.resolve();
  expect(fetch).toHaveBeenCalledTimes(4);
  releases[0]!();
  await waitFor(()=>expect(first.data()).toEqual({value:1}));
  expect(fetch).toHaveBeenCalledTimes(5);
  first.refresh();
  flush();
  expect(first.data()).toEqual({value:1});
  sources.dispose();
});

test('変換中は待機し、連続保存を直列化して409で停止',async()=>{
  vi.useFakeTimers();
  let release!:()=>void;
  const write=vi.fn().mockImplementationOnce(()=>new Promise<void>(resolve=>{release=resolve;}))
    .mockRejectedValue(new ApiError(409,'競合'));
  let save!:ReturnType<typeof createAutosave>;
  render(()=>{save=createAutosave(write);return <div/>;});
  save.onCompositionStart();
  save.change();
  await vi.advanceTimersByTimeAsync(700);
  expect(write).not.toHaveBeenCalled();
  save.onCompositionEnd();
  await vi.advanceTimersByTimeAsync(600);
  save.change(true);
  save.change(true);
  expect(write).toHaveBeenCalledTimes(1);
  release();
  await save.flush();
  flush();
  expect(save.blocked()).toBe(true);
  save.retry();
  expect(write).toHaveBeenCalledTimes(2);
});

test('一時的な保存失敗（503）はブロックせず裏で自動再試行し、成功でエラーと保留を解消する',async()=>{
  vi.useFakeTimers();
  const write=vi.fn()
    .mockRejectedValueOnce(new ApiError(503,'一時障害'))
    .mockResolvedValueOnce(undefined);
  let save!:ReturnType<typeof createAutosave>;
  render(()=>{save=createAutosave(write);return <div/>;});
  save.change(true);
  await Promise.resolve();
  await Promise.resolve();
  flush();
  expect(save.blocked()).toBe(false);
  expect(save.state()).toBe('再試行中');
  expect(save.error()).toContain('自動で再試行します');
  await vi.advanceTimersByTimeAsync(1600);
  await Promise.resolve();
  flush();
  expect(write).toHaveBeenCalledTimes(2);
  expect(save.error()).toBe('');
  expect(save.state()).toBe('✓');
  expect(save.pending()).toBe(false);
});
