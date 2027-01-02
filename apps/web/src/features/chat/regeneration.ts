import { api, ApiError, json } from '../../platform';
import { path, type ChatMessage, type Conversation, type Dispatch, type Receipt } from './conversation';
import { retainedMentions, type Mention } from './Mentions';

type Plan = { source: ChatMessage; body: Dispatch } | { reason: string };
const active=(row:ChatMessage)=>!row.deleted_at && row.is_active_branch!==false;
const blocked=(reason:string):Plan=>({reason});
const hasItems=(value:unknown)=>Array.isArray(value)?value.length>0:!!value;

/** The original input's sibling branch preserves its answer and descendants.
 * Review is the existing read-only policy, never the original mutation-capable command.
 */
export function planRegeneration(session:Conversation|undefined, rows:readonly ChatMessage[],
  answer:ChatMessage, actor:string|undefined, clientId:string, character=false):Plan {
  if (!session || session.is_group_chat || session.app_id || character) return blocked('個人の通常チャットでのみ再実行できます。');
  if (answer.role!=='assistant' || answer.session_id!==session.id || !active(answer) ||
      answer.metadata?.delivery_kind || answer.metadata?.fork_source_message_id)
    return blocked('再実行できる回答を確認できません。');
  const source=rows.find(row=>row.id===answer.parent_message_id && row.session_id===session.id &&
    row.role==='user' && active(row));
  if (!source || source.sender_id && source.sender_id!==actor) return blocked('元の本人発言を確認できません。履歴を読み込んでください。');
  const meta=(source.metadata??{}) as Record<string,unknown>;
  // Never reissue direct controllers/commands, including those resolved before tool policy.
  if (!source.content.trim() || /^\s*[/／]/u.test(source.content) ||
      hasItems(meta.command_capabilities) || meta.workflow || meta.aoitalk_help || meta.cloud_advisor_explicit)
    return blocked('専用コマンドや外部操作を再実行しません。');
  const attachments=source.metadata?.attachments??[];
  if (!Array.isArray(attachments) || attachments.some(file=>!file.name || !file.path))
    return blocked('元の添付ファイルを確認できません。');
  const raw=meta.mentions;
  if (raw!==undefined && raw!==null && (!Array.isArray(raw) || raw.some(item=>
      !item || typeof item.type!=='string' || typeof item.id!=='string' || typeof item.name!=='string')))
    return blocked('元の参照を確認できません。');
  const mentions=retainedMentions(source.content,raw as Mention[]|undefined);
  const context=meta.context_project_hint_id;
  if (typeof context==='string' && context && context!==session.project_id)
    return blocked('元のプロジェクト参照が現在の会話と異なります。');
  return { source, body: {
    message:source.content, client_message_id:clientId, edit_message_id:source.id,
    generation_profile:'review',
    ...(session.agent_id!==undefined && {expected_agent_id:session.agent_id}),
    ...(session.project_id && {project_id:session.project_id,include_project_context:context===session.project_id}),
    ...(mentions.length && {mentions}),
    ...(attachments.length && {attachments,
      attachment_context:attachments.map(file=>`[添付ファイル: ${file.name}] ${file.path}`).join('\n')}),
  }};
}

/** One explicit dispatch; uncertain responses are not automatically re-sent. */
export async function dispatchRegeneration(session:Conversation, body:Dispatch, signal:AbortSignal):Promise<Receipt> {
  const receipt=await api<Receipt>(path(session.id)+'/dispatch',{...json('POST',body),signal});
  if (receipt.success!==true || receipt.session_id && receipt.session_id!==session.id ||
      receipt.client_message_id && receipt.client_message_id!==body.client_message_id)
    throw new ApiError(502,'再実行の送信結果を確認できません。会話を更新して確認してください。');
  return receipt;
}
