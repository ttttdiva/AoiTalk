import { fireEvent, render, screen, within } from '@solidjs/testing-library';
import { createSignal, flush } from 'solid-js';
import { expect, test, vi } from 'vitest';
import { Reactions } from './Reactions';
import type { Person } from './person';

test('リアクションした人の見た目を共通人物から解決し、既存チップのフォーカスで表示する', () => {
  const [people, setPeople] = createSignal<Person[]>([
    {id:'a',name:'春',avatar_url:'/api/conversations/room/people/a/avatar?v=1',name_color:'#123abc',name_font:'mono'},
  ]);
  const update = vi.fn();
  render(() => <Reactions session="room" post="one" actor="self" name="投稿者"
    people={people()} value={[{emoji:'👍',users:[{id:'a',name:'旧名'},{id:'b',name:'夏'}]}]}
    update={update} error={vi.fn()}><p>本文</p></Reactions>);
  flush();
  const chip = screen.getByRole('button',{name:'👍 2人、春、夏'});
  expect(screen.queryByRole('tooltip')).toBeNull();
  fireEvent.focus(chip);
  flush();
  const tip = screen.getByRole('tooltip');
  expect(chip).toHaveAttribute('aria-describedby',tip.id);
  expect(within(tip).getByTitle('春').querySelector('img')?.getAttribute('src')).toContain('/people/a/avatar?v=1');
  const name = within(tip).getByText('春');
  expect(name.style.getPropertyValue('--person-color')).toBe('#123abc');
  expect(name.style.fontFamily).toContain('monospace');
  expect(within(tip).getByTitle('夏')).toHaveTextContent('夏');
  setPeople([{id:'a',name:'更新済み',name_color:'#abcdef',name_font:'mincho'}]);
  flush();
  expect(within(tip).getByText('更新済み').style.getPropertyValue('--person-color')).toBe('#abcdef');
  fireEvent.keyDown(chip,{key:'Escape'});
  flush();
  expect(screen.queryByRole('tooltip')).toBeNull();
  expect(update).not.toHaveBeenCalled();
});
