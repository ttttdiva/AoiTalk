import { createMemo, For, Show } from 'solid-js';
import type { Payload } from './DraftPayload';
import { date } from '../../operations/domain';
import { sourceUrl, stateName } from '../opportunities/business';
import css from './sns.module.css';

const audience:Record<string,string>={
  private:'非公開',unlisted:'限定公開',public:'公開',paid:'有料会員',tier:'ティア指定',
  SELF_ONLY:'本人のみ',MUTUAL_FOLLOW_FRIENDS:'友達',FOLLOWER_OF_CREATOR:'フォロワー',PUBLIC_TO_EVERYONE:'全員',
  made_for_kids:'子ども向け',not_made_for_kids:'子ども向けではない',
};
const audienceLabel=(value:string)=>Object.hasOwn(audience,value)?audience[value]:value;
export function PreviewText(props:{value:Payload}) {
  const title=createMemo(()=>{const p=props.value;return 'title' in p?p.title:'';});
  const text=createMemo(()=>{
    const p=props.value;
    if ('posts' in p)return '';
    if ('text' in p)return p.text;
    if ('body' in p)return p.body;
    if ('caption' in p)return p.caption;
    return p.description;
  });
  const posts=createMemo(()=>props.value.type==='x_thread'?props.value.posts:[]);
  const tags=createMemo(()=>{
    const p=props.value;
    if ('tags' in p) return p.tags??[];
    if ('hashtags' in p) return p.hashtags??[];
    return [];
  });
  const alt=createMemo(()=>{const p=props.value;return 'alt_text' in p?p.alt_text:null;});
  const links=createMemo(()=>props.value.type==='x_post'?props.value.links:[]);
  const paid=createMemo(()=>{const p=props.value;return 'price' in p?p:undefined;});
  const details=createMemo(()=>{
    const p=props.value;
    const lines:string[]=[];
    if ('visibility' in p)lines.push('公開範囲　'+audienceLabel(p.visibility));
    if ('privacy' in p) lines.push('公開範囲　'+audienceLabel(p.privacy));
    if ('audience' in p && p.audience)lines.push('対象　'+audienceLabel(p.audience));
    if ('scheduled_at' in p && p.scheduled_at)lines.push('予約　'+date(p.scheduled_at));
    if ('tier_refs' in p && p.tier_refs?.length)lines.push('ティア　'+p.tier_refs.join('、'));
    if ('rating' in p && p.rating)lines.push('年齢区分　'+p.rating);
    if ('sensitive_content' in p && p.sensitive_content)lines.push('センシティブな内容を含む');
    if ('reply_to' in p && p.reply_to)lines.push('返信先　'+p.reply_to);
    if ('disclosure' in p && p.disclosure)lines.push('合成・加工の開示　'+p.disclosure);
    if ('ai_generated' in p && p.ai_generated)lines.push('AI生成');
    if ('ai_disclosure' in p)lines.push(p.ai_disclosure?'AI使用を開示':'AI使用の開示なし');
    if ('music_rights' in p)lines.push('音楽の権利　'+p.music_rights);
    return lines;
  });
  return <div class={css.stack}>
    <Show when={title()}><h4>{title()}</h4></Show>
    <Show when={text()}><p class={css.text}>{text()}</p></Show>
    <Show when={posts().length}>
      <ol><For each={posts()}>{entry=>
        <li class={css.lineItem}>
          <p class={css.text}>{entry.text}</p>
          <Show when={entry.alt_text}><span class={css.meta}>画像の説明　{entry.alt_text}</span></Show>
          <Show when={entry.media?.length}><span class={css.meta}>添付 {entry.media?.length}件</span></Show>
        </li>}
      </For></ol>
    </Show>
    <Show when={tags().length}><p>{tags().map(item=>'#'+item.replace(/^#+/u,'')).join('　')}</p></Show>
    <For each={links()}>{link=><Show when={sourceUrl(link)} fallback={<p>{link}</p>}>
      {url=><a href={url()} target="_blank" rel="noopener noreferrer">{link}</a>}
    </Show>}</For>
    <Show when={alt()}><p class={css.meta}>画像の説明　{alt()}</p></Show>
    <Show when={paid()}>{row=><>
      <p>{row().category} · {row().age_rating} · {row().price.toLocaleString()} {row().sales.currency}（{row().sales.tax_included?'税込':'税別'}）</p>
      <p>{row().sales.distribution==='download'?'ダウンロード販売':row().sales.distribution}</p>
      <details><summary>配布物の保存版</summary><p class={css.meta}>{row().deliverable_package_ref}</p></details>
      <For each={row().rights_checklist}>{check=><p class={css.meta}>{check.code} · {stateName(check.status)}　{check.note}</p>}</For>
    </>}</Show>
    <Show when={details().length}><div class={css.meta}><For each={details()}>{v=><span>{v}</span>}</For></div></Show>
  </div>;
}
