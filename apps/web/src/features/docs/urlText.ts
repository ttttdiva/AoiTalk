// 文章の中のURLがどこで終わるかを決める。サーバー側の同じ規則は
// src/utils/url_text.py、両方が合わせる例は tests/fixtures/url_text.json。

// 日本語の文字そのものはパスに使われるので、終わりの文字には含めない。
const candidate=/^https?:\/\/[^\s<>"'`[\]{}、。，．（）「」『』【】［］｛｝〈〉《》〔〕“”‘’]+/i;
const trailing=/[.,;:!?！？：；…・]+$/u;
const marks=/^[<>"'`[\]{}()、。，．（）「」『』【】［］｛｝〈〉《》〔〕“”‘’.,;:!?！？：；…・]*$/u;

/** [名前](URL) のURL部分。対の半角括弧はURLの一部として許す。 */
export const linkUrl=String.raw`https?:\/\/(?:[^()\s]|\([^()\s]*\))+`;

/** http(s):// で始まる文字列の、URLとして読める先頭部分。無ければ空。 */
export function trimUrl(text:string) {
  let url=candidate.exec(text)?.[0]??'';
  const opened:number[]=[];
  for(let i=0;i<url.length;i++) {
    if(url[i]==='(')opened.push(i);
    else if(url[i]===')' && opened.pop()===undefined)url=url.slice(0,i);
  }
  if(opened.length)url=url.slice(0,opened[0]);
  url=url.replace(trailing,'');
  return /^https?:\/\/[^/?#]/i.test(url)?url:'';
}

/** 貼り付けた文字列がURL1つと、その後ろの記号だけの時に分けて返す。 */
export function pastedUrl(text:string) {
  const url=trimUrl(text);
  const rest=text.slice(url.length);
  return url && marks.test(rest)?{url,rest}:undefined;
}

const closing=new Map([...'（「『【［｛〈《〔“‘'].map((open,i)=>['）」』】］｝〉》〕”’'[i]!,open]));

/**
 * [名前](URL) のリンク先。範囲は記法で決まっているので末尾の「.」などは残し、
 * 後ろの文から紛れ込んだ全角の記号の手前だけで切る。
 */
export function linkTarget(url:string) {
  const opened:string[]=[];
  for(let i=0;i<url.length;i++) {
    const char=url[i]!;
    if('、。，．'.includes(char))return url.slice(0,i);
    if('（「『【［｛〈《〔“‘'.includes(char))opened.push(char);
    else if(closing.has(char) && opened.pop()!==closing.get(char))return url.slice(0,i);
  }
  return url;
}
