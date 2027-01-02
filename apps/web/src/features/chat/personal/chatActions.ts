import { api, ApiError, json, message, request } from '../../../platform';
import { path, segment, type ChatMessage, type Conversation, type Dispatch, type Receipt } from '../conversation';

type Prepared = { success: boolean; message: ChatMessage & { metadata?: Record<string, unknown> }; replaced_message_id: string | null };

/** The stored user turn, sent again without saving it twice. The server compares these with the stored row. */
export function regenerateDispatch(session: Conversation, user: Prepared['message'], includeContext: boolean) {
  const meta = (user.metadata ?? {}) as Record<string, unknown> & NonNullable<ChatMessage['metadata']>;
  const capabilities = Array.isArray(meta.command_capabilities) ? meta.command_capabilities as string[] : [];
  const attachments = meta.attachments ?? [];
  const clientId = user.client_message_id || meta.client_message_id;
  return {
    message: user.content,
    ...(clientId ? { client_message_id: clientId } : {}),
    skip_user_persistence: true,
    persisted_user_message_id: user.id,
    ...(typeof meta.generation_profile === 'string' ? { generation_profile: meta.generation_profile as Dispatch['generation_profile'] } : {}),
    ...(capabilities.length ? { command_capabilities: capabilities, tools_required: true } : {}),
    ...(session.agent_id !== undefined ? { expected_agent_id: session.agent_id } : {}),
    ...(session.project_id ? { project_id: session.project_id, include_project_context: includeContext } : {}),
    ...(attachments.length ? {
      attachments,
      attachment_context: attachments.map(a => `[添付ファイル: ${a.name}] ${a.path}`).join('\n'),
    } : {}),
  };
}

/**
 * Vellium の再生成。末尾の応答を別の版として退避し、同じ利用者発言をもう一度送る。
 * サーバーが送信を受け付けなかった場合は、退避した応答を表示に戻す。
 */
export async function regenerateReply(session: Conversation, includeContext: boolean,
  refresh: () => Promise<void>, signal: AbortSignal): Promise<Receipt> {
  const prepared = await api<Prepared>(path(session.id) + '/regenerate', { method: 'POST', signal });
  if (!prepared.message?.id) throw new ApiError(502, '再生成する発言を確認できませんでした。会話を更新してください。');
  await refresh();
  const restore = async (reason: string) => {
    const replaced = prepared.replaced_message_id;
    if (!replaced) return new ApiError(409, '再生成できませんでした。' + reason);
    try {
      // Not tied to the screen's signal: the set-aside reply must come back.
      await api(`${path(session.id)}/messages/${segment(replaced)}/switch-branch`,
        json('POST', { target_message_id: replaced }));
    } catch (failure) {
      return new ApiError(409, `再生成できず、元の応答を表示に戻せませんでした。${reason} ${message(failure)}`);
    }
    await refresh();
    return new ApiError(409, '再生成できませんでした。元の応答を表示に戻しました。' + reason);
  };
  let receipt: Receipt;
  try {
    receipt = await api<Receipt>(path(session.id) + '/dispatch',
      { ...json('POST', regenerateDispatch(session, prepared.message, includeContext)), signal });
  } catch (reason) {
    // Only a definite rejection is safe to undo; a lost response may already be generating.
    if (reason instanceof ApiError && (reason.status >= 400 && reason.status < 500 || reason.status === 503)) {
      throw await restore(reason.message);
    }
    throw new ApiError(502, '再生成の送信結果を確認できません。会話を更新して確認してください。');
  }
  if (receipt.success !== true) throw new ApiError(502, '再生成の送信結果を確認できません。会話を更新して確認してください。');
  if (receipt.queued === false && !receipt.completed) throw await restore(receipt.ai?.reason ?? '');
  return receipt;
}

function fileName(disposition: string) {
  const encoded = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(disposition)?.[1];
  if (encoded) try { return decodeURIComponent(encoded.trim()); } catch { /* Use the plain name. */ }
  return /filename\s*=\s*"([^"]*)"/i.exec(disposition)?.[1] ?? '';
}

/** 会話のフォーク族全体を、原版の exportChat 形式の JSON で保存する。 */
export async function exportConversation(id: string, signal: AbortSignal) {
  const response = await request(path(id) + '/export/json', { signal });
  const name = fileName(response.headers.get('content-disposition') ?? '') || 'chat.vellium-chat.json';
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  try {
    link.download = name;
    link.href = url;
    link.hidden = true;
    document.body.append(link);
    link.click();
  } finally {
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30_000);
  }
}
