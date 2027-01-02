import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { afterEach, expect, test, vi } from 'vitest';

import Users from './Users';

afterEach(()=>vi.unstubAllGlobals());

test('一覧のその場で編集でき、表示だけではユーザーを変更しない',async()=>{
  const account={id:'other',username:'ann',display_name:'杏',role:'user',auth_source:'local',is_active:true};
  const fetcher=vi.fn<typeof fetch>().mockResolvedValue(Response.json({users:[account],total_count:1}));
  vi.stubGlobal('fetch',fetcher);
  const navigate=vi.fn();
  render(()=><Users screen={{route:{section:'settings',id:'users'},navigate,online:true,registerGuard:()=>()=>{}}}/>);
  expect(await screen.findByLabelText('annの表示名')).toHaveValue('杏');
  expect(screen.getByLabelText('annを有効にする')).toBeChecked();
  expect(navigate).not.toHaveBeenCalled();
  expect(fetcher.mock.calls.every(([,init])=>!init?.method || init.method==='GET')).toBe(true);
});

test('作成と無効化で先頭と次ページの取得位置を補正する',async()=>{
  const user={id:'admin',username:'admin',display_name:'管理者',role:'admin',auth_source:'local'};
  const first={...user,id:'first',username:'first',is_active:true,is_password_reset_required:false};
  const created={...first,id:'newId',username:'added'};
  const fetcher=vi.fn<typeof fetch>(async(url,init)=>{
    if (init?.method==='POST') return Response.json({success:true,user:created});
    if (init?.method==='PATCH') return Response.json({success:true,user:{...first,is_active:false}});
    return Response.json({users:[first],total_count:2});
  });
  vi.stubGlobal('fetch',fetcher);
  vi.spyOn(window,'confirm').mockReturnValue(true);
  render(()=><Users screen={{user,route:{section:'settings',id:'users'},navigate:vi.fn(),online:true,registerGuard:()=>()=>{}}}/>);
  const toggle=await screen.findByLabelText('firstを有効にする');
  fireEvent.submit(screen.getByLabelText('ユーザー名').closest('form')!);
  await screen.findByLabelText('addedの表示名');
  fireEvent.click(toggle);
  await waitFor(()=>expect(toggle).not.toBeInTheDocument());
  fireEvent.click(screen.getByText('次の50件を下に追加'));
  await waitFor(()=>expect(String(fetcher.mock.calls.at(-1)?.[0])).toContain('offset=1&'));
  vi.restoreAllMocks();
});
