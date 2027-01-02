import { fireEvent, render, screen } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { expect, test } from 'vitest';
import { noTools, validTools, VelliumTools, type CharacterTools } from './VelliumTools';

function mount(initial:CharacterTools|undefined) {
  const [tools,setTools] = createSignal(initial);
  const changes:CharacterTools[] = [];
  render(() => <VelliumTools tools={tools()} change={next=>{changes.push(next); setTools(next);}}/>);
  return {changes, tools};
}

test('everything is off by default and only web search can be allowed', () => {
  const {changes} = mount(undefined);
  const search = screen.getByRole('checkbox', {name:/Web 検索/});
  expect((search as HTMLInputElement).checked).toBe(false);
  expect(screen.queryByLabelText(/1日の依頼の上限/)).toBeNull();
  fireEvent.click(search);
  flush();
  expect(changes.at(-1)).toEqual({...noTools, allowed:['web_search']});
  fireEvent.click(search);
  flush();
  expect(changes.at(-1)?.allowed).toEqual([]);
});

test('delegation limits are edited in minutes and validated before saving', () => {
  const {changes, tools} = mount({...noTools, delegation:true});
  expect(screen.getByText('依頼停止中')).toBeTruthy();
  fireEvent.input(screen.getByLabelText(/1日の依頼の上限/), {target:{value:'3'}});
  flush();
  fireEvent.input(screen.getByLabelText(/次の依頼までの間隔/), {target:{value:'30'}});
  flush();
  fireEvent.input(screen.getByLabelText(/1日のトークン予算/), {target:{value:'60000'}});
  flush();
  expect(changes.at(-1)).toEqual({allowed:[],delegation:true,delegation_limit:3,min_interval_secs:1800,delegation_budget:60000});
  expect(validTools(tools())).toBe(true);
  expect(screen.queryByText('依頼停止中')).toBeNull();
  fireEvent.input(screen.getByLabelText(/1日の依頼の上限/), {target:{value:'21'}});
  flush();
  expect(validTools(tools())).toBe(false);
  expect(screen.getByRole('alert').textContent).toContain('上限は0〜20件');
});
