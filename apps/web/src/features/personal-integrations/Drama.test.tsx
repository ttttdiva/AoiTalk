import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import Drama from './Drama';
import {
  assetPath, errorFor, previewBody, readDraft, referenceForm, validateList, voiceBody,
} from './DramaVoice';

const user = { id:'u', username:'synthetic', display_name:'私', role:'member', auth_source:'local' };
const capabilities = {profile:'personal', user, features:{tts_output:true}};
const voice = {
  id:'c', name:'葵', slug:'aoi', character_type:'roleplay' as const, is_enabled:true, voice_engine:'drama3_tts',
  voice_parameters:{drama3_model:'drama3-small', drama3_voice:'none', drama3_seed:8, keep:'other',
    drama3_reference_assets:[{id:'one', transcript:'秘密の原文'}]},
};
const first = {id:'one', display_name:'話し声', transcript:' 試験。\n', duration_seconds:2};
const second = {id:'two', display_name:'ささやき', transcript:'こんにちは。', duration_seconds:3};
const listing = {success:true, assets:[first,second], total_duration_seconds:5, max_duration_seconds:120};
const root = '/api/characters/manage';
const url = root + '/c';
const assets = assetPath('c');
const button = (name:string) => screen.getByRole('button', {name});
const click = (name:string) => { fireEvent.click(button(name)); flush(); };
const enter = (label:string, value:string) => {
  fireEvent.input(screen.getByLabelText(label), {target:{value}});
  flush();
};
const change = (label:string, value:string) => {
  fireEvent.change(screen.getByLabelText(label), {target:{value}});
  flush();
};

function show(
  options:Partial<ScreenProps> = {},
  intercept?:(path:string, init:RequestInit) => Response | Promise<Response> | undefined,
) {
  const fetch = vi.fn(async (path:string, init:RequestInit) => {
    const custom = intercept?.(path, init);
    if (custom) return custom;
    if (path === '/api/capabilities') return Response.json(capabilities);
    if (path === root) return Response.json({success:true, characters:[voice, {...voice, id:'v', name:'澪', slug:'mio'}]});
    if (path === url) return Response.json({success:true, character:voice});
    if (path === assets) return Response.json(listing);
    throw new Error('Unexpected request ' + path);
  });
  vi.stubGlobal('fetch', fetch);
  const navigate = vi.fn();
  const props:ScreenProps = {
    user, capabilities, online:true, route:{section:'settings',id:'drama',sub:'c'},
    registerGuard:() => () => {}, navigate, ...options,
  };
  const result = render(() => <Drama screen={props} />);
  return {fetch,navigate,...result};
}

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test.each([
  {capabilities:{profile:'enterprise',features:{tts_output:true}}},
  {capabilities:{profile:'personal',features:{tts_output:false}}},
  {online:false},
])('利用対象外の画面から音声を照会しない %o', options => {
  const {fetch} = show(options);
  flush();
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.queryByRole('combobox')).toBeNull();
});

test('認証主体が変わると一覧取得の手前で止まる', async () => {
  const {fetch} = show({}, () => Response.json({...capabilities,user:{...user,id:'other'}}));
  await screen.findByRole('alert');
  expect(fetch.mock.calls.map(([path]) => path)).toEqual(['/api/capabilities']);
});

test('共有元が別の人のキャラクターは参照音声を取得しない', async () => {
  const {fetch} = show({}, path => path === url ? Response.json({
    success:true, character:{...voice, shared_character_id:'x', shared_link:{managed_by_other_user:true}},
  }) : undefined);
  await screen.findByRole('alert');
  expect(fetch.mock.calls.some(([path]) => path === assets)).toBe(false);
  expect(screen.queryByText('設定を保存')).toBeNull();
});

test('先頭の自動選択では保存・音声再生をせず、選択した管理IDへ遷移する', async () => {
  const {fetch,navigate} = show({route:{section:'settings',id:'drama'}});
  await screen.findByLabelText('会話キャラクター');
  await screen.findByText('録音を追加');
  click('会話キャラクター');
  fireEvent.click(await screen.findByRole('option',{name:/澪/}));flush();
  expect(navigate).toHaveBeenCalledWith('settings','drama','v');
  expect(fetch.mock.calls.every(([,init])=>!init?.method || init.method==='GET')).toBe(true);
});

test('試聴は専用番号で停止し、試聴中の変更も失わず、参照音声の登録は行わない', async () => {
  const {fetch} = show({}, (path,init) => {
    if (path === assets + '/preview') return new Promise((_resolve,reject) => {
      init.signal?.addEventListener('abort', () => reject(new DOMException('abort', 'AbortError')));
    });
    if (path.startsWith(assets + '/cancel/')) return Response.json({success:true,cancelled:true});
  });
  await screen.findByText('録音を追加');
  change('モデル','drama3-q4_k');
  change('声の指定','fixed');
  enter('サーバーの絶対パス（.voice.gguf）','D:\\speech\\m.voice.gguf');
  click('今の設定で試聴');
  const preview = await waitFor(() => {
    const call = fetch.mock.calls.find(([path]) => path === assets + '/preview');
    expect(call).toBeDefined();
    return JSON.parse(String(call?.[1].body));
  });
  expect(preview).toMatchObject({reference_asset_ids:[], model:'drama3-q4_k', response_format:'wav'});
  expect(preview.request_id).toBeTruthy();
  click('中止');
  await waitFor(() => expect(fetch.mock.calls.filter(([,init]) => init.method === 'POST').map(([path]) => path))
    .toEqual([assets + '/preview', assets + '/cancel/' + preview.request_id]));
  const puts = fetch.mock.calls.filter(([,init]) => init.method === 'PUT');
  expect(puts.map(([path]) => path)).toEqual([url]);
  expect(JSON.parse(String(puts[0]![1].body))).toMatchObject({voice_parameters:{drama3_model:'drama3-q4_k'}});
});

test('別の方式を使っている時の試聴は、音声設定を保存しない', async () => {
  const other = {...voice, voice_engine:'irodori_tts'};
  const {fetch} = show({}, (path,init) => {
    if (path === url && !init.method) return Response.json({success:true, character:other});
    if (path === assets + '/preview') return new Promise(() => {});
    if (path.startsWith(assets + '/cancel/')) return Response.json({success:true,cancelled:true});
  });
  await screen.findByText('録音を追加');
  change('モデル','drama3-q4_k');
  click('保存せずに試聴');
  await waitFor(() => expect(fetch.mock.calls.some(([path]) => path === assets + '/preview')).toBe(true));
  await new Promise(resolve => setTimeout(resolve, 300));
  expect(fetch.mock.calls.some(([,init]) => init.method === 'PUT')).toBe(false);
});

test('詳細を変えた直後に閉じても、読み直しを待たずに保存を送る', async () => {
  let hold = false;
  const {fetch} = show({}, (path,init) => {
    if (hold && path === url && init.method !== 'PUT') return new Promise(() => {});
  });
  await screen.findByText('録音を追加');
  hold = true;
  change('モデル','drama3-q4_k');
  window.dispatchEvent(new Event('pagehide'));
  await waitFor(() => expect(fetch.mock.calls.filter(([,init]) => init.method === 'PUT')).toHaveLength(1));
  const [,init] = fetch.mock.calls.find(([,item]) => item.method === 'PUT')!;
  expect(init.keepalive).toBe(true);
  expect(JSON.parse(String(init.body))).toMatchObject({voice_parameters:{drama3_model:'drama3-q4_k', keep:'other'}});
  window.dispatchEvent(new Event('pageshow'));
});

test('別の画面へ移動すると保留中の試聴だけを中止する', async () => {
  const {fetch,unmount} = show({}, (path,init) => {
    if (path.endsWith('/preview')) return new Promise((_resolve,reject) => {
      init.signal?.addEventListener('abort', () => reject(new DOMException('abort', 'AbortError')));
    });
    if (path.includes('/cancel/')) return Response.json({success:true,cancelled:true});
  });
  await screen.findByText('録音を追加');
  click('今の設定で試聴');
  await waitFor(() => expect(fetch.mock.calls.some(([path]) => path.endsWith('/preview'))).toBe(true));
  const request = fetch.mock.calls.find(([path]) => path.endsWith('/preview'))![1];
  expect(JSON.parse(String(request.body)).reference_asset_ids).toEqual(['one','two']);
  unmount();
  expect(request.signal?.aborted).toBe(true);
  expect(fetch.mock.calls.filter(([path]) => path.includes('/cancel/'))).toHaveLength(1);
});

test('保存時に他エンジンの設定を保ち、古い参照メタデータを送信しない', async () => {
  const {fetch} = show({}, (path,init) => {
    if (path === url && init.method === 'PUT')
      return Response.json({success:true, character:{...voice,...JSON.parse(String(init.body))}});
  });
  await screen.findByText('録音を追加');
  enter('感情タグ（任意）','[明るく]');
  fireEvent.focusOut(screen.getByLabelText('感情タグ（任意）'));
  await screen.findByText('音声設定を保存しました。');
  const call = fetch.mock.calls.find(([,init]) => init.method === 'PUT');
  const payload = JSON.parse(String(call?.[1].body));
  expect(payload.voice_parameters).toEqual({drama3_emotion:'[明るく]', drama3_seed:8,
    drama3_model:'drama3-small', drama3_voice:'none', keep:'other'});
  expect(payload.voice_engine).toBe('drama3_tts');
});

test('編集開始後の別更新は上書きしない', async () => {
  let count = 0;
  const {fetch} = show({}, path => path === url && ++count > 1 ? Response.json({
    success:true, character:{...voice,voice_parameters:{drama3_seed:15}},
  }) : undefined);
  await screen.findByText('録音を追加');
  enter('感情タグ（任意）','[明るく]');
  fireEvent.focusOut(screen.getByLabelText('感情タグ（任意）'));
  await screen.findByText(/ほかの画面で音声設定/u);
  expect(fetch.mock.calls.some(([,init]) => init.method === 'PUT')).toBe(false);
});

test('再取得ボタンを置かず、画面に戻ると更新し、入力中の試聴文は守る', async () => {
  const {fetch} = show();
  await screen.findByText('録音を追加');
  expect(screen.queryByRole('button',{name:'保存済み設定を再取得'})).toBeNull();
  const reads = () => fetch.mock.calls.filter(([path]) => path === url).length;
  const before = reads();
  fireEvent(document, new Event('visibilitychange'));flush();
  await waitFor(() => expect(reads()).toBe(before + 1));
  await screen.findByText('録音を追加');
  fireEvent.input(screen.getByDisplayValue('こんにちは。今日はどんな一日でしたか？'), {target:{value:'別の試聴文'}});flush();
  fireEvent(document, new Event('visibilitychange'));flush();
  expect(reads()).toBe(before + 1);
  expect(screen.getByDisplayValue('別の試聴文')).toBeVisible();
});

test('順序を確かめてから保存済み一覧を再取得する', async () => {
  let sorted = false;
  const {fetch} = show({}, path => {
    if (path === assets + '/order') sorted = true;
    if (sorted && path.startsWith(assets)) return Response.json({...listing,assets:[second,first]});
  });
  await screen.findByText('録音を追加');
  fireEvent.keyDown(screen.getByText('2. ささやき').closest('li')!, {key:'ArrowUp',altKey:true});flush();
  await screen.findByText('1. ささやき');
  const patch = fetch.mock.calls.find(([,init]) => init.method === 'PATCH');
  expect(JSON.parse(String(patch?.[1].body))).toEqual({asset_ids:['two','one']});
});

test('端末URI、未承諾の録音、無効な設定値や重複参照を拒否する', async () => {
  const draft = readDraft(voice);
  for (const file of ['content://sound.voice.gguf','file:///voice.voice.gguf','/a/../b.voice.gguf','m.voice.gguf','/a.wav'])
    expect(errorFor({...draft,fixed:true,file})).not.toBe('');
  for (const entry of [{temperature:'NaN'}, {top_k:'4098'}, {top_p:'0'}, {seed:'9007199254740992'}])
    expect(errorFor({...draft,...entry})).not.toBe('');
  expect(previewBody(draft,'  原文。','id',[first]).text).toBe('  原文。');
  expect(voiceBody(voice,{...draft,seed:''}).voice_parameters).not.toHaveProperty('drama3_seed');
  expect(() => validateList({...listing,assets:[first,first]})).toThrow();
  const file = new File(['RIFF0000WAVE'], 'test.wav');
  await expect(referenceForm(file,'text',false)).rejects.toThrow();
  await expect(referenceForm(file,'  ',true)).rejects.toThrow();
  const data = await referenceForm(file,first.transcript,true);
  expect(data.get('transcript')).toBe(first.transcript);
  expect(data.get('display_name')).toBe('test');
});

test('新しい録音は毎回同意と文字起こしを求め、明示操作でのみ送信する', async () => {
  const {fetch} = show({}, (path,init) => {
    if (path === assets && init.method === 'POST') return Response.json({success:true,asset:first},{status:201});
  });
  const picker = await screen.findByLabelText(/WAV ファイル/u);
  const select = (name:string) => {
    fireEvent.change(picker,{target:{files:[new File(['RIFF0000WAVE'], name)]}});
    flush();
  };
  select('old.wav');
  enter('正確な文字起こし','旧');
  expect(button('葵 に登録')).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox'));
  flush();
  expect(button('葵 に登録')).toBeEnabled();
  select('new.wav');
  expect(screen.getByRole('checkbox')).not.toBeChecked();
  expect(screen.getByLabelText('正確な文字起こし')).toHaveValue('');
  expect(fetch.mock.calls.some(([,init]) => init.method === 'POST')).toBe(false);
  enter('正確な文字起こし',first.transcript);
  fireEvent.click(screen.getByRole('checkbox'));
  flush();
  click('葵 に登録');
  await screen.findByText('参照音声を追加しました。');
  const sent = fetch.mock.calls.filter(([,init]) => init.method === 'POST');
  expect(sent).toHaveLength(1);
  const form = sent[0]![1].body as FormData;
  expect(sent[0]![0]).toBe(assets);
  expect(form.get('transcript')).toBe(first.transcript);
  expect(form.get('display_name')).toBe('new');
  expect([...form.keys()]).toEqual(['file','display_name','transcript']);
});

test('選択後にログイン主体が変わったら保存を送信しない', async () => {
  let revoked = false;
  const {fetch} = show({}, path => revoked && path === '/api/capabilities' ?
    Response.json({...capabilities,user:{id:'next'}}) : undefined);
  await screen.findByText('録音を追加');
  revoked = true;
  enter('感情タグ（任意）','[明るく]');
  fireEvent.focusOut(screen.getByLabelText('感情タグ（任意）'));
  await screen.findByRole('alert');
  expect(fetch.mock.calls.some(([,init]) => init.method === 'PUT')).toBe(false);
});

test('確認を取り消した参照音声を保持し、確定時に当該キャラの一件だけ削除する', async () => {
  let deleted = false;
  const {fetch} = show({}, (path,init) => {
    if (path.endsWith('/one') && init.method === 'DELETE') {
      deleted = true;
      return Response.json({success:true, asset:first});
    }
    if (deleted && path === assets) return Response.json({...listing,assets:[second],total_duration_seconds:3});
  });
  const confirm = vi.spyOn(window,'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  await screen.findByText('録音を追加');
  click('話し声 を削除');
  expect(deleted).toBe(false);
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('葵'));
  click('話し声 を削除');
  await screen.findByText('1. ささやき');
  expect(fetch.mock.calls.filter(([,init]) => init.method === 'DELETE').map(([path]) => path))
    .toEqual([assets + '/one']);
});

test('サービス確認は利用者が押したときだけ認証済みAPIのモデル名を検証する', async () => {
  const {fetch} = show({}, path => {
    if (path.endsWith('/health')) return Response.json({status:'ok'});
    if (path.endsWith('/models')) return Response.json({data:[{id:'drama3-small'},{id:'unknown'}]});
  });
  await screen.findByText('録音を追加');
  expect(fetch.mock.calls.some(([path]) => path.startsWith('/api/tts/'))).toBe(false);
  click('接続とモデルを確認');
  await screen.findByText(/利用できるモデル\s+Small/u);
  expect(fetch.mock.calls.every(([path]) => path.startsWith('/api/'))).toBe(true);
  expect(screen.queryByText('unknown')).toBeNull();
});

test('v2を選んで感情タグを入力し、保存と読み直しでもv2のまま残る', async () => {
  const {fetch} = show({}, (path,init) => {
    if (path === url && init.method === 'PUT')
      return Response.json({success:true, character:{...voice,...JSON.parse(String(init.body))}});
  });
  await screen.findByText('録音を追加');
  expect(screen.getByText('モデル: Small')).toBeInTheDocument();
  expect(screen.queryByText('例: [明るく]')).toBeNull();
  change('モデル','drama3-v2-q4_k');
  expect(screen.queryByText('例: [cheerful]')).toBeNull();
  enter('感情タグ（任意）','[cheerful]');
  fireEvent.focusOut(screen.getByLabelText('感情タグ（任意）'));
  await screen.findByText('音声設定を保存しました。');
  const payload = JSON.parse(String(fetch.mock.calls.find(([,init]) => init.method === 'PUT')?.[1].body));
  expect(payload.voice_parameters).toMatchObject({drama3_model:'drama3-v2-q4_k', drama3_emotion:'[cheerful]'});
  expect(screen.getByLabelText('モデル')).toHaveValue('drama3-v2-q4_k');
  expect(screen.getByText('モデル: v2')).toBeInTheDocument();
});

test('モデルを切替えても入力済みの感情タグは消えない', async () => {
  const {fetch} = show({}, (path,init) => {
    if (path === url && init.method === 'PUT')
      return Response.json({success:true, character:{...voice,...JSON.parse(String(init.body))}});
  });
  await screen.findByText('録音を追加');
  enter('感情タグ（任意）','[明るく]');
  change('モデル','drama3-v2-q4_k');
  expect(screen.getByLabelText('感情タグ（任意）')).toHaveValue('[明るく]');
  change('モデル','drama3-q5_k');
  expect(screen.getByLabelText('感情タグ（任意）')).toHaveValue('[明るく]');
  expect(screen.getByLabelText('モデル')).toHaveValue('drama3-q5_k');
  fireEvent.focusOut(screen.getByLabelText('感情タグ（任意）'));
  await screen.findByText('音声設定を保存しました。');
  const puts = fetch.mock.calls.filter(([,init]) => init.method === 'PUT');
  expect(puts.length).toBeGreaterThan(0);
  for (const put of puts)
    expect(JSON.parse(String(put[1].body)).voice_parameters).toMatchObject({drama3_emotion:'[明るく]'});
});

test('保存前のv2の試聴要求にv2のIDを入れる', async () => {
  const {fetch} = show({}, (path,init) => {
    if (path === assets + '/preview') return new Promise((_resolve,reject) => {
      init.signal?.addEventListener('abort', () => reject(new DOMException('abort', 'AbortError')));
    });
    if (path.startsWith(assets + '/cancel/')) return Response.json({success:true,cancelled:true});
  });
  await screen.findByText('録音を追加');
  change('モデル','drama3-v2-q4_k');
  click('今の設定で試聴');
  const preview = await waitFor(() => {
    const call = fetch.mock.calls.find(([path]) => path === assets + '/preview');
    expect(call).toBeDefined();
    return JSON.parse(String(call?.[1].body));
  });
  expect(preview).toMatchObject({model:'drama3-v2-q4_k', response_format:'wav'});
  click('中止');
  await waitFor(() => expect(fetch.mock.calls.filter(([,init]) => init.method === 'POST').map(([path]) => path))
    .toEqual([assets + '/preview', assets + '/cancel/' + preview.request_id]));
});
