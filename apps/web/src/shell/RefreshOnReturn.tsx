import { onSettled } from 'solid-js';

/** Refresh visible data when returning to the app. Editors supply their own busy/dirty guard. */
export function RefreshOnReturn(props:{blocked?:boolean|undefined;run:()=>void}) {
  onSettled(()=>{
    const resume=()=>{
      if (document.visibilityState==='visible' && !props.blocked) props.run();
    };
    document.addEventListener('visibilitychange',resume);
    return ()=>document.removeEventListener('visibilitychange',resume);
  });
  return null;
}
