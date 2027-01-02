import { render } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, beforeEach, describe, expect, onTestFinished, test, vi } from 'vitest';
import { commandFragment, commandSuggestions, dateHint, parseCommands, titleCommands } from './commands';
import type { Workspace } from './model';
import { createTaskCompletion } from './TaskCompletion';

const ctx: Workspace = {
  route: {section:'tasks'}, projects: [], online:true, navigate:vi.fn(),
  registerGuard: () => () => {}, refreshProjects:vi.fn(),
};
const emptyTask = {project_id:'p', start_at:null, end_at:null, all_day:false};
const parse = (value:string) => parseCommands(value,emptyTask,ctx,[]).changes;

function editor(value:string) {
  const field=document.createElement('input');
  document.body.append(field);
  onTestFinished(()=>field.remove());
  field.focus();
  let completion!:ReturnType<typeof createTaskCompletion>;
  render(() => {
    completion=createTaskCompletion({ctx:()=>ctx,project:()=> 'p',selected:()=>[]});
    return completion.menu();
  });
  field.oninput=()=>completion.input(field);
  field.onkeydown=e=>{completion.key(e);};
  field.value=value;
  field.dispatchEvent(new Event('input',{bubbles:true}));
  flush();
  function key(key:string,init:KeyboardEventInit={}) {
    const e=new KeyboardEvent('keydown',{key,bubbles:true,cancelable:true,...init});
    field.dispatchEvent(e);
    flush();
    return e.defaultPrevented;
  }
  return {field,key};
}

describe('旧Webのスラッシュコマンド入力と確定値',()=>{
  beforeEach(()=>{vi.setSystemTime(new Date(2026,11,15,12));});
  afterEach(()=>{
    vi.useRealTimers();
  });

  test('タイトル末尾の /d は1文字で期限候補になり、Tabの後も同じ入力欄で値を続けられる',()=>{
    const {field,key}=editor('確認 /d');
    expect(key('Tab')).toBe(true);
    expect(field.value).toBe('確認 /due ');
    expect(field).toHaveFocus();
    expect(()=>parse('/d')).toThrow();
  });

  test.each([
    ['/d f','/due Friday ','2026/12/18'],
    ['確認 /d F','確認 /due Friday ','2026/12/18'],
    ['確認 /sd m','確認 /start Monday ','2026/12/21'],
    ['確認 /s w','確認 /start Wednesday ','2026/12/16'],
    ['確認 /sd today /d f','確認 /sd today /due Friday ','2026/12/18'],
  ])('%s は1文字からプレビューし、Tabでは最後のコマンドだけを補完する',(value,completed,day)=>{
    const fragment=commandFragment(value)!;
    expect(dateHint(fragment)?.display).toBe(day);
    const {field,key}=editor(value);
    expect(key('Tab')).toBe(true);
    expect(field.value).toBe(completed);
    expect(field).toHaveFocus();
    expect(parse(titleCommands(field.value)!.commands)).toEqual(parse(titleCommands(value)!.commands));
  });

  test('Tabなしの /d f もEnterにより期限を確定できる',()=>{
    const {field,key}=editor('確認 /d f');
    expect(key('Enter')).toBe(false);
    const suffix=titleCommands(field.value)!;
    expect(suffix.title).toBe('確認');
    expect(parse(suffix.commands)).toEqual({end_at:'2026-12-18',all_day:true});
    expect(parse('/d f')).toEqual({end_at:'2026-12-18',all_day:true});
  });

  test('複数コマンドの開始・期限・優先度を保持し、時刻を終日に変えない',()=>{
    const suffix=titleCommands('進行 確認 /sd w /d f 09:30 /priority h')!;
    expect(suffix.title).toBe('進行 確認');
    expect(parse(suffix.commands)).toEqual({
      start_at:'2026-12-16',end_at:'2026-12-18T09:30',priority:'high',all_day:false,
    });
  });

  test('曖昧な /sd t は候補を表示し、日付を勝手に確定しない',()=>{
    const fragment=commandFragment('確認 /sd t')!;
    const rows=commandSuggestions(fragment,ctx,[],[],[],true);
    expect(rows.map(row=>row.value)).toEqual(expect.arrayContaining(['Today','Tomorrow','Tuesday','Thursday']));
    expect(()=>parse('/sd t')).toThrow();
    const {field,key}=editor('確認 /sd t');
    expect(key('Enter')).toBe(true);
    expect(field.value).toBe('確認 /sd t');
    key('ArrowDown');
    key('Tab');
    expect(field.value.trim()).toBe('確認 /start Tomorrow');
  });

  test('変換中のTabと押し続けたTabで入力中の1文字を書き換えない',()=>{
    const {field,key}=editor('確認 /d f');
    for (const init of [{isComposing:true},{keyCode:229},{repeat:true}]) {
      key('Tab',init);
      expect(field.value).toBe('確認 /d f');
    }
    key('Tab');
    expect(field.value).toBe('確認 /due Friday ');
  });
});
