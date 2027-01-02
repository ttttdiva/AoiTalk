interface TaskDraft { actor:string; sessionId:string; text:string; expires:number }
let pending: TaskDraft | undefined;
let timer: number | undefined;

/** Keep the handoff out of the URL, local storage and unrelated sessions. */
export function offerTaskDraft(actor:string, sessionId:string, text:string) {
  clearTimeout(timer);
  const draft = {actor,sessionId,text,expires:Date.now()+60_000};
  pending = draft;
  const withdraw = () => {
    if (pending === draft) { pending = undefined; clearTimeout(timer); }
  };
  timer = window.setTimeout(withdraw,60_000);
  return withdraw;
}

export function takeTaskDraft(actor:string, sessionId:string) {
  if (!actor || !sessionId || pending?.actor !== actor || pending.sessionId !== sessionId) return;
  const draft = pending;
  pending = undefined;
  clearTimeout(timer);
  if (draft.expires > Date.now()) return draft.text;
}
