import { test, expect } from 'vitest';
import { cases } from '../../../../../tests/fixtures/chat_rules.json';
import { readers } from './rules';

test.each(cases)('$name', row => {
  expect(readers(row.sender,row.text,row.members,row)).toEqual(row.reads);
});