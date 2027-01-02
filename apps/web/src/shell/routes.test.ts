import { describe, expect, test } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { routeState, shortcutFor, routeUrl, currentRoute, featureFor, hashFor, loginDestination, navigation, primaryPages, readRoute, requestReset } from './routes';

describe('画面と共有リンクの対応', () => {
  test.each([
    ['#/chat?s=chat-id', {section:'chat',id:'chat-id'}],
    ['#/docs?node_id=n1', {section:'docs',id:'n1'}],
    ['#/tasks?detail=t2&browse_project_id=p3',{section:'tasks',id:'t2',sub:'p3'}],
    ['#/apps/a1?project_id=p2',{section:'apps',id:'a1',sub:'p2'}],
    ['#/apps/repositories/abc',{section:'apps',id:'repositories',sub:'abc'}],
    ['#/operations?tab=agents&agent_id=agent1',{section:'work-settings',id:'selection'}],
    ['#/operations?tab=automations',{section:'work-settings',id:'automation'}],
    ['#/automation/a1/edit',{section:'work-settings',id:'automation~a1~edit'}],
    ['#/agents/agent1',{section:'work-settings',id:'selection'}],
    ['#/operations?tab=work&graph_work=topic',{section:'desk'}],
    ['#/operations/overview/topic',{section:'desk'}],
    ['#/operations/control',{section:'work-settings',id:'selection'}],
    ['#/operations/settings/unknown',{section:'work-settings'}],
    ['#/operations/settings/providers~codex',{section:'work-settings',id:'providers~codex'}],
    ['#/operations/settings/skills',{section:'work-settings',id:'skills'}],
    ['#/operations/settings/skills~s1',{section:'work-settings',id:'skills~s1'}],
    ['#/operations?tab=generation&persona=artist',{section:'sns',id:'artist'}],
    ['#/operations?tab=studio&content=p1&stage=generation&creation=existing',{section:'sns',id:'item~p1~assets'}],
    ['#/operations?tab=studio&content=p1&stage=generation',{section:'sns',id:'item~p1~generation'}],
    ['#/operations?tab=studio&content=p1&stage=publish',{section:'sns',id:'item~p1~variants'}],
    ['#/operations/content/p1',{section:'sns',id:'item~p1'}],
    ['#/operations?tab=connections&connection_id=c1',{section:'work-settings',id:'connections~c1'}],
    ['#/operations?tab=actions&action_id=a1',{section:'confirm',id:'act~a1'}],
    ['#/operations/actions/a1',{section:'confirm',id:'act~a1'}],
    ['#/operations?tab=actions&action=a1&read_only=1&open_login_browser=1',
      {section:'confirm',id:'read~a1'}],
    ['#/operations?tab=opportunities&opportunity_id=p1',{section:'opportunities',id:'p1'}],
    ['#/operations?tab=resources&resource_id=r1',{section:'work-settings',id:'resources~r1'}],
    ['#/operations?tab=research&routine_id=r2',{section:'sns',id:'research~r2'}],
    ['#/operations?tab=calendar',{section:'sns'}],
    ['#/personal-finance/import',{section:'personal',id:'finance',sub:'import'}],
    ['#/personal-agent',{section:'personal-agent'}],
    ['#/model-lab',{section:'model-lab'}],
    ['#/model-lab/result',{section:'model-lab',id:'result'}],
    ['#/model-lab/compare',{section:'model-lab',id:'compare'}],
    ['#/model-lab/run/20261224-abc',{section:'model-lab',id:'run',sub:'20261224-abc'}],
    ['#/settings/model-lab/20261224-abc',{section:'model-lab',id:'run',sub:'20261224-abc'}],
    ['#/personal-ledger/inventory',{section:'personal',id:'ledger',sub:'inventory'}],
    ['#/personal-career/sources',{section:'personal',id:'career',sub:'sources'}],
    ['#/personal/ledger/overview',{section:'personal',id:'ledger',sub:'overview'}],
    ['#/agent-map',{section:'work-settings',id:'selection'}],
    ['#/settings/agent-map',{section:'work-settings',id:'selection'}],
    ['#/settings/rig-editor/c1/b1',{section:'characters',id:'c1',sub:'rig:b1'}],
    ['#/filer?recordProject=proj&recordTable=grid',{section:'files'}],
    ['#/filer?open=folder%2F%E6%96%87%E6%9B%B8',{section:'files'}],
    ['#/tasks?detail=a&detail=b',{section:'tasks'}],
    ['#/tasks/%ZZ',{section:'chat'}],
    ['#/apps/..',{section:'chat'}],
  ])('%s を正規化する', (fragment,route) => {
    expect(readRoute(fragment)).toEqual(route);
    const actual = readRoute(fragment);
    expect(readRoute(hashFor(actual.section,actual.id,actual.sub))).toEqual(route);
  });

  test('Filesはパスも副画面もハッシュに保存しない', () => {
    const path = '仕事/a%20b/資料?項目+#';
    expect(readRoute(hashFor('files',path,'user'))).toEqual({section:'files'});
    expect(readRoute(hashFor('files',undefined,'photos'))).toEqual({section:'files'});
  });

  test('ログイン復帰先は許可された画面のみ', () => {
    for (const section of ['tasks','docs']) {
      const link = routeUrl(section,'a+b %','p');
      expect(loginDestination(link)).toEqual({section,id:'a+b %',sub:'p'});
    }
    expect(loginDestination('/at/tasks#/docs/n1')).toEqual({section:'chat'});
    expect(loginDestination('/at/filer#/files/private')).toEqual({section:'files'});
    expect(loginDestination('/at/docs/n1')).toEqual({section:'docs', id:'n1'});
    expect(loginDestination('/at/#/operations/j1')).toEqual({section:'work', id:'j1'});
    expect(loginDestination('/at/#/model-lab/result')).toEqual({section:'model-lab', id:'result'});
    expect(routeUrl('model-lab', 'result')).toBe('/#/model-lab/result');
    for (const url of ['//outside.example', '/\\outside.example', 'https://outside.example','/api/auth/login','/login']) {
      expect(loginDestination(url)).toEqual({section:'chat'});
    }
    expect(requestReset('#/reset-password?token=a%2Bb')).toBe('a+b');
    expect(requestReset('#/reset-password?token=a&token=b')).toBe('');
    expect(requestReset('#/chat?token=a')).toBeNull();
  });
});

test('移行契約にある画面と新ナビが対応する機能を読み込める', () => {
  // Verify ownership and resolution only. Real interaction QA is a separate gate.
  const manifest = JSON.parse(readFileSync(resolve(process.cwd(), '../../contracts/migration/boundaries.json'), 'utf8')) as {
    areas:Record<string,{pages?:string[]}>;
  };
  const entries = import.meta.glob('../features/*/index.tsx');
  const includes = (section:string) => Object.hasOwn(entries, '../features/' + featureFor(section) + '/index.tsx');
  for (const item of navigation) expect(includes(item.key),item.key).toBe(true);
  for (const {pages} of Object.values(manifest.areas)) {
    for (const path of pages ?? []) {
      if (['.', '(auth)/login','(auth)/reset-password'].includes(path)) continue;
      const target = path.replace(/^\((?:app|auth)\)\//, '').replaceAll(/\[\w+\]/g,'example');
      const section = readRoute('#/' + target).section;
      if (section === 'chat') expect(target).toBe('chat');
      expect(includes(section),path).toBe(true);
    }
  }
});

test('タブの順序や権限で固定キーをずらさない', () => {
  const keys = ['today','chat','tasks','docs','files','apps'];
  expect(primaryPages).toEqual(keys);
  expect(Object.fromEntries(navigation.filter(shortcutFor).map(item => [item.key,shortcutFor(item)])))
    .toEqual({chat:'1',tasks:'2',calendar:'3',docs:'4',files:'5',projects:'6',apps:'7',reports:'8',desk:'9',settings:'0'});
});

test.each(['','/at'])('FilesはChatの配下にせず入力されたパスをサーバーに送らない %s', prefix => {
  const original = location.href;
  try {
    history.replaceState(null, '', prefix + '/chat');
    expect(routeUrl('files')).toBe(prefix + '/filer');
    history.replaceState(null, '', routeUrl('files'));
    expect(currentRoute()).toEqual({section:'files'});
    const path = '_users/user_a/資料 #1%';
    history.replaceState(null, '', routeUrl('files', path, 'user'));
    expect(location.pathname).toBe(prefix + '/filer');
    expect(location.href).toBe(location.origin + prefix + '/filer');
    const route = {section:'files', id:path, sub:'user'};
    history.replaceState(routeState(route,'ann'), '', prefix + '/filer');
    expect(currentRoute('ann')).toEqual(route);
    expect(currentRoute('other')).toEqual({section:'files'});
    for (const legacy of ['/filer?open=secret#/files/foo/open','/files/private?path=bad','/#/files/%ZZ/open','/filer#']) {
      history.replaceState(null, '', prefix + legacy);
      const length = history.length;
      expect(currentRoute('ann')).toEqual({section:'files'});
      expect(history.length).toBe(length);
      expect(location.href).toBe(location.origin + prefix + '/filer');
    }
    expect(loginDestination('/at/filer?open=private')).toEqual({section:'files'});
    history.replaceState(null, '', prefix + '/chat#/files');
    expect(currentRoute()).toEqual({section:'files'});
  } finally { history.replaceState(null, '', original); }
});

test('古いカードのURLを履歴を増やさず仕事のチャットに置き換える',()=>{
  const original=location.href;
  try {
    history.replaceState(null,'','/at/operations#/operations/old-id');
    const length=history.length;
    expect(currentRoute()).toEqual({section:'work',id:'old-id'});
    expect(location.pathname+location.hash).toBe('/at/#/work/old-id');
    expect(history.length).toBe(length);
  } finally {history.replaceState(null,'',original);}
});
