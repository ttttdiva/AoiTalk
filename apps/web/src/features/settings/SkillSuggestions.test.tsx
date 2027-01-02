import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import SkillSuggestions, { scanResult, type Detection, type Proposal } from './SkillSuggestions';
import type { ScreenProps } from '../../platform';

const view = (): ScreenProps => ({
  route:{section:'settings',id:'skills'},
  navigate:vi.fn(),
  registerGuard:() => () => {},
  online:true,
});
const detection: Detection = {
  enabled:true,window_days:30,min_conversations:3,reject_cooldown_days:90,
  last_scan_at:'2026-12-24T01:00:00Z',last_status:'ok',running:false,
  last_summary:{messages:12,repeated_tasks:1,created:1,excluded_conversations:2},
};
const proposal: Proposal = {
  id:'p1',status:'pending',target_name:'weekly-report',
  proposed_content:{name:'weekly-report',description:'週報を作る',prompt_template:'週報にする\n{input}',aliases:['週報'],tags:['frequent-request']},
  provenance:{title:'週次報告の作成',conversation_count:3,examples:['今週のメモをまとめて']},
};

function server(replies:Record<string,unknown>) {
  const caller = vi.fn<typeof fetch>(async (input,init) => {
    const key = (init?.method ?? 'GET') + ' ' + String(input).split('?')[0];
    const reply = replies[key];
    if (reply === undefined) return Response.json({detail:'not found'},{status:404});
    return reply instanceof Response ? reply : Response.json(reply);
  });
  vi.stubGlobal('fetch',caller);
  return caller;
}
const sent = (caller:ReturnType<typeof server>) => caller.mock.calls.map(([url,init]) => (init?.method ?? 'GET') + ' ' + url);
const base = {
  'GET /api/skills/suggestions':{status:detection},
  'GET /api/skills/proposals':{proposals:[proposal]},
};
afterEach(() => vi.unstubAllGlobals());

test('承認待ちの内容をその場で直すと自動保存し、承認は保存の後に送る',async () => {
  const saved = {...proposal,proposed_content:{...proposal.proposed_content,aliases:['週次'],description:'週報を作る'}};
  const caller = server({...base,
    'PUT /api/skills/proposals/p1':{proposal:saved},
    'POST /api/skills/proposals/p1/apply':{proposal:{...saved,status:'applied'}},
  });
  render(() => <SkillSuggestions screen={view()} />);
  const alias = await screen.findByDisplayValue('週報');
  expect(screen.getByRole('heading',{name:'週次報告の作成'})).toBeInTheDocument();
  expect(screen.getByText('今週のメモをまとめて')).toBeInTheDocument();
  fireEvent.input(alias,{target:{value:'/週次'}});
  fireEvent.blur(alias);
  flush();
  fireEvent.click(screen.getByRole('button',{name:'承認して使う'}));
  await screen.findByRole('button',{name:'巻き戻す'});
  const calls = sent(caller);
  expect(calls.indexOf('PUT /api/skills/proposals/p1')).toBeLessThan(calls.indexOf('POST /api/skills/proposals/p1/apply'));
  expect(calls.filter(call => call.startsWith('PUT '))).toHaveLength(1);
  const request = caller.mock.calls.find(([,init]) => init?.method === 'PUT')![1]!;
  // 画面で直していない項目も落とさずに送り、出どころは書き足さない。
  expect(JSON.parse(String(request.body))).toEqual({proposed_content:{
    name:'weekly-report',description:'週報を作る',prompt_template:'週報にする\n{input}',aliases:['週次'],tags:['frequent-request'],
  }});
  expect(screen.getByText('/週次')).toBeInTheDocument();
  expect(screen.getByRole('heading',{name:'承認待ち（0件）'})).toBeInTheDocument();
});

test('保存に失敗した内容のままでは承認しない',async () => {
  const caller = server({...base,
    'PUT /api/skills/proposals/p1':Response.json({detail:'Skill name or alias is already used by a shared Skill'},{status:409}),
  });
  render(() => <SkillSuggestions screen={view()} />);
  const alias = await screen.findByDisplayValue('週報');
  fireEvent.input(alias,{target:{value:'help'}});
  fireEvent.click(screen.getByRole('button',{name:'承認して使う'}));
  expect(await screen.findByRole('alert')).toHaveTextContent('同じ呼び出し名');
  expect(sent(caller).some(call => call.endsWith('/apply'))).toBe(false);
  expect(alias).toHaveValue('help');
});

test('却下した提案は過去の提案へ移り、検知の切替は失敗すると元に戻る',async () => {
  server({...base,
    'POST /api/skills/proposals/p1/reject':{proposal:{...proposal,status:'rejected'}},
    'PUT /api/skills/suggestions/settings':Response.json({detail:'検知の設定を保存できません'},{status:500}),
  });
  render(() => <SkillSuggestions screen={view()} />);
  fireEvent.click(await screen.findByRole('button',{name:'却下'}));
  expect(await screen.findByText('過去の提案（1件）')).toBeInTheDocument();
  const box = screen.getByRole('switch');
  fireEvent.click(box);
  expect(await screen.findByRole('alert')).toHaveTextContent('検知の設定を保存できません');
  await waitFor(() => expect(box).toHaveAttribute('aria-checked','true'));
});

test('巻き戻すと状態が applied のままでも過去の提案へ移る',async () => {
  const applied = {...proposal,status:'applied'};
  server({...base,
    'GET /api/skills/proposals':{proposals:[applied]},
    'POST /api/skills/proposals/p1/rollback':{proposal:{...applied,rolled_back_at:'2026-12-24T02:00:00'}},
  });
  vi.spyOn(window,'confirm').mockReturnValue(true);
  render(() => <SkillSuggestions screen={view()} />);
  fireEvent.click(await screen.findByRole('button',{name:'巻き戻す'}));
  expect(await screen.findByText('過去の提案（1件）')).toBeInTheDocument();
  expect(screen.getByRole('heading',{name:'使えるスキル（0件）'})).toBeInTheDocument();
});

test('確認の結果は件数と、下書きできなかった理由を日本語で示す',() => {
  expect(scanResult(detection)).toContain('依頼12件を確認し、新しい提案は1件です、マスキング対象の会話2件は使っていません');
  expect(scanResult({...detection,last_status:'local_llm_route_not_local'})).toContain('何も送らずに終えました');
  expect(scanResult({...detection,last_scan_at:null})).toBe('まだ確認していません。');
});
