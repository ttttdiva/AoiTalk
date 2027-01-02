import { expect, test } from 'vitest';
import { applyStep, stepLines, stepsFrom, stepTarget, took, type Step } from './steps';

test('道具の開始と終了を、読める行に積む', () => {
  let steps: Step[] = [];
  const at = (event: Record<string, unknown>, now: number) => { steps = applyStep(steps, event, now); };
  at({ type: 'tool_start', tool: 'web_search', operation_id: 'a', tool_args: { query: 'Anthropic 株価' } }, 1000);
  expect(stepLines(steps)).toMatchObject([{ label: 'Webで検索', target: 'Anthropic 株価', state: 'running' }]);
  at({ type: 'tool_end', tool: 'web_search', operation_id: 'a', success: true, count: 8 }, 4000);
  at({ type: 'tool_start', tool: 'WebFetch', operation_id: 'b', tool_args: '{"url":"https://www.example.com/a"}' }, 4100);
  at({ type: 'tool_end', tool: 'WebFetch', operation_id: 'b', success: true }, 5000);
  at({ type: 'tool_start', tool: 'mcp__site__web_fetch', operation_id: 'c', tool_args: { url: 'https://news.example.jp/b' } }, 5100);
  at({ type: 'tool_end', tool: 'unknown_thing', operation_id: 'd', success: false, duration_ms: 500 }, 6000);
  expect(stepLines(steps)).toMatchObject([
    { label: 'Webで検索', count: 8, state: 'done', times: 1 },
    { label: 'ページを読む', target: 'news.example.jp', times: 2, state: 'running' },
    { label: 'unknown_thing', state: 'failed' },
  ]);
});

test('途中から開いた人にも、同じ行を作る', () => {
  const steps = stepsFrom([{ id: 'x', tool: 'read_file', args: { path: 'C:\\a\\memo.md' }, started_at: '2027-01-01T00:00:00Z',
    ended_at: '2027-01-01T00:00:03Z', ok: true, count: null }], 0);
  expect(stepLines(steps)).toMatchObject([{ label: 'ファイルを読む', target: 'memo.md', state: 'done' }]);
  expect(stepTarget({ limit: 3 })).toBe('');
  expect([took(900), took(42_000), took(65_000)]).toEqual(['0秒', '42秒', '1分05秒']);
});
