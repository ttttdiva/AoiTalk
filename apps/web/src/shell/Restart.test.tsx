import { render, screen, waitFor } from '@solidjs/testing-library';
import { afterEach, expect, test, vi } from 'vitest';
import Restart from './Restart';

afterEach(() => { vi.unstubAllGlobals(); });

test.each([
  ['other','admin',true], ['actor','user',true], ['actor','admin',false],
] as const)('別人・一般ユーザー・未認証では要求しない %s %s %s', async (id, role, authenticated) => {
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({authenticated,user:{id,role}}));
  vi.stubGlobal('fetch',caller);
  const close = vi.fn();
  render(() => <Restart actor="actor" close={close}/>);
  await waitFor(() => expect(close).toHaveBeenCalledOnce());
  expect(caller.mock.calls.some(([,init]) => init?.method === 'POST')).toBe(false);
});

test('合成サーバーの起動世代が同じ時は接続復帰だけで再起動成功とせず、要求を再送しない', async () => {
  const caller = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({authenticated:true,user:{id:'actor',role:'admin'}}))
    .mockResolvedValueOnce(Response.json({status:'ok',boot_id:'original'}))
    .mockRejectedValueOnce(new TypeError('connection closed'))
    .mockResolvedValueOnce(Response.json({status:'ok',boot_id:'original'}));
  vi.stubGlobal('fetch',caller);
  render(() => <Restart actor="actor" close={() => {}}/>);
  await waitFor(() => expect(caller).toHaveBeenCalledTimes(4));
  expect(screen.getByRole('status')).toHaveTextContent('起動完了を確認しています');
  expect(caller.mock.calls.filter(([,init]) => init?.method === 'POST')).toHaveLength(1);
});

test('事前確認と状態確認が失敗しても再起動を要求し、実行中の409は完了まで追跡する', async () => {
  const caller = vi.fn<typeof fetch>().mockRejectedValueOnce(new TypeError('hung'))
    .mockResolvedValueOnce(Response.json({status:'degraded'},{status:503}))
    .mockResolvedValueOnce(Response.json({success:false,error:'restart_pending'},{status:409}))
    .mockResolvedValueOnce(Response.json({status:'ok',boot_id:'first-seen'}));
  vi.stubGlobal('fetch',caller);
  render(() => <Restart actor="actor" close={() => {}}/>);
  await waitFor(() => expect(caller).toHaveBeenCalledTimes(4));
  // Without an earlier boot_id or an outage, the first answer is not taken as the new boot.
  expect(screen.getByRole('status')).toHaveTextContent('起動完了を確認しています');
  expect(caller.mock.calls.filter(([,init]) => init?.method === 'POST')).toHaveLength(1);
});
