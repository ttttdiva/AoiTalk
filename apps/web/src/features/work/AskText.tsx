import { Show } from 'solid-js';
import type { Ask } from './api';
import css from './AskText.module.css';

const LONG=240, EDGE=120, ABOUT=120;

export function shorten(text:string):{lead:string; folded:boolean} {
  const value=text.trim();
  if ([...value].length<=LONG && value.split(/\n+/).length<=4) return {lead:text,folded:false};
  const parts=value.split(/\n+|(?<=[。！？])/).map(part=>part.trim()).filter(Boolean);
  const first=parts[0]??value, last=parts.at(-1)??value;
  return {lead:[...first].slice(0,EDGE).join('')+' … '+[...last].slice(-EDGE).join(''),folded:true};
}

// Permission scopes and their background are never shortened.
export const question=(ask:Ask)=>ask.kind==='permission' ? {lead:ask.question,folded:false} : shorten(ask.question);
const longAbout=(ask:Ask)=>ask.kind!=='permission' && !!ask.about && (ask.about.trim().includes('\n') || [...ask.about].length>ABOUT);
export const shortAbout=(ask:Ask)=>longAbout(ask)?'':ask.about??'';

export function completedReply(ask:Ask) {
  if (ask.folder || ask.unavailable || ask.state!=='open') return;
  // Login questions opened before quick replies were introduced have no choices.
  if (ask.kind==='login' && !ask.choices?.length && /^https?:\/\//i.test(ask.url??'')) return 'ログインしました';
  if ((ask.kind==='login' || ask.kind==='text') && ask.choices?.length===1 && ask.choices[0]?.id==='completed')
    return ask.choices[0].label;
}

export function nextStep(ask:Ask,board=false) {
  const url=ask.url??'';
  if (board && !ask.choices?.length) return 'チャットで質問を確認する';
  if (ask.place==='desk' && /^\/#\/operations(?:\/actions\/|\?tab=connections&connection_id=)/.test(url)) return '元の画面で確認する';
  if (ask.kind==='permission') return ask.choices?.length?'許可するか選ぶ':'許可の確認（選択肢の指定なし）';
  if (ask.folder) return '作業フォルダを選び直す';
  const link=/^https?:\/\//i.test(url);
  if (ask.kind==='login') return link?'ログインしてから返事をする':'返事をする（ログイン先の指定なし）';
  if (completedReply(ask)) return '操作してから返事をする';
  if (ask.choices?.length) return '選択肢から選ぶ';
  if (link) return 'ページを確認して返事をする';
  return longAbout(ask) && !ask.refs?.length?'返事を書く（開く先の指定なし）':'返事を書く';
}

export function AskStep(props:{ask:Ask; board?:boolean}) {
  return <Show when={props.ask.state==='open' && !props.ask.unavailable}>
    <div class={css.step}>次にすること<b>{nextStep(props.ask,props.board)}</b></div>
  </Show>;
}

export function AskMore(props:{ask:Ask}) {
  return <>
    <Show when={question(props.ask).folded}><details class={css.more}><summary>質問の全文</summary><pre>{props.ask.question}</pre></details></Show>
    <Show when={longAbout(props.ask)}><details class={css.more}><summary>詳しい内容</summary><pre>{props.ask.about}</pre></details></Show>
  </>;
}
