import { api, ApiError } from '../../platform';
import { path, stableId, submit, type ChatMessage, type Conversation } from '../chat/conversation';
import { createFeed, type Generation } from '../chat/live';
import { replyTo, type CharacterBinding, type Mood, type Reply } from './dialogue';
import { feelingOf, type Feeling } from './feeling';
import { readReaction } from './Front';

/** The words of an answer: no stage directions, images or markup in the caption and the voice. */
export function spoken(content:string):string {
  const text = content.replace(/```[\s\S]*?```/gu,'').replace(/\[GENERATED_IMAGE:[^\]]*\]/giu,'')
    .replace(/!\[[^\]]*\]\([^)]*\)/gu,'').replace(/\[([^\]]+)\]\([^)]*\)/gu,'$1')
    .replace(/\*\*([^*]+)\*\*/gu,'$1').replace(/\*[^*\n]+\*/gu,'').replace(/^[#>\-\s]+/gmu,'')
    .replace(/\n{2,}/gu,'\n').trim();
  return text||content.replace(/\*/gu,'').trim();
}

/**
 * An answer of the conversation as something to act out. Personality, memory and feelings stay
 * with the character engine; only the room's own reactions to what was asked are decided here:
 * an invitation to draw changes what she does, a request for a high five raises her hand.
 */
export async function answerOf(session:string,content:string,local:Reply,signal:AbortSignal):Promise<Reply> {
  return answerWith(content,local,feelingOf(await readReaction(session,signal).catch(()=>null)));
}

/** The same with a feeling that is already known: she can start speaking at once. */
export function answerWith(content:string,local:Reply,feeling?:Feeling):Reply {
  const mood:Mood = feeling&&feeling.mood!=='neutral'?feeling.mood:local.mood==='happy'?'happy':'neutral';
  return {text:spoken(content),mood,...(local.gesture?{gesture:local.gesture}:{}),...(local.activity?{activity:local.activity}:{})};
}

/** Talks through the conversation the popped-out room was opened from. */
export function talkIn(session:string,limit = 180_000,writing?:(text:string)=>void,r18 = false):CharacterBinding {
  return async (input,signal)=>{
    const root = path(session);
    const opened = await api<{session:Conversation}>(root,{signal});
    const local = replyTo(input);
    const clientId = stableId();
    let finish!:(text:string)=>void, fail!:(reason:unknown)=>void;
    const answer = new Promise<string>((resolve,reject)=>{finish=resolve;fail=reject});
    let rows:ChatMessage[] = [], run = '', sent = false, state:Generation|undefined;
    const settle = ()=>{
      if (!sent || state?.running) return;
      const mine = rows.findIndex(row=>row.role==='user' && (row.client_message_id===clientId || row.metadata?.client_message_id===clientId));
      const reply = rows.findLast((row,index)=>row.role==='assistant' && !!row.content &&
        (run?row.metadata?.agent_run_id===run:mine>=0&&index>mine));
      if (reply) {
        if (reply.metadata?.is_error) fail(new ApiError(502,'返答を取得できませんでした。'));
        else finish(reply.content);
      } else if (state && (!run||state.run===run) && ['failed','error','cancelled'].includes(state.status)) {
        fail(new ApiError(502,'返答を取得できませんでした。'));
      }
    };
    const feed = createFeed(session,{
      link(){},error(){},onTitle(){},onRequest(){},clearRequests(){},updatesHistory:()=>false,
      history(next){rows=next;settle()},
      progress(next){state=next;if(sent&&next.running&&next.content)writing?.(next.content);settle()},
    });
    const abort = ()=>fail(signal.reason);
    signal.addEventListener('abort',abort,{once:true});
    const timer = setTimeout(()=>fail(new ApiError(504,'返答に時間がかかっています。')),limit);
    try {
      feed.setOnline(true);
      const {receipt} = await submit({clientId,createId:stableId(),session:opened.session,settings:{},text:input.text,
        files:[],saved:[],projectContext:false,profile:'chat',companion:true,companionR18:r18},signal);
      run = receipt.agent_run_id??'';sent = true;
      feed.accepted(receipt);
      return await answerOf(session,await answer,local,signal);
    } catch (reason) {
      // Interrupting her also stops the answer that is still being written.
      if (signal.aborted && sent) void api(`${root}/generation/stop`,{method:'POST'}).catch(()=>{});
      throw reason;
    } finally {
      clearTimeout(timer);signal.removeEventListener('abort',abort);feed.dispose();
      answer.catch(()=>{});
    }
  };
}
