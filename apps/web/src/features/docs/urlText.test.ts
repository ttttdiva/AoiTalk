import { expect, test } from 'vitest';
import cases from '../../../../../tests/fixtures/url_text.json';
import { linkTarget, pastedUrl, trimUrl } from './urlText';

// サーバー側(tests/test_url_text.py)と同じ例で、URLの終わりが揃っていることを確かめる。
test.each(cases)('URLの終わり: $text',({text,urls})=>{
  const found:string[]=[];
  for(let at=0;(at=text.toLowerCase().indexOf('http',at))>=0;) {
    const url=trimUrl(text.slice(at));
    if(url)found.push(url);
    at+=url.length||4;
  }
  expect(found).toEqual(urls);
});

test('貼り付けはURL1つと後ろの記号だけの時に分ける',()=>{
  expect(pastedUrl('https://example.com/a）。')).toEqual({url:'https://example.com/a',rest:'）。'});
  expect(pastedUrl('https://example.com/a')).toEqual({url:'https://example.com/a',rest:''});
  expect(pastedUrl('https://example.com/a）です')).toBeUndefined();
  expect(pastedUrl('資料')).toBeUndefined();
});

test('名前付きリンクは末尾の「.」や対の全角括弧を残す',()=>{
  expect(linkTarget('https://en.wikipedia.org/wiki/Apple_Inc.')).toBe('https://en.wikipedia.org/wiki/Apple_Inc.');
  expect(linkTarget('https://example.com/資料（1）')).toBe('https://example.com/資料（1）');
  expect(linkTarget('https://example.com/a）/')).toBe('https://example.com/a');
  expect(linkTarget('https://example.com/a」、次')).toBe('https://example.com/a');
});
