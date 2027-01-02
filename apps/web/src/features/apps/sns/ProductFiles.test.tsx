import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import type { ScreenProps } from '../../../platform';
import type { Schema } from '../../operations/domain';
import type { Scope } from './media';
import { draftPayload } from './DraftPayload';
import { fileAllowed, importFile, ProductFiles, verifyManifest } from './ProductFiles';

const scope:Scope={owner:'owner',project:'project',person:'actor',revision:'rv',hash:'a'.repeat(64)};
const common={owner_user_id:'owner',project_id:'project'};
const versionId='11111111-1111-4111-8111-111111111111';
const file:Schema['MediaProductFile']={...common,filename:'配布用ファイル.zip',etag:'exact',size_bytes:300000000,
  mime_type:'application/zip',source_id:'source'};
const artifact={...common,filename:file.filename,size_bytes:file.size_bytes,artifact_version_id:versionId,mime_type:file.mime_type,
  sha256:'b'.repeat(64)};
const max=2**30;
const props:ScreenProps={online:true,route:{section:'operations'},navigate:()=>{},registerGuard:()=>()=>{},
  user:{id:'owner',username:'owner',display_name:'本人',auth_source:'local',role:'user'}};
afterEach(()=>{vi.restoreAllMocks();vi.unstubAllGlobals();});

test('本人のプロジェクト内・上限内のファイルを選び、読み込んだ版とサイズで取り込む',async()=>{
  expect(fileAllowed(file,scope,max)).toBe(true);
  expect(fileAllowed({...file,project_id:'elsewhere'},scope,max)).toBe(false);
  expect(()=>importFile({...scope,owner:'foreign'},file,max)).toThrow();
  expect(()=>importFile(scope,{...file,etag:''},max)).toThrow();
  expect(()=>importFile(scope,file,file.size_bytes-1)).toThrow();
  const saved=vi.fn();
  const busy=vi.fn();
  const fetcher=vi.fn<typeof fetch>(async (path,init)=>{
    if(String(path).includes('/product-files?'))return Response.json({max_bytes:max,files:[
      file,{...file,owner_user_id:'another',source_id:'foreign',filename:'別の所有者の配布物'},
    ]});
    if (String(path).endsWith('/product-files/import') && init?.method==='POST')return Response.json(artifact);
    return Response.json({}, {status:404});
  });
  vi.stubGlobal('fetch',fetcher);
  render(()=><ProductFiles scope={scope} screen={props} initial="" busy={busy} dirty={saved}/>);
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('配布物を検索'));flush();
  const button=await screen.findByText('この版を取り込む');
  expect(screen.queryByText(/別の所有者/)).toBeNull();
  fireEvent.click(button);flush();
  await screen.findByText('配布物の版を保存しました。');
  await waitFor(()=>expect(screen.getByLabelText('保存した配布物の参照')).toHaveValue('artifact:'+versionId));
  expect(saved).toHaveBeenCalledOnce();
  expect(busy.mock.calls).toEqual([[true],[false]]);
  expect(JSON.parse(String(fetcher.mock.calls[1]?.[1]?.body))).toEqual({
    expected_etag:'exact',expected_size_bytes:file.size_bytes,source_id:'source',persona_id:'actor',
  });
});

test('商品では見本・サムネイルと固定した配布物を区別し、ファイルパスを原稿へ保存しない',()=>{
  const form=new FormData();
  for (const [key,value] of Object.entries({
    title:'テスト商品',body:'紹介文',category:'分類',rating:'全年齢',price:'350',currency:'JPY',distribution:'download',
    rights_checklist:'原稿 | passed | 著者確認',package:'artifact:'+versionId,product_asset_list:'1',thumbnail_assets:'cover',
  }))form.set(key,value);
  const payload=draftPayload(form,'dlsite','dlsite_release',['sample']);
  expect(payload).toMatchObject({preview_assets:['sample'],thumbnail_assets:['cover'],deliverable_package_ref:'artifact:'+versionId});
  form.set('package','file:///private.zip');
  expect(()=>draftPayload(form,'dlsite','dlsite_release',['sample'])).toThrow();
});

test('配布物のマニフェストは操作の版、内容、原稿、配布物の固定ハッシュを全て照合する',async()=>{
  const receipt:Schema['ActionResponse']={...common,id:'act',deadline_passed:false,action_type:'media.release_product',platform:'dlsite',
    version:2,action_version:1,payload_hash:'c'.repeat(64),artifact_hashes:[artifact.sha256],
    content_variant_revision_id:'version',payload:{content_variant_revision_hash:'d'.repeat(64),
      payload:{deliverable_package_ref:'artifact:'+versionId}}};
  const manifest:Schema['MediaProductDeliverableManifest']={schema_version:'product-deliverable/v1',
    transport:'verified_chunk_stream',max_bytes:max,deliverable:artifact,
    action:{id:receipt.id,action_version:1,platform:'dlsite',payload_hash:receipt.payload_hash!},
    source:{content_variant_revision_id:'version',content_variant_revision_hash:'d'.repeat(64)}};
  const response={manifest,manifest_json:JSON.stringify(manifest),manifest_sha256:'e'.repeat(64)};
  const digest=vi.fn().mockResolvedValue(new Uint8Array(32).fill(0xee).buffer);
  vi.stubGlobal('crypto',{subtle:{digest}});
  await expect(verifyManifest(response,receipt,'owner')).resolves.toEqual(response);
  await expect(verifyManifest(response,{...receipt,artifact_hashes:[]},'owner')).rejects.toThrow();
  await expect(verifyManifest(response,{...receipt,action_version:2},'owner')).rejects.toThrow();
  await expect(verifyManifest(response,receipt,'other')).rejects.toThrow();
  expect(digest).toHaveBeenCalledOnce();
  await expect(verifyManifest({...response,manifest_json:'{}'},receipt,'owner')).rejects.toThrow();
  await expect(verifyManifest({...response,manifest_sha256:'f'.repeat(64)},receipt,'owner')).rejects.toThrow();
});
