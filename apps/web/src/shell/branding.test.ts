import { expect, test } from 'vitest';
import { browserBrand } from './branding';

const config = {
  title:'社内ポータル',icon:'/images/portal.svg',
  origins:'https://portal.example.test, https://second.example.test:4443',
};

test('登録済みオリジンの表示のみ切り替える',()=>{
  expect(browserBrand('https://PORTAL.example.test.:443',config)).toEqual({title:config.title,icon:config.icon});
  expect(browserBrand('https://second.example.test:4443',config)).toEqual({title:config.title,icon:config.icon});
  for (const origin of ['https://x.portal.example.test','https://portal.example.test.example.com',
    'https://second.example.test','http://portal.example.test','http://127.0.0.1:3000']) {
    expect(browserBrand(origin,config)).toBeUndefined();
  }
});

test('不正な設定から外部ホストのアイコンを読み込まない',()=>{
  const origin = 'https://portal.example.test';
  expect(browserBrand(origin,{...config,origins:'invalid,https://user@portal.example.test'})).toBeUndefined();
  for (const icon of ['//other.example/image.svg','data:text/plain,none','javascript:void(0)','/api/auth/login']) {
    expect(browserBrand(origin,{...config,icon})?.icon).toBe('');
  }
});
