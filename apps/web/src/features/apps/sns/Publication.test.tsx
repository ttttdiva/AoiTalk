import { fireEvent, render, screen, waitFor } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { afterEach, expect, test, vi } from 'vitest';

import type { ScreenProps } from '../../../platform';
import type { Schema } from '../../operations/domain';
import { accountInScope, productionList, readyForReview, type Account, type Content, type Portfolio, type Variant } from './media';
import { draftPayload } from './DraftPayload';
import { adoption } from './SnsItem';
import { assessmentChecks, evidence } from '../opportunities/Assessment';
import { assertTarget, draftConstraint } from './preparation';
import {
  assertAction, pinnedAssets, publicationConstraint, receiptMatches, samePayload, validPackage,
  type ActionRow, type Credential, type Package, type Provider, type Target,
} from './publicationPolicy';
import {
  inspect, markerKey, operationKey, prepare, publish, readMarker, reviewedPackage, withLock, type Snapshot,
} from './submission';
import Publication from './Publication';

function fixture() {
  const common={owner_user_id:'owner',project_id:'project'};
  const scope={owner:'owner',project:'project',person:'actor',revision:'p2',hash:'a'.repeat(64)};
  const content={...common,id:'story',version:2,title:'声の記録',status:'draft',
    persona_revision_id:'p2',content_hash:'b'.repeat(64)} as Content;
  const current={...common,id:'a2',platform_account_id:'account',version:2,content_hash:'c'.repeat(64)};
  const account={...common,id:'account',platform:'x',account_ref:'@aoitalk_test',status:'active',persona_id:'actor',connection_id:'connection',
    current_revision:current} as Account;
  const version={...common,id:'v3',version:3,content_variant_id:'version',platform:'x',content_hash:'d'.repeat(64),content_item_id:'story',
    content_item_hash:content.content_hash,persona_revision_id:scope.revision,persona_revision_hash:scope.hash,
    platform_account_id:account.id,platform_account_revision_id:current.id,platform_account_revision_hash:current.content_hash,
    payload:{type:'x_post',text:'季節の便り',media:[],sensitive_content:false},generation_output_refs:[],source_evidence:[],created_at:'2026-12-01'} as Variant;
  const target:Target={scope,account,version,content,mode:'provider'};
  const key=operationKey(target);
  const row:ActionRow={...common,id:'action',deadline_passed:false,status:'proposed',version:1,action_version:2,
    content_item_id:content.id,content_variant_id:version.content_variant_id,content_variant_revision_id:version.id,persona_revision_id:scope.revision,
    platform:'x',platform_account_id:account.id,platform_account_revision_id:current.id,connection_id:account.connection_id,
    action_type:'media.publish_content',execution_mode:'provider',execution_key:key,payload_hash:'e'.repeat(64),
    artifact_hashes:[],attempts:[],receipt:null,
    payload:{content_item_id:content.id,content_item_hash:content.content_hash,content_variant_revision_id:version.id,
      content_variant_revision_hash:version.content_hash,persona_revision_id:scope.revision,persona_revision_hash:scope.hash,
      platform_account_id:account.id,platform_account_revision_id:current.id,platform_account_revision_hash:current.content_hash,
      payload:{type:'x_post',text:'季節の便り'}}};
  const preview={manifest_sha256:'f'.repeat(64),filename:'fixture.zip',manifest:{
    schema_version:'mediaops.action-package.v1',limits:{},receipt:{},status:'verified',assets:[],reasons:[],
    action:{id:row.id,action_version:row.action_version,payload_hash:row.payload_hash},
    source:{content_variant_revision_id:version.id,content_variant_revision_hash:version.content_hash},
    payload:{...version.payload},
  }} as Package;
  const credential={...common,connection_id:account.connection_id,platform_account_id:account.id,account_ref:account.account_ref,
    platform:'x',connection_type:'oauth',revision:5,status:'verified',verification_code:'identity_match',last_verified_at:'2026-12-13',
    capabilities:{identity:'available',publish:'available',media:'available',analytics:'unknown'}} as Credential;
  const provider:Provider={platform:'x',account_status:'active',account_revision_id:current.id,platform_account_id:account.id,verified:true,
    credential_revision:5,credential_status:'verified',read_only:false,write_capable:true,
    operations:[{...common,platform_account_id:account.id,account_revision_id:current.id,operation:'text',status:'automatable',account_eligibility:'eligible'}]};
  const ready={content_variant_id:'version',revision_id:'v3',revision_hash:version.content_hash,ready:true,status:'ready' as const,publication_allowed:true,
    qa_result:'passed' as const,rights_result:'cleared' as const,blocking_reasons:[],blockers:[]};
  return {target,row,key,preview,credential,provider,ready};
}

const signal=()=>new AbortController().signal;
const user={id:'owner',username:'owner',display_name:'本人',role:'user',auth_source:'local'};
const props:ScreenProps={route:{section:'operations',id:'content',sub:'story'},online:true,user,navigate:()=>{},registerGuard:()=>()=>{}};
function server() {
  const state=fixture();
  const {target,key}=state;
  const writes:Array<{url:string;body:Record<string,unknown>}>=[];
  let issued=false;
  let failure=false;
  const fetcher=vi.fn<typeof fetch>(async (path,init)=>{
    const url=String(path).split('?')[0]!.replace('/api/operations/media','');
    if (init?.method==='POST') {
      const body=JSON.parse(String(init.body));
      writes.push({url,body});
      if (url==='/actions') {
        issued=true;
        return Response.json(state.row);
      }
      if (url==='/actions/action/approve') {
        state.row={...state.row,status:'approved',version:2};
        return Response.json(state.row);
      }
      if (url==='/actions/action/attempts') {
        if(failure)throw new Error('lost');
        const attempt={id:'attempt',action_id:'action',action_version:2,execution_key:key};
        state.row={...state.row,status:'succeeded',version:3,attempts:[attempt],
          receipt:{id:'receipt',action_id:'action',action_version:2,attempt_id:'attempt'}};
        return Response.json(attempt);
      }
      return Response.json({},{status:405});
    }
    const routes:Record<string,unknown>={
      '/actions':issued?[state.row]:[], '/actions/action':state.row,
      '/content-items/story':target.content, '/content-variants/version/readiness':state.ready,
      '/platform-accounts/account':target.account, '/platform-accounts/account/credential':state.credential,
      '/platform-accounts/account/provider-readiness':state.provider,
      '/api/operations/actions/action/package':state.preview,
    };
    return Object.hasOwn(routes,url)?Response.json(routes[url]):Response.json({}, {status:404});
  });
  vi.stubGlobal('fetch',fetcher);
  vi.stubGlobal('navigator',{...navigator,locks:{request:(_:string,__:unknown,work:()=>unknown)=>work()}});
  async function snapshot():Promise<Snapshot> {
    const prepared=await prepare(target,signal());
    return {...prepared,preview:await reviewedPackage(prepared.row,target,signal())};
  }
  return {target,writes,state,fetcher,snapshot,fail:()=>{failure=true;}};
}
afterEach(()=>{
  const {target}=fixture();
  localStorage.removeItem(markerKey(target));
  localStorage.removeItem(markerKey({...target,mode:'manual'}));
  vi.restoreAllMocks();vi.unstubAllGlobals();
});
test('発信用の人格は所有者・プロジェクト・現在の版を全て照合する',()=>{
  const {target}=fixture();
  const common={owner_user_id:'owner',project_id:'project'};
  const row={...common,id:'actor',state:'active',current_revision:{...common,persona_id:'actor',content_hash:target.scope.hash}} as Schema['PersonaSummaryResponse'];
  const book={owner_user_id:'owner',headquarters_project_id:'headquarters',brands:[{project_id:'project',persona:row}]} as Portfolio;
  expect(productionList(book,'owner',[row])).toEqual([row]);
  expect(productionList(book,'user',[row])).toEqual([]);
  expect(productionList({...book,headquarters_project_id:'project'},'owner',[row])).toEqual([]);
  expect(productionList(book,'owner',[{...row,current_revision:{...row.current_revision,owner_user_id:'other'}}])).toEqual([]);
  expect(accountInScope({...target.account,persona_id:'another'},target.scope)).toBe(false);
  expect(adoption(target.content)).toEqual({action:'adopt',expected_content_item_hash:'b'.repeat(64),expected_version:2});
  expect(()=>adoption({...target.content,status:'published'})).toThrow();
});

test('原稿の確認は空の合格や未チェックの権利許可を受け付けない',()=>{
  expect(()=>assessmentChecks('passed',[])).toThrow();
  expect(()=>assessmentChecks('cleared',[{code:'使用権',mandatory:true,status:'not_run'}])).toThrow();
  expect(assessmentChecks('passed',[{code:'本文',mandatory:true,status:'passed'}])).toHaveLength(1);
  expect(()=>evidence('data:text/plain,hello')).toThrow();
  expect(evidence('https://example.invalid/a\n'+'a'.repeat(64)).map(v=>v.type)).toEqual(['url','artifact']);
});

test('各媒体の必須設定と素材を残し、媒体に合わない入力や不明な公開範囲を拒否する',()=>{
  const form=new FormData();
  form.set('body','一つ目\n---\n二つ目');
  expect(draftPayload(form,'x','x_thread',['image'])).toMatchObject({posts:[{text:'一つ目',media:['image']},{text:'二つ目'}]});
  expect(()=>draftPayload(form,'x','instagram_feed',['image'])).toThrow();
  expect(()=>draftPayload(form,'tiktok','tiktok_video',['video'])).toThrow();
  form.set('title','季節の便り');form.set('visibility','private');form.set('youtube_audience','not_made_for_kids');
  form.set('thumbnail','cover');
  expect(draftPayload(form,'youtube','youtube_video',['video'])).toMatchObject({visibility:'private',media_asset:['video'],thumbnail:['cover'],audience:'not_made_for_kids'});
  form.set('scheduled_at','2026-12-01T09:00');
  expect(()=>draftPayload(form,'youtube','youtube_video',['video'])).toThrow();
  expect(()=>draftPayload(form,'instagram','instagram_carousel',['only'])).toThrow();
  expect(()=>pinnedAssets({...fixture().target.version,payload:{type:'x_post',text:'本文',media:['unknown'],sensitive_content:false}})).toThrow();
});

test('公式送信は認証の本人一致とアカウント版・権限・原稿を要求する',()=>{
  const {target,provider,credential,row,preview,ready}=fixture();
  expect(publicationConstraint(target,provider,credential)).toBe('');
  expect(publicationConstraint(target,provider,{...credential,verification_code:'identity_missing'})).not.toBe('');
  expect(publicationConstraint(target,{...provider,credential_revision:3},credential)).not.toBe('');
  expect(publicationConstraint(target,{...provider,operations:provider.operations.map(item=>({...item,project_id:'other'}))},credential)).not.toBe('');
  expect(publicationConstraint(target,{...provider,operations:[...provider.operations,...provider.operations]},credential)).not.toBe('');
  expect(readyForReview(target.version,{...ready,revision_hash:'0'.repeat(64)})).toBe(false);
  expect(assertAction(row,target)).toBe(row);
  expect(()=>assertAction({...row,payload:{...row.payload,payload:{type:'x_post',text:'書換'}}},target)).toThrow();
  expect(()=>assertAction({...row,execution_mode:'manual'},target)).toThrow();
  expect(()=>assertAction({...row,platform_account_revision_id:'different'},target)).toThrow();
  expect(()=>assertAction({...row,artifact_hashes:['9'.repeat(64)]},target)).toThrow();
  expect(validPackage(preview,row,target.version)).toBe(true);
  expect(validPackage({...preview,manifest:{...preview.manifest,source:{}}},row,target.version)).toBe(false);
  expect(samePayload({type:'x_post',text:'本文'},{text:'本文',type:'x_post',media:[],scheduled_at:null,sensitive_content:false})).toBe(true);
  expect(samePayload({type:'x_post',text:'本文',media:['a','b']},{type:'x_post',text:'本文',media:['b','a']})).toBe(false);
});

test('本人の端末と既存タブに限って下書きを準備し、公開の確定は許可しない',()=>{
  const {target}=fixture();
  target.mode='manual';
  expect(draftConstraint(target)).toBe('');
  const selection={device:'pc',tab:4};
  const time='2026-12-01T00:00:00Z';
  const data={
    available:true,source_available:true,publication_confirmation_allowed:false,execution_mode:'manual',blockers:[],
    required_terminal_stage:'awaiting_final_confirmation',prepare_operation_id:'media_operations_prepare_browser_action',
    get_operation_id:'media_operations_get_browser_preparation',inspect_operation_id:'media_operations_inspect_browser_preparation',
    readiness_target:{owner_user_id:'owner',project_id:'project',persona_id:'actor',platform:'x',platform_account_id:'account',
      platform_account_revision_id:'a2',device_id:'pc',tab_id:4,checked_at:time},
  };
  expect(assertTarget(target,data,selection)).toBe(time);
  expect(()=>assertTarget(target,data,{...selection,tab:5})).toThrow();
  expect(()=>assertTarget(target,{...data,publication_confirmation_allowed:true},selection)).toThrow();
  expect(()=>assertTarget(target,{...data,execution_mode:'provider'},selection)).toThrow();
});

test('投稿は本人が保存内容を確認して初めて承認と送信を行い、同じ版・試行の受付記録だけを表示する',async()=>{
  const {target,writes,state}=server();
  render(()=><Publication screen={props} ready {...target}/>);
  const trigger=await screen.findByRole('button',{name:'この版の送信内容を確認'});
  expect(writes).toHaveLength(0);
  fireEvent.click(trigger);flush();
  const send=await screen.findByRole('button',{name:'X に投稿'});
  expect(send).toBeDisabled();
  expect(writes.map(item=>item.url)).toEqual(['/actions']);
  expect(writes[0]?.body).toMatchObject({execution_key:state.key,idempotency_key:state.key,content_variant_revision_hash:target.version.content_hash});
  const check=screen.getByLabelText(/発信先、原稿と添付/);
  await waitFor(()=>expect(check).not.toBeDisabled());
  fireEvent.click(check);flush();
  expect(send).not.toBeDisabled();
  fireEvent.click(send);fireEvent.click(send);flush();
  await screen.findByText('外部の受付記録と実行を照合しました。');
  expect(writes.map(item=>item.url)).toEqual(['/actions','/actions/action/approve','/actions/action/attempts']);
  expect(writes[1]?.body).toMatchObject({expected_version:1,action_version:2,payload_hash:'e'.repeat(64),artifact_hashes:[]});
  expect(writes[2]?.body).toEqual({expected_version:2,execution_key:state.key,execution_mode:'provider',executor_type:'provider'});
  expect(receiptMatches(state.row)).toBe(true);
  expect(receiptMatches({...state.row,attempts:[{...state.row.attempts?.[0],execution_key:'other'}]})).toBe(false);
  expect(screen.queryByText('X に投稿')).toBeNull();
});

test('実行直前の品質判定・保存内容の差し替えで承認と送信を中止する',async()=>{
  const {target,state,writes,snapshot}=server();
  const original=await snapshot();
  state.ready.ready=false;
  await expect(publish(target,original,signal())).rejects.toThrow();
  state.ready.ready=true;
  state.preview.manifest_sha256='2'.repeat(64);
  await expect(publish(target,original,signal())).rejects.toThrow();
  expect(writes).toHaveLength(1);
});

test('通信途絶で実行結果が不明なときは、照合後も同じ原稿を再送しない',async()=>{
  const {target,writes,fail,snapshot}=server();
  const original=await snapshot();
  fail();
  await expect(publish(target,original,signal())).rejects.toThrow();
  expect(readMarker(target)).toMatchObject({phase:'execute',state:'unknown'});
  const loaded=await inspect(target,signal());
  expect(loaded.marker.phase).toBe('execute');
  await expect(publish(target,{...original,...loaded},signal())).rejects.toThrow();
  await expect(prepare(target,signal())).rejects.toThrow();
  expect(writes.filter(row=>row.url.endsWith('/attempts'))).toHaveLength(1);
});

test('壊れた重複防止記録や排他ロックのない状態で発信を始めない',async()=>{
  const {target,writes}=server();
  localStorage.setItem(markerKey(target),'{');
  await expect(prepare(target,signal())).rejects.toThrow();
  vi.stubGlobal('navigator',{});
  expect(()=>withLock(target,signal(),()=>prepare(target,signal()))).toThrow();
  expect(writes).toEqual([]);
});
