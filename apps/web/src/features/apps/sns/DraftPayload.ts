import { ApiError } from '../../../platform';
import type { Schema } from '../../operations/domain';
import { ids, lines, type Platform, type Variant } from './media';

export type Payload = Schema['ContentVariantCreateFields']['payload'];
export type Format = Payload['type'];
export const modes = {
  x: { x_post:'ポスト',x_thread:'スレッド' },
  pixiv:{pixiv_work:'作品'},
  instagram:{instagram_feed:'フィード',instagram_carousel:'カルーセル',instagram_reel:'リール'},
  tiktok:{tiktok_video:'動画'},
  youtube:{youtube_video:'動画',youtube_short:'ショート'},
  patreon:{patreon_post:'ポスト'},
  dlsite:{dlsite_release:'商品'},
  fanza:{fanza_release:'商品'},
} satisfies Record<Platform,Partial<Record<Format,string>>>;

type Product = Extract<Payload,{type:'dlsite_release'|'fanza_release'}>;
type Reading = (key:string)=>string;
export function bodyText(p:Payload) {
  if ('text' in p) return p.text;
  if ('posts' in p) return p.posts.map(post=>post.text).join('\n---\n');
  if ('caption' in p) return p.caption ?? '';
  if ('description' in p) return p.description ?? '';
  return p.body;
}

function sale(data:FormData,read:Reading,title:string,description:string,refs:string[],old?: Product) {
  const price = Number(read('price'));
  const rules = lines(read('rights_checklist')).map(line=>{
    const [name,state,...rest]=line.split('|').map(part=>part.trim());
    if (!name || !state || !['passed','failed','review_required','not_run'].includes(state)) {
      throw new ApiError(400,'権利の確認項目と状態を確認してください。');
    }
    return {code:name,status:state as Schema['DlsiteRightsChecklistItem']['status'],note:rest.join('|') || null};
  });
  if (!read('price') || !Number.isFinite(price) || price < 0 || !rules.length || !refs.length) {
    throw new ApiError(400,'価格・権利の確認項目・見本素材が必要です。');
  }
  const deliverable=read('package');
  if (!/^(?:artifact:)?[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/iu.test(deliverable)) {
    throw new ApiError(400,'保存した配布物の参照を指定してください。');
  }
  const thumbnails=data.has('product_asset_list')?data.getAll('thumbnail_assets').map(String):old?.thumbnail_assets??[];
  return { title,description,price,category:read('category'),age_rating:read('rating'),
    deliverable_package_ref:deliverable,preview_assets:refs,thumbnail_assets:thumbnails,
    rights_checklist:rules,sales:{currency:read('currency'),distribution:read('distribution'),tax_included:read('tax')==='on'},
  };
}
export function draftPayload(data:FormData,platform:Platform,format:Format,refs:string[],prior?:Variant):Payload {
  if (!Object.hasOwn(modes[platform],format) || prior && prior.platform!==platform) throw new ApiError(409,'媒体と形式が一致しません。');
  const old = prior?.payload;
  const read = (k:string) => String(data.get(k) ?? '').trim();
  const text=read('body'),title=read('title'),tags=ids(read('tags'));
  const type = format;
  switch(type) {
    case 'x_post':
      if (!text || refs.length>4) throw new ApiError(400,'本文と4点以内の素材を確認してください。');
      return {...(old?.type===type ? old:{}),type,text,media:refs,sensitive_content:read('sensitive')==='on',alt_text:read('alt')||null};
    case 'x_thread': {
      const before = old?.type===type ? old.posts : [];
      const index = text.split(/\n---\r?\n/u).map(part=>part.trim());
      if (index.some(item=>!item) || index.length>20) throw new ApiError(400,'投稿は空欄を含めず20件までです。');
      if (before.some((item,i)=>i>=index.length && (item.alt_text || item.media?.length))) throw new ApiError(400,'削除対象に画像または説明を含む投稿があります。');
      const posts = index.map((text,i)=>({...before[i],text,...(i===0 && {media:refs})}));
      return {...(old?.type===type ? old:{}),type,posts};
    }
    case 'youtube_video':case 'youtube_short': {
      if (refs.length!==1 || !read('visibility')) throw new ApiError(400,'動画1件と公開範囲を選択してください。');
      const thumbnail=read('thumbnail');
      const time=read('scheduled_at');
      if (time && (!/(Z|[+-]\d{2}:\d{2})$/u.test(time) || !Number.isFinite(Date.parse(time)))) {
        throw new ApiError(400,'予約日時はタイムゾーンを含めて指定してください。');
      }
      return {...(old?.type==='youtube_video'||old?.type==='youtube_short'?old:{}),
        type,title,tags,description:text,media_asset:refs,visibility:read('visibility'),
        thumbnail:thumbnail?[thumbnail]:[],audience:read('youtube_audience')||null,disclosure:read('disclosure')||null,scheduled_at:time||null};
    }
    case 'instagram_feed':case 'instagram_reel':case 'instagram_carousel':
      if (type==='instagram_carousel' ? refs.length < 2 || refs.length>10 : refs.length!==1) {
        throw new ApiError(400,'カルーセルは2〜10件、それ以外は1件の素材を選択してください。');
      }
      return {...(old && 'cover' in old && old.type!=='tiktok_video'?old:{}),type,caption:text,media:refs,alt_text:read('alt') || null};
    case 'pixiv_work':
      if (!refs.length) throw new ApiError(400,'作品の素材を選択してください。');
      return {...(old?.type===type ? old:{}),type,title,tags,caption:text,media:refs,ai_generated:read('generated')==='on',rating:read('rating')||null};
    case 'patreon_post': {
      const audience = read('audience');
      if (audience!=='public' && audience!=='paid' && audience!=='tier') throw new ApiError(400,'対象を指定してください。');
      const tiers=ids(read('tiers'));
      if (audience==='tier' && !tiers.length) throw new ApiError(400,'対象のティアを指定してください。');
      return {...(old?.type===type?old:{}),type,title,audience,body:text,attachments:refs,tier_refs:audience==='tier'?tiers:[],
        public_preview:read('public_preview')||null};
    }
    case 'tiktok_video': {
      const privacy = read('privacy'), music_rights = read('music_rights');
      if (!['SELF_ONLY','MUTUAL_FOLLOW_FRIENDS','FOLLOWER_OF_CREATOR','PUBLIC_TO_EVERYONE'].includes(privacy) ||
          !['owned','licensed','no_music','review_required'].includes(music_rights) || refs.length!==1) {
        throw new ApiError(400,'動画1件、公開範囲、音楽の権利を指定してください。');
      }
      return {...(old?.type===type ? old:{}),type,caption:text,media_asset:refs,
        privacy:privacy as Schema['TikTokContentPayload']['privacy'],music_rights:music_rights as Schema['TikTokContentPayload']['music_rights'],
        ai_disclosure:read('generated')==='on'};
    }
    case 'dlsite_release': return {type,...sale(data,read,title,text,refs,old?.type===type?old:undefined)};
    case 'fanza_release': {
      const ai_usage = read('ai_usage');
      const storefront = read('storefront');
      if (!['none','partial','generated','unknown'].includes(ai_usage) || (storefront!=='doujin'&&storefront!=='commercial')) {
        throw new ApiError(400,'AI利用区分と販売先を指定してください。');
      }
      return {type,...sale(data,read,title,text,refs,old?.type===type?old:undefined),seller_ref:read('seller_ref'),storefront,
        ai_generated:ai_usage==='generated',ai_usage:ai_usage as Schema['FanzaContentPayload']['ai_usage'],submission_state:'draft'};
    }
  }
}

export function mainRefs(p:Payload):string[] {
  if ('posts' in p) return p.posts[0]?.media ?? [];
  if ('media_asset' in p) return p.media_asset;
  if ('preview_assets' in p) return p.preview_assets;
  if (p.type==='patreon_post') return p.attachments ?? [];
  return p.media ?? [];
}
export function allRefs(p:Payload):string[] {
  const ids = mainRefs(p);
  if ('posts' in p) return [...new Set(p.posts.flatMap(item=>item.media??[]))];
  const other = [...('cover' in p && p.cover || []),...('thumbnail' in p && p.thumbnail || []),...('thumbnail_assets' in p && p.thumbnail_assets || [])];
  return [...new Set([...ids,...other])];
}
