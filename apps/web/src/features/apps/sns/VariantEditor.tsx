import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, lazy, Loading, onSettled, Show } from 'solid-js';

import { ApiError } from '../../../platform';
import { action, createGuard, createTabGuard } from '../../operations/async';
import { command, confirmed, mediaItem } from '../opportunities/business';
import { type Schema } from '../../operations/domain';
import { accountInScope, checkVariant, mediaLabels, scopedContent, type Account, type Platform, type Variant } from './media';
import { allRefs, bodyText, draftPayload, mainRefs, modes, type Format, type Payload } from './DraftPayload';
import { createAssets, validAsset, type Binding } from './Assets';
import { evidence } from '../opportunities/Assessment';
import { ActionState, ReadState } from '../../operations/shared';
import css from './sns.module.css';

const ProductFiles=lazy(()=>import('./ProductFiles').then(m=>({default:m.ProductFiles})));
type Product = Extract<Payload,{type:'dlsite_release'|'fanza_release'}>;
type Details = Schema['ContentVariantDetailResponse'];
type Props = Binding & { account:Account; prior:Variant|undefined; format:Format; saved:(id:string)=>void; dirty:(value:boolean)=>void };

function List(props:{name:string;title:string;items:Record<string,string>;initial:string|undefined;optional?:boolean}) {
  const [choice,setChoice] = createSignal('');
  onSettled(()=>{setChoice(props.initial ?? '');});
  return <label class={css.field}>{props.title}
    <select name={props.name} required={!props.optional} value={choice()} onChange={e=>setChoice(e.currentTarget.value)}>
      <option value="">{props.optional?'指定しない':'選択してください'}</option>
      <Show when={choice() && !Object.hasOwn(props.items,choice())}><option value={choice()}>{choice()}</option></Show>
      <For each={Object.entries(props.items)}>{([key,label])=><option value={key}>{label}</option>}</For>
    </select>
  </label>;
}

function Sale(props:{item:Product|undefined;platform:Platform}) {
  const fanza=()=>props.item?.type==='fanza_release'?props.item:undefined;
  return <>
    <div class={css.fields}>
      <label class={css.field}>分類<input name="category" required defaultValue={props.item?.category}/></label>
      <label class={css.field}>年齢区分<input name="rating" required defaultValue={props.item?.age_rating}/></label>
      <label class={css.field}>価格<input name="price" type="number" min="0" max="10000000" step="any" required defaultValue={props.item?.price}/></label>
      <label class={css.field}>通貨<input name="currency" maxlength={8} required defaultValue={props.item?.sales.currency ?? 'JPY'}/></label>
      <label class={css.field}>販売形態<input name="distribution" required defaultValue={props.item?.sales.distribution}/></label>
      <label class={css.check}><input name="tax" type="checkbox" defaultChecked={props.item?.sales.tax_included}/>税込</label>
    </div>
    <label class={css.field}>権利項目 | 結果 | 補足
      <textarea name="rights_checklist" required rows={3} defaultValue={props.item?.rights_checklist.map(v=>[v.code,v.status,v.note??''].join(' | ')).join('\n')}/>
    </label>
    <Show when={props.platform==='fanza'}>
      <label class={css.field}>販売者の参照<input name="seller_ref" required defaultValue={fanza()?.seller_ref}/></label>
      <List title="販売先" name="storefront" items={{doujin:'同人',commercial:'商業'}} initial={fanza()?.storefront}/>
      <List title="AIの利用" name="ai_usage" items={{none:'なし',partial:'一部',generated:'生成',unknown:'不明'}} initial={fanza()?.ai_usage}/>
    </Show>
  </>;
}

function Fields(props:Props) {
  const before = createMemo(()=>props.prior?.payload);
  const old = <K extends Format>(type:K)=> before()?.type===type ? before() as Payload & {type:K}:undefined;
  const title = () => { const row=before();return row && 'title' in row ? row.title:props.content.title; };
  const tags = () => { const row=before();return row && 'tags' in row ? row.tags?.join(', '):''; };
  const alt = () => { const row=before();return row && 'alt_text' in row ? row.alt_text ?? '':''; };
  const platform = () => props.account.platform;
  const youtube=()=>old('youtube_short')??old('youtube_video');
  const [thumbnail,setThumbnail]=createSignal('');
  const [uploading,setUploading]=createSignal(false);
  const product=()=>old('dlsite_release')??old('fanza_release');
  const isProduct=()=>platform()==='dlsite'||platform()==='fanza';
  const selected = createAssets(()=>props.scope);
  const options = createMemo(()=> selected.data()?.filter(row=>validAsset(row,props.scope) &&
    (!row.content_item_id || row.content_item_id===props.content.id)) ?? []);
  const [refs,setRefs]=createSignal<string[]>([]);
  const changes=action();
  const send=command();
  createGuard(()=>props.screen,()=>false,changes.busy);
  onSettled(()=>{
    const row=before();if(row) setRefs(mainRefs(row));
    setThumbnail(youtube()?.thumbnail?.[0]??'');
  });
  function toggle(id:string,on:boolean) {
    setRefs(values=>on?[...new Set([...values,id])]:values.filter(value=>value!==id));
    props.dirty(true);
  }
  async function submit(data:FormData) {
    const prior = props.prior;
    const account = props.account;
    if (!accountInScope(account,props.scope) || !scopedContent(props.content,props.scope) || account.status!=='active') {
      throw new ApiError(409,'企画・媒体・発信元の設定を再取得してください。');
    }
    const payload = draftPayload(data,account.platform,props.format,refs(),prior);
    const generation_output_refs = allRefs(payload).map(id=>{
      const asset = options().find(row=>row.generation_output_id===id);
      const previous = prior?.generation_output_refs?.find(entry=>entry.generation_output_id===id);
      if (asset && (account.platform==='youtube'||account.platform==='tiktok') && refs().includes(id) && !asset.mime_type.startsWith('video/')) {
        throw new ApiError(400,'添付素材には動画を選択してください。');
      }
      if (!asset || previous && previous.sha256!==asset.sha256) throw new ApiError(409,'選択した素材とハッシュを照合できません。');
      return {generation_output_id:id,sha256:asset.sha256};
    });
    const source_evidence = [...prior?.source_evidence ?? [],...evidence(String(data.get('source_evidence')??''))];
    const base = {
      persona_revision_id:props.scope.revision,expected_content_item_hash:props.content.content_hash,
      platform_account_id:account.id, platform_account_revision_id:account.current_revision.id,
      payload,generation_output_refs,source_evidence,
    };
    if (prior) {
      const body:Schema['ContentVariantRevisionCreateRequest'] = {...base,expected_version:prior.version};
      const value=await send<Variant>(mediaItem('content-variants',prior.content_variant_id)+'/revisions','POST',body);
      if (value.content_variant_id!==prior.content_variant_id || value.version<=prior.version) throw new ApiError(409,'修正版を照合できません。');
      return value;
    }
    const body:Schema['ContentVariantCreateFields'] = {...base,platform:account.platform};
    const value=confirmed(await send<Details>(mediaItem('content-items',props.content.id)+'/variants','POST',body));
    if (!value.current_revision || value.current_revision.content_variant_id!==value.id) throw new ApiError(409,'保存先を確認できません。');
    return value.current_revision;
  }
  function saved(row:Variant) {
    if (!checkVariant(row,props.content,props.account,props.scope)) throw new ApiError(409,'保存後に企画・発信元・素材の版を照合できませんでした。');
    props.dirty(false);
    props.saved(row.content_variant_id);
  }
  function save(form:HTMLFormElement) {
    if (changes.busy() || uploading() || !props.screen.online) return;
    const data=new FormData(form);
    function submitDraft() {return submit(data);}
    void changes.run(submitDraft,saved);
  }
  return <form class={css.block} onInput={()=>props.dirty(true)} onSubmit={e=>{e.preventDefault();save(e.currentTarget);}}>
    <Show when={['youtube','pixiv','patreon','dlsite','fanza'].includes(platform())}>
      <label class={css.field}>題名<input name="title" required defaultValue={title()}/></label>
    </Show>
    <label class={css.field}>{props.format==='x_thread'?'スレッド本文（区切り行 ---）':'本文'}
      <textarea rows={6} name="body" maxlength={props.format==='x_thread'?240000:12000} required={['x','tiktok','patreon','dlsite','fanza'].includes(platform())}
        defaultValue={before()?bodyText(before()!):''}/>
    </label>
    <Show when={props.format==='x_post'}>
      <label class={css.check}><input type="checkbox" name="sensitive" defaultChecked={old('x_post')?.sensitive_content}/>センシティブな内容を含む</label>
    </Show>
    <Show when={props.format==='x_post' || platform()==='instagram'}>
      <label class={css.field}>画像の説明<input name="alt" defaultValue={alt()}/></label>
    </Show>
    <Show when={platform()==='youtube'||platform()==='pixiv'}>
      <label class={css.field}>タグ（カンマ区切り）<input name="tags" defaultValue={tags()}/></label>
    </Show>
    <Show when={platform()==='youtube'}>
      <List name="visibility" title="公開範囲" initial={(old('youtube_short')??old('youtube_video'))?.visibility}
        items={{private:'非公開',unlisted:'限定公開',public:'公開'}}/>
      <List name="youtube_audience" title="子ども向けの設定" initial={youtube()?.audience??undefined} optional
        items={{made_for_kids:'子ども向け',not_made_for_kids:'子ども向けではない'}}/>
      <List name="disclosure" title="合成・加工の開示" initial={youtube()?.disclosure??undefined} optional items={{synthetic:'開示する'}}/>
      <label class={css.field}>予約日時（タイムゾーン付き ISO 8601 形式）
        <input name="scheduled_at" defaultValue={youtube()?.scheduled_at??''}/>
      </label>
      <label class={css.field}>サムネイル（JPEG・PNG、2 MiBまで）
        <select name="thumbnail" value={thumbnail()} onChange={e=>{setThumbnail(e.currentTarget.value);props.dirty(true);}}>
          <option value="">指定しない</option>
          <Show when={thumbnail() && !options().some(row=>row.generation_output_id===thumbnail())}>
            <option value={thumbnail()}>未照合 · {thumbnail()}</option>
          </Show>
          <For each={options().filter(row=>['image/jpeg','image/png'].includes(row.mime_type) && row.size_bytes<=2097152)}>{row=>
            <option value={row.generation_output_id}>{row.mime_type} · {row.generation_output_id}</option>}
          </For>
        </select>
      </label>
    </Show>
    <Show when={platform()==='pixiv'}>
      <label class={css.field}>年齢区分<input name="rating" defaultValue={old('pixiv_work')?.rating ?? ''}/></label>
      <label class={css.check}><input type="checkbox" name="generated" defaultChecked={old('pixiv_work')?.ai_generated ?? false}/>AI生成作品</label>
    </Show>
    <Show when={platform()==='tiktok'}>
      <List name="privacy" title="公開範囲" initial={old('tiktok_video')?.privacy}
        items={{SELF_ONLY:'自分だけ',MUTUAL_FOLLOW_FRIENDS:'友達',FOLLOWER_OF_CREATOR:'フォロワー',PUBLIC_TO_EVERYONE:'全員'}}/>
      <List name="music_rights" title="音楽の権利" initial={old('tiktok_video')?.music_rights}
        items={{owned:'自分が権利者',licensed:'許諾済み',no_music:'音楽なし',review_required:'要確認'}}/>
      <label class={css.check}><input type="checkbox" name="generated" defaultChecked={old('tiktok_video')?.ai_disclosure}/>AI使用を開示</label>
    </Show>
    <Show when={platform()==='patreon'}>
      <List name="audience" title="対象" initial={old('patreon_post')?.audience} items={{public:'全員',paid:'有料会員',tier:'ティア指定'}}/>
      <label class={css.field}>対象のティア<input name="tiers" defaultValue={old('patreon_post')?.tier_refs?.join(', ')}/></label>
      <label class={css.field}>公開プレビュー<textarea name="public_preview" defaultValue={old('patreon_post')?.public_preview ?? ''}/></label>
    </Show>
    <Show when={isProduct()}>
      <Sale item={product()} platform={platform()}/>
      <Loading fallback={<p class={css.meta}>配布物の設定を開いています…</p>}>
        <ProductFiles scope={props.scope} screen={props.screen} initial={product()?.deliverable_package_ref??''}
          busy={setUploading} dirty={()=>props.dirty(true)}/>
      </Loading>
    </Show>
    <div class={css.line}>
      <h3>{['dlsite','fanza'].includes(platform())?'見本素材':'添付素材'}</h3>
      <RefreshOnReturn blocked={selected.busy()} run={selected.reload}/>
    </div>
    <ReadState busy={selected.busy()} error={selected.error()} retry={selected.reload}/>
    <For each={refs().filter(id=>!options().some(row=>row.generation_output_id===id))}>{id=>
      <button type="button" class={css.link} onClick={()=>toggle(id,false)}>未照合の素材を外す · {id}</button>}
    </For>
    <For each={options()} fallback={<p class={css.meta}>素材なし</p>}>{row=>
      <label class={css.check}><input type="checkbox" name="asset" value={row.generation_output_id} checked={refs().includes(row.generation_output_id)}
        onChange={e=>toggle(row.generation_output_id,e.currentTarget.checked)}/>
        {refs().includes(row.generation_output_id)?(refs().indexOf(row.generation_output_id)+1)+' · ':''}
        {row.mime_type} · {row.size_bytes.toLocaleString()} B · {row.generation_output_id}
      </label>}
    </For>
    <Show when={isProduct() && selected.data() && !selected.error()}>
      <input type="hidden" name="product_asset_list" value="1"/>
      <h4>商品のサムネイル</h4>
      <For each={options().filter(row=>row.mime_type.startsWith('image/'))}>{row=>
        <label class={css.check}><input name="thumbnail_assets" value={row.generation_output_id} type="checkbox"
          defaultChecked={product()?.thumbnail_assets?.includes(row.generation_output_id)}/>
          {row.mime_type} · {row.size_bytes.toLocaleString()} B · {row.generation_output_id}
        </label>}
      </For>
      <For each={product()?.thumbnail_assets?.filter(id=>!options().some(row=>row.generation_output_id===id))}>{id=>
        <label class={css.check}><input name="thumbnail_assets" value={id} type="checkbox" defaultChecked/>未照合 · {id}</label>}
      </For>
    </Show>
    <label class={css.field}>追加の出典 URL または SHA-256<textarea name="source_evidence" rows={2}/></label>
    <ActionState state={changes}/>
    <button class="primary" disabled={!props.screen.online || changes.busy() || uploading()}>{props.prior?'新しい版を保存':'原稿を保存'}</button>
  </form>;
}

export default function VariantEditor(props:Binding & {
  accounts:Account[]; prior:Variant|undefined; saved:(id:string)=>void; cancel:()=>void;
}) {
  const guard=createTabGuard(()=>props.screen);
  const [dirty,setDirty] = createSignal(false);
  const [selected,setSelected]=createSignal('');
  const [format,setFormat]=createSignal<Format>();
  createGuard(()=>props.screen,dirty,()=>false);
  const options=createMemo(()=>props.accounts.filter(row=>row.status==='active' && (!props.prior || props.prior.platform===row.platform)));
  const account=createMemo(()=>options().find(row=>row.id===selected()));
  const formats=createMemo(()=>Object.entries(modes[account()?.platform??'x']));
  function choose(id:string) {
    setSelected(id);
    const platform=options().find(row=>row.id===id)?.platform;
    setFormat(props.prior?.payload.type ?? (platform?Object.keys(modes[platform])[0] as Format:undefined));
  }
  onSettled(()=>{if(props.prior?.platform_account_id) choose(props.prior.platform_account_id);});
  function discard() {return guard.allowed() && (!dirty() || window.confirm('編集中の原稿を破棄しますか？'));}
  return <div class={css.block}>
    <div class={css.line}>
      <h3>{props.prior?'原稿を修正':'新規原稿'}</h3>
      <button class="outline" onClick={()=>{if(discard()) props.cancel();}}>閉じる</button>
    </div>
    <label class={css.field}>発信元
      <select name="account" value={selected()} onChange={e=>{
        if (!discard()) { e.currentTarget.value=selected();return; }
        setDirty(false);choose(e.currentTarget.value);
      }}>
        <option value="">選択してください</option>
        <For each={options()}>{row=><option value={row.id}>{mediaLabels[row.platform]} · {row.account_ref}</option>}</For>
      </select>
    </label>
    <Show when={account()} keyed>{current=><>
      <Show when={!props.prior && formats().length>1}>
        <label class={css.field}>形式<select name="format" value={format() ?? ''} onChange={e=>{
          if (!discard()) {e.currentTarget.value=format()??'';return;}
          setDirty(false);setFormat(e.currentTarget.value as Format);
        }}>
          <For each={formats()}>{([key,label])=><option value={key}>{label}</option>}</For>
        </select></label>
      </Show>
      <Show when={format()} keyed>{kind=>
        <Fields {...props} screen={guard.screen()} account={current} format={kind} dirty={setDirty}/>}
      </Show>
    </>}</Show>
  </div>;
}
