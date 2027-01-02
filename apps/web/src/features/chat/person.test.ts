import { expect, test } from 'vitest';
import { author, groupedAuthor, resolvePerson } from './person';
import type { ChatMessage } from './conversation';

const row = (at:string, sender_id = 'one'): ChatMessage => ({
  id:at, session_id:'s', content:'message', role:'user', created_at:at, sender_id,
});
test('group author uses identity, not display name, and never treats an AI retry as the human', () => {
  const people = [{id:'one',name:'同名'}, {id:'two',name:'同名'}, {id:'agent',name:'AI'}];
  expect(author(people,row('2027-01-01T10:00:00Z')).id).toBe('one');
  expect(author(people,{...row('2027-01-01T10:00:00Z'),role:'assistant',sender_type:null}, {id:'s',character_name:'',agent_id:'agent'}).id).toBe('agent');
  expect(resolvePerson(people,'two','old').name).toBe('同名');
  expect(groupedAuthor(row('2027-01-01T10:00:00Z'),row('2027-01-01T10:06:59Z'),'one','one')).toBe(true);
  expect(groupedAuthor(row('2027-01-01T10:00:00Z'),row('2027-01-01T10:07:00Z'),'one','one')).toBe(false);
  expect(groupedAuthor(row('2027-01-01T10:00:00Z'),row('2027-01-01T10:01:00Z','two'),'one','two')).toBe(false);
  const local = (h:number,m:number) => new Date(2027,0,1,h,m).toISOString();
  expect(groupedAuthor(row(local(23,59)),row(local(24,1)),'one','one')).toBe(false);
});
