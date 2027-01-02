import { createSignal, onSettled, Show } from 'solid-js';
import { api, ApiError, apiUrl, json, message } from '../../platform';
import { createConversation, path, segment, type Submission } from './conversation';
import style from './chat.module.css';

interface Job {
  id:string; session_id:string; actor_user_id?:string; user_id?:string; project_id?:string|null;
  status:string; progress:number; events?:{message:string}[];
}
export interface Ticket {request:string;actor:string;session:string;project:string|null;id:string}
const terminal = new Set(['completed','failed','interrupted','cancelled']);
const jobs = '/api/deep-research/jobs';

function check(job:Job,ticket:Ticket) {
  if (!job?.id || ticket.id !== job.id || job.session_id !== ticket.session ||
    (job.actor_user_id || job.user_id) !== ticket.actor || (job.project_id ?? null) !== ticket.project)
    throw new ApiError(409,'調査の所有者または会話を確認できませんでした。');
  return job;
}

export async function startResearch(actor:string, attempt:Submission, signal:AbortSignal):Promise<Ticket> {
  if (!actor || !attempt.research || attempt.webSearch || attempt.edit ||
      attempt.files.length || attempt.text.length > 4000 || attempt.text.trim().length < 2)
    throw new ApiError(400,'Deep Researchは2～4000文字の本文だけで開始できます。添付や他のツール指定を外してください。');
  if (!attempt.session) attempt.session = await createConversation(attempt.createId,attempt.settings,signal);
  const session = attempt.session;
  const user = await api<{success:boolean;message:{id:string;session_id:string;role:string}}>(path(session.id)+'/messages',
    {...json('POST',{role:'user',content:attempt.text,client_message_id:attempt.clientId}),signal});
  if (!user.success || !user.message?.id || user.message.role !== 'user' || user.message.session_id !== session.id)
    throw new ApiError(409,'調査依頼の保存先を確認できませんでした。');
  const project = session.project_id || null;
  const job = await api<Job>(jobs,{...json('POST',{
    query:attempt.text,client_request_id:attempt.clientId,session_id:session.id,project_id:project,
    include_local_knowledge:attempt.projectContext,engines:['searxng'],mode:'detailed',strategy:'imozuru',
    max_iterations:3,questions_per_iteration:3,max_results_per_query:5,
  }),signal});
  const ticket = {request:attempt.clientId,actor,session:session.id,project,id:job.id};
  check(job,ticket);
  return ticket;
}

/** An interrupted poll or save can only resume this job. It must never start a second one. */
export function Research(props:{ticket:Ticket; done:(id:string)=>void}) {
  const [job,setJob] = createSignal<Job>();
  const [error,setError] = createSignal('');
  const [busy,setBusy] = createSignal(false);
  const controller = new AbortController();
  const signal = controller.signal;
  let timer:number|undefined;
  let saving=false;
  const url = () => jobs + '/' + segment(props.ticket.id);
  async function refresh(cancel=false) {
    if (saving || signal.aborted) return;
    saving=true;
    clearTimeout(timer);
    setBusy(true);
    setError('');
    const ticket = props.ticket;
    try {
      const result = check(await api<Job>(url() + (cancel ? '/cancel':''),{
        signal,cache:'no-store',...(cancel && {method:'POST'}),
      }),ticket);
      if (signal.aborted) return;
      setJob(result);
      if (!terminal.has(result.status)) {
        timer = window.setTimeout(() => void refresh(),2000);
        return;
      }
      const published = await api<{success:boolean;job_id:string;session_id:string;message_id:string}>(
        url()+'/publish',{...json('POST',{session_id:ticket.session,client_request_id:ticket.request}),signal});
      if (!published.success || published.job_id!==ticket.id || published.session_id!==ticket.session ||
          !published.message_id) throw new ApiError(409,'調査結果の保存を確認できませんでした。');
      if (!signal.aborted) props.done(ticket.id);
    } catch (reason) {
      if (signal.aborted) return;
      if (reason instanceof ApiError && [401,403,404,409].includes(reason.status)) setJob(undefined);
      setError(message(reason));
    } finally {
      saving=false;
      if (!signal.aborted) setBusy(false);
    }
  }
  onSettled(() => {
    void refresh();
    return () => { clearTimeout(timer); controller.abort(); };
  });
  return <aside class={style.research} aria-label="Deep Research">
    <div class={style.status}>
      <strong>Deep Research</strong>
      <span>{job()?.events?.at(-1)?.message || (busy() ? '確認中…' : '')}</span>
      <Show when={job()}>{row =>
        <Show when={terminal.has(row().status)} fallback={<>
          <progress aria-label="調査の進捗" max="100" value={row().progress}/>
          <button disabled={busy()} onClick={() => void refresh(true)}>調査を中止</button>
        </>}>
          <Show when={row().status==='completed'}>
            <a href={apiUrl(url()+'/markdown')} download>レポートを保存</a>
          </Show>
        </Show>}
      </Show>
    </div>
    <Show when={error()}>
      <div class={style.alert} role="alert">{error()}
        <button disabled={busy()} onClick={() => void refresh()}>調査結果を再確認</button>
      </div>
    </Show>
  </aside>;
}
