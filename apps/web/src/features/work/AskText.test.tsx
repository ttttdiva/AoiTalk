import { render, screen } from '@solidjs/testing-library';
import { expect, test } from 'vitest';
import { Question } from './Messages';
import { createFake } from './fake';
import { createWork } from './store';
import { nextStep, question, shorten, shortAbout } from './AskText';

test('質問の次の操作を示し、長い技術記録を展開できる',async()=>{
  const {api}=createFake();
  const work=createWork('qa',api);
  const about='QA login failed: 401 Unauthorized\n'+'at request (client.ts:10)\n'.repeat(20);
  const ask={...await api.ask('ask-sale'),kind:'text' as const,choices:[],url:null,folder:null,state:'open' as const,unavailable:false,
    question:'QAのログイン画面を確認して返事をください。',about,refs:[]};
  try {
    render(()=><Question work={work} ask={ask}/>);
    expect(screen.getByText(ask.question)).toBeVisible();
    expect(screen.getByText('返事を書く（開く先の指定なし）')).toBeVisible();
    const more=screen.getByText('詳しい内容').closest('details')!;
    expect(more.open).toBe(false);
    expect(more.querySelector('pre')!.textContent).toBe(about);
    expect(screen.getByLabelText('質問への返事')).toBeVisible();
  } finally {work.dispose();}
});

test('長い質問には全文を残し、許可範囲は省略せず、選択肢と不足するリンクを区別する',async()=>{
  const {api}=createFake();
  const long='確認に失敗しました。\n'+'log 401 '.repeat(60)+'\nQA のログイン情報を更新してください。';
  expect(shorten(long)).toEqual({lead:'確認に失敗しました。 … QA のログイン情報を更新してください。',folded:true});
  const ask={...await api.ask('ask-sale'),question:long,about:long,kind:'permission' as const,choices:[]};
  expect(question(ask)).toEqual({lead:long,folded:false});
  expect(shortAbout(ask)).toBe(long);
  expect(nextStep({...ask,kind:'login',url:null,folder:null})).toBe('返事をする（ログイン先の指定なし）');
  expect(nextStep({...ask,kind:'text',choices:[]},true)).toBe('チャットで質問を確認する');
});
