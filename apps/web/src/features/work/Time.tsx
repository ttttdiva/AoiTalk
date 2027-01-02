import { createSignal, onSettled } from 'solid-js';

export const chatStamp=new Intl.DateTimeFormat('ja-JP',{dateStyle:'short',timeStyle:'short'});

export function chatTime(at:string|number,now=Date.now(),scheduled=false) {
  const date=new Date(at);
  if (!Number.isFinite(date.getTime())) return '';
  const today=new Date(now);
  const clock=date.getHours()+':'+String(date.getMinutes()).padStart(2,'0');
  if (date.toDateString()===today.toDateString()) return clock;
  today.setDate(today.getDate()-1);
  const day=date.toDateString()===today.toDateString()?'昨日':(date.getMonth()+1)+'/'+date.getDate();
  return scheduled?day+' '+clock:day;
}

export const startsAt=(at:string)=>chatTime(at,Date.now(),true)+' から';

export function Time(props:{at:string}) {
  const [now,setNow]=createSignal(Date.now());
  onSettled(()=>{
    const timer=setInterval(()=>setNow(Date.now()),30000);
    return ()=>clearInterval(timer);
  });
  return <time datetime={props.at} title={new Date(props.at).toLocaleString('ja-JP')}>{chatTime(props.at,now())}</time>;
}