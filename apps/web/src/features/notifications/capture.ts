import type { components } from '../../openapi';
import { api, ApiError, json } from '../../platform';

type Detail = components['schemas']['KnowledgeCaptureCandidateDetailDTO'];
type Question = components['schemas']['KnowledgeCaptureQuestionDTO'];
export type Advice = components['schemas']['KnowledgeCaptureReviewResponse'];
export type Exchange = {role:'user'|'assistant'; text:string};
export type CaptureAction = 'answer'|'review'|'publish'|'dismiss';
export type InboxRecord = {
  id:string;
  user_id?:string;
  status:string;
  notification_type?:string;
  project_id?:string|null;
  read_at:string|null;
  payload?:Record<string,unknown>|null;
};
export type Review = {
  notification:InboxRecord;
  detail:Detail;
  question:Question|undefined;
};
export function validId(value:unknown):value is string {
  return typeof value === 'string' && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(value);
}

export function isCapture(row:InboxRecord) {
  return row.notification_type === 'knowledge_capture_question' ||
    row.notification_type === 'knowledge_capture_draft';
}

function stale():never {
  throw new ApiError(409, '通知の対象または権限が変わりました。');
}

export function target(row:InboxRecord, user:string) {
  const values = row.payload;
  if (!validId(user) || row.user_id !== user || !validId(row.id) || !validId(row.project_id) ||
      row.status === 'cancelled' || !isCapture(row) || values?.kind !== 'knowledge_capture' ||
      !validId(values.candidate_id) || typeof values.candidate_version !== 'number' ||
      !Number.isSafeInteger(values.candidate_version) || values.candidate_version <= 0 ||
      Object.keys(values).sort().join(',') !== 'candidate_id,candidate_version,kind,question_id') stale();
  const question = row.notification_type === 'knowledge_capture_question';
  if (question ? !validId(values.question_id) : values.question_id !== null) stale();
  return {id:values.candidate_id, project:row.project_id, version:values.candidate_version,
    question:question ? values.question_id as string : null};
}

function headers(user:string) {
  return {'X-AoiTalk-Push-Owner':user, 'Content-Type':'application/json'};
}

export async function loadReview(notificationId:string, user:string, signal:AbortSignal): Promise<Review> {
  if (!validId(notificationId) || !validId(user)) stale();
  const options = {signal,headers:headers(user)};
  const inbox = await api<InboxRecord[]>('/api/notifications?notification_id=' + notificationId, options);
  const notification = inbox[0];
  if (!Array.isArray(inbox) || inbox.length !== 1 || notification?.id !== notificationId) stale();
  const link = target(notification, user);
  const detail = await api<Detail>('/api/knowledge-capture/candidates/' + link.id, options);
  if (detail.id !== link.id || detail.project_id !== link.project || detail.version !== link.version) stale();
  const open = detail.questions?.filter(q => q.status === 'pending') ?? [];
  const question = open.find(q => q.id === link.question && q.candidate_version === link.version &&
    q.candidate_id === link.id);
  if (link.question ? (detail.status !== 'needs_user' || !question) :
      (detail.status !== 'draft_ready' || open.length > 0 || !detail.draft)) stale();
  return {notification, detail, question};
}

export async function readOpenedReview(review:Review,user:string,signal:AbortSignal) {
  if (review.notification.read_at) return;
  const result = await api<InboxRecord>('/api/notifications/' + review.notification.id + '/read',
    {method:'POST',signal,headers:headers(user)});
  if (result?.id !== review.notification.id || result.user_id !== user || !result.read_at) stale();
}

export async function submitReview(
  previous:Review, user:string, signal:AbortSignal, action:CaptureAction, text:string,
  option:string|undefined, thread:Exchange[],
):Promise<{confirmation:string}|{response:Advice;thread:Exchange[]}> {
  const current = await loadReview(previous.notification.id, user, signal);
  const {detail,question} = current;
  const version = detail.version;
  if (detail.id !== previous.detail.id || detail.project_id !== previous.detail.project_id ||
      version !== previous.detail.version || question?.id !== previous.question?.id) stale();
  if (action !== 'review' && detail.can_write !== true) stale();
  const body:Record<string,unknown> = {expected_candidate_version:version};
  let path = '/api/knowledge-capture/candidates/' + detail.id;
  const answer = text.trim();
  const exchange = [...thread, {role:'user' as const, text:answer}].slice(-8);
  switch (action) {
    case 'review':
      if (!answer || answer.length > 2000) stale();
      path = '/api/projects/' + detail.project_id + '/knowledge-capture/candidates/' + detail.id +
        (question ? '/questions/' + question.id : '') + '/review';
      body.text = answer;
      body.thread = exchange;
      break;
    case 'answer':
      if (!question) stale();
      if (option) {
        if (!question.options?.some(row => row.id === option)) stale();
        body.option_id = option;
      } else {
        if (!answer || answer.length > 2000) stale();
        body.text = answer;
      }
      path += '/questions/' + question.id + '/answer';
      break;
    case 'publish':
      if (question || detail.can_publish !== true || detail.status !== 'draft_ready') stale();
      path += '/publish';
      break;
    case 'dismiss': path += '/dismiss'; break;
  }
  const options = {...json('POST',body),headers:headers(user),signal};
  if (action === 'review') {
    const reply = await api<Advice>(path,options);
    if (reply.candidate_version !== version || typeof reply.reply !== 'string' || !reply.reply.trim() ||
        reply.reply.length > 2000 || !['keep_question','rephrase_question','discard_candidate'].includes(reply.action)) stale();
    return {response:reply,thread:[...exchange,{role:'assistant' as const,text:reply.reply}].slice(-8)};
  }
  const result = await api<Detail>(path,options);
  if (result.id !== detail.id || result.project_id !== detail.project_id ||
      !Number.isSafeInteger(result.version) || result.version <= version ||
      (action === 'publish' && result.status !== 'published') ||
      (action === 'dismiss' && !['dismissed','discarded'].includes(result.status))) stale();
  return {confirmation:action === 'publish' ? 'Docsへの反映を確認しました。' :
    action === 'dismiss' ? '候補を見送りました。' : '回答を保存しました。'};
}
