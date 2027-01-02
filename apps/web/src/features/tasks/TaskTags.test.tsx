import { fireEvent, render, screen, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import { Tasks } from './Tasks';
import type { Workspace } from './model';

async function openTag(canWrite = true) {
  const writes:RequestInit[] = [];
  const searches:string[] = [];
  const tag = {id:'tag',name:'配信',color:'#047857'};
  const row = {id:'task',title:'企画書',tags:[tag],project_id:'p',status:'todo',priority:'medium'};
  vi.stubGlobal('fetch',vi.fn<typeof fetch>(async (raw,init) => {
    const url = new URL(String(raw),location.origin);
    if (url.pathname === '/api/users/me/settings') return Response.json({settings:{}});
    if (url.pathname === '/api/spaces') return Response.json({spaces:[{id:'sp',name:'制作',can_write:canWrite}]});
    if (url.pathname === '/api/tasks') {
      searches.push(url.searchParams.get('search') || '');
      return Response.json([row]);
    }
    if (url.pathname === '/api/tags/tag') {
      writes.push(init ?? {});
      if (init?.method === 'DELETE') return new Response(null,{status:204});
      return Response.json({...tag,...JSON.parse(String(init?.body))});
    }
    return Response.json({detail:url.pathname},{status:500});
  }));
  const ctx:Workspace = {
    user:{id:'owner',username:'owner',display_name:'担当者',role:'user',auth_source:'local'},
    route:{section:'tasks'},online:true,navigate:vi.fn(),
    projects:[{id:'p',name:'計画',owner_id:'owner',space_id:'sp',is_completed:false}],
    refreshProjects:vi.fn(),registerGuard:() => () => {},
  };
  render(() => <Tasks ctx={ctx}/>);
  await screen.findByText('制作');
  fireEvent.click(await screen.findByRole('button',{name:'タグ「配信」の操作'}));
  const panel = await screen.findByRole('group',{name:'タグ「配信」'});
  const options = within(panel);
  const click = (name:string) => { fireEvent.click(options.getByRole('button',{name})); flush(); };
  return {ctx,options,click,writes,searches};
}

afterEach(() => vi.unstubAllGlobals());

test('タグの絞り込みは詳細を開かず一覧検索へ反映し、スペースの編集権限がなければ編集を出さない',async () => {
  const {ctx,options,click,writes,searches} = await openTag(false);
  expect(options.queryByLabelText('タグ名')).toBeNull();
  click('「配信」で絞り込む');
  await waitFor(() => expect(searches.at(-1)).toBe('配信'));
  expect(screen.getByLabelText('タスク・タグ・プロジェクトを検索')).toHaveValue('配信');
  expect(screen.queryByRole('group',{name:'タグ「配信」'})).toBeNull();
  expect(ctx.navigate).not.toHaveBeenCalled();
  expect(writes).toHaveLength(0);
});

test('タグ名と色を同時に変更すると対象タグだけを一度更新する',async () => {
  const {options,click,writes,searches} = await openTag();
  fireEvent.input(options.getByLabelText('タグ名'),{target:{value:'配信中'}});
  click('#2563EB');
  click('保存');
  await waitFor(() => expect(searches).toHaveLength(2));
  expect(writes).toHaveLength(1);
  expect(writes[0]?.method).toBe('PATCH');
  expect(JSON.parse(String(writes[0]?.body))).toEqual({name:'配信中',color:'#2563EB'});
});

test('タグの削除はスペース全体への影響を確認してから実行する',async () => {
  const {click,writes,options} = await openTag();
  click('タグ定義を削除');
  expect(options.getByText(/このスペースのすべてのタスク/)).toBeVisible();
  expect(writes).toHaveLength(0);
  click('削除する');
  await waitFor(() => expect(writes).toMatchObject([{method:'DELETE'}]));
});
