import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';

import { api, apiUrl, ApiError, json, type ScreenProps } from '../../../platform';
import { action, createGuard, createQuery } from '../../operations/async';
import { media, mediaItem, root, validateReceipt } from '../opportunities/business';
import type { Schema } from '../../operations/domain';
import { belongs, digest, type Scope } from './media';
import { nonempty, record } from '../../operations/protocol';
import { ActionState, ReadState } from '../../operations/shared';
import { canonical, type ActionRow } from './publicationPolicy';
import css from './sns.module.css';

type FileRef=Schema['MediaProductFile'];
type Artifact=Schema['MediaProductFileArtifact'];
type Deliverable=Schema['MediaProductDeliverableResponse'];
const max=1024**3;
const limit=25*1024**2;
const failure=(text:string)=>new ApiError(409,text);

async function hash(bytes:ArrayBuffer) {
  const result=await crypto.subtle.digest('SHA-256',bytes);
  return [...new Uint8Array(result)].map(value=>value.toString(16).padStart(2,'0')).join('');
}
function validSize(value:number,maximum:number) {
  return Number.isSafeInteger(value) && value>0 && value<=maximum && Number.isSafeInteger(maximum) && maximum>0 && maximum<=max;
}
export function fileAllowed(value:FileRef,scope:Scope,maximum:number) {
  return !!value && belongs(value,scope) && validSize(value.size_bytes,maximum) && nonempty(value.source_id) &&
    nonempty(value.etag) && nonempty(value.filename);
}
export function importFile(scope:Scope,file:FileRef,maximum:number):Schema['MediaProductFileImportRequest'] {
  if (!fileAllowed(file,scope,maximum)) throw failure('配布物の所有者と保存版を再取得してください。');
  return {persona_id:scope.person,source_id:file.source_id,expected_etag:file.etag,expected_size_bytes:file.size_bytes};
}
export async function verifyManifest(result:Deliverable,row:ActionRow,owner?:string) {
  const manifest=result?.manifest;
  const item=manifest?.deliverable, saved=manifest?.action, source=manifest?.source;
  const payload=row.payload?.payload;
  if (!validateReceipt(row) || !manifest || !item || !saved || !source || !owner || row.owner_user_id!==owner ||
      row.action_type!=='media.release_product' || manifest.schema_version!=='product-deliverable/v1' ||
      manifest.transport!=='verified_chunk_stream' || saved.id!==row.id || saved.action_version!==row.action_version ||
      saved.platform!==row.platform || saved.payload_hash!==row.payload_hash || !row.content_variant_revision_id ||
      source.content_variant_revision_id!==row.content_variant_revision_id ||
      !digest(source.content_variant_revision_hash) || source.content_variant_revision_hash!==row.payload?.content_variant_revision_hash ||
      item.owner_user_id!==owner || item.project_id!==row.project_id || !digest(item.sha256) ||
      !validSize(item.size_bytes,manifest.max_bytes) || !nonempty(item.artifact_version_id) ||
      !row.artifact_hashes?.includes(item.sha256) || !record(payload) || !nonempty(payload.deliverable_package_ref) ||
      payload.deliverable_package_ref.replace(/^artifact:/u,'')!==item.artifact_version_id ||
      !digest(result.manifest_sha256) || !nonempty(result.manifest_json)) throw failure('配布物の内容と公開操作の対象が一致しません。');
  const digestValue=await hash(new TextEncoder().encode(result.manifest_json).buffer);
  let expected:unknown;
  try { expected=JSON.parse(result.manifest_json); } catch {throw failure('配布物の記録が壊れています。');}
  if (digestValue!==result.manifest_sha256 || canonical(expected)!==canonical(manifest)) {
    throw failure('配布物の照合記録に差異があります。');
  }
  return result;
}

export function ProductFiles(props:{
  screen:ScreenProps;scope:Scope;initial:string;busy:(value:boolean)=>void;dirty:()=>void;
}) {
  const [value,setValue]=createSignal('');
  const [filter,setFilter]=createSignal('');
  const [request,setRequest]=createSignal<string>();
  const [file,setFile]=createSignal<File>();
  const [stored,setStored]=createSignal<Artifact>();
  const changes=action();
  const controller=new AbortController();
  const signal=controller.signal;
  const available=createQuery<Schema['MediaProductFilesResponse']>(()=>request()===undefined?undefined:media+'/product-files?'+
    new URLSearchParams({persona_id:props.scope.person,file_name:request()??'',limit:'100'}),async (url,signal)=>{
      const result=await api<Schema['MediaProductFilesResponse']>(url,{signal});
      if (!Array.isArray(result?.files) || !validSize(1,result.max_bytes)) throw failure('配布物と取込上限を確認できません。');
      return result;
    });
  const choices=createMemo(()=>available.data()?.files?.filter(row=>fileAllowed(row,props.scope,available.data()!.max_bytes))??[]);
  const locked=()=>changes.busy()||!props.screen.online||props.screen.user?.id!==props.scope.owner;
  createGuard(()=>props.screen,()=>false,changes.busy);
  let control!:HTMLInputElement;
  onSettled(()=>{
    setValue(props.initial);
    return ()=>controller.abort();
  });
  function search(){
    if (locked())return;
    if (request()===filter().trim())void available.reload();
    else setRequest(filter().trim());
  }
  function update(item:Artifact) {
    if (!belongs(item,props.scope) || !digest(item.sha256) || !nonempty(item.artifact_version_id)) {
      throw failure('保存した配布物の所属・版・ハッシュを確認できません。');
    }
    setStored(item);setFile(undefined);
    if (control) control.value='';
    setValue('artifact:'+item.artifact_version_id);
    props.dirty();
    changes.setNotice('配布物の版を保存しました。');
  }
  function attach(origin?:FileRef) {
    if(locked())return;
    const selected=file();
    const scope=props.scope;
    const maximum=available.data()?.max_bytes;
    const busy=props.busy;
    async function submit():Promise<Artifact>{
      busy(true);
      try {
        if(origin && maximum) {
          const body=importFile(scope,origin,maximum);
          const saved=await api<Artifact>(media+'/product-files/import',{...json('POST',body),timeoutMs:0,signal});
          if (saved.size_bytes!==origin.size_bytes)throw failure('取り込んだ配布物のサイズが一致しません。');
          return saved;
        }
        if(!selected || !validSize(selected.size,limit)) throw failure('25 MiBまでの空でないファイルを選択してください。');
        const expected=await hash(await selected.arrayBuffer());
        signal.throwIfAborted();
        const form=new FormData();
        form.append('file',selected);form.append('project_id',scope.project);
        const saved=await api<Schema['ArtifactResponse']>(root+'/artifacts',{method:'POST',body:form,signal});
        if(saved.sha256!==expected || saved.size_bytes!==selected.size || saved.owner_user_id!==scope.owner || saved.project_id!==scope.project) {
          throw failure('送信した配布物と保存内容が一致しません。');
        }
        return {owner_user_id:scope.owner,project_id:scope.project,artifact_version_id:saved.id,filename:saved.filename??selected.name,
          sha256:saved.sha256,mime_type:saved.mime_type,size_bytes:saved.size_bytes};
      } finally { if(!signal.aborted)busy(false); }
    }
    void changes.run(submit,update);
  }
  return <section class={[css.stack,css.divider]}>
    <h4>配布物を登録</h4>
    <div class={css.line}>
      <label class={css.field}>ファイルから選ぶ（名前で絞り込み）
        <input type="search" name="file_filter" maxlength={255} value={filter()} onInput={e=>setFilter(e.currentTarget.value)}
          onKeyDown={e=>{if(e.key==='Enter' && !e.isComposing && e.keyCode!==229){e.preventDefault();if(!e.repeat && !available.busy() && !locked())search();}}}/>
      </label>
      <button class="outline" disabled={locked()||available.busy()} type="button" onClick={search}>配布物を検索</button>
    </div>
    <ReadState busy={available.busy()} error={available.error()} retry={search}/>
    <Show when={!available.error() && available.data()}>{data=><>
      <p class={css.meta}>取込上限 {Math.floor(data().max_bytes/1048576)} MiB · 最大100件</p>
      <For each={choices()} fallback={<p class={css.meta}>この企画に取り込める配布物はありません。</p>}>{row=>
        <div class={css.line}>
          <span>{row.filename} · {row.size_bytes.toLocaleString()} B</span>
          <button type="button" disabled={locked()||available.busy()} class="outline" onClick={()=>attach(row)}>この版を取り込む</button>
        </div>}
      </For>
    </>}</Show>
    <div class={css.line}>
      <label class={css.field}>端末から選ぶ（25 MiBまで）
        <input ref={control} name="package_file" type="file" disabled={locked()} onChange={e=>setFile(e.currentTarget.files?.[0])}/>
      </label>
      <button type="button" class="outline" disabled={locked()||!file()} onClick={()=>attach()}>端末の配布物を保存</button>
    </div>
    <ActionState state={changes}/>
    <Show when={stored()}>{item=>
      <p class={css.meta}>{item().filename} · {item().size_bytes.toLocaleString()} B · SHA-256　{item().sha256}</p>}
    </Show>
    <label class={css.field}>保存した配布物の参照
      <textarea name="package" required rows={2} disabled={locked()} value={value()} autocomplete="off" spellcheck="false" onInput={e=>{
        setValue(e.currentTarget.value);setStored(undefined);changes.clear();
      }}/>
    </label>
  </section>;
}

export function Deliverable(props:{screen:ScreenProps;row:ActionRow}) {
  const base=()=>mediaItem('product-actions',props.row.id)+'/deliverable';
  const params=()=>({expected_action_version:String(props.row.action_version),expected_payload_hash:props.row.payload_hash??''});
  const [open,setOpen]=createSignal(false);
  const result=createQuery<Deliverable>(()=>open()?base()+'?'+new URLSearchParams(params()):undefined,
    async (url,signal)=>{
      const row=props.row,owner=props.screen.user?.id;
      return verifyManifest(await api<Deliverable>(url,{signal}),row,owner);
    });
  const href=(item:Artifact)=>apiUrl(base()+'/content?'+new URLSearchParams({
    ...params(),expected_artifact_id:item.artifact_version_id,expected_sha256:item.sha256,
  }));
  function save(value:Deliverable) {
    if(result.data()!==value || result.error())return;
    const url=URL.createObjectURL(new Blob([value.manifest_json],{type:'application/json'}));
    const link=document.createElement('a');
    link.download='deliverable-'+props.row.id+'.json';link.href=url;link.click();
    window.setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  return <section class={[css.stack,css.divider]}>
    <button class="outline" disabled={result.busy()} onClick={()=>{if(open())void result.reload();else setOpen(true);}}>配布物の版を照合</button>
    <ReadState busy={result.busy()} error={result.error()} retry={result.reload}/>
    <Show when={!result.busy() && !result.error() && result.data()}>{value=><>
      <strong>{value().manifest.deliverable.filename||'配布物'}</strong>
      <p class={css.meta}>{value().manifest.deliverable.size_bytes.toLocaleString()} B · SHA-256　{value().manifest.deliverable.sha256}</p>
      <div class={css.row}>
        <a href={href(value().manifest.deliverable)} download>配布物を取得</a>
        <button class="outline" onClick={()=>save(value())}>照合記録を保存</button>
      </div>
    </>}</Show>
  </section>;
}
