import type { ConversationParticipant, ConversationSession } from "@/lib/chat-api";

/** 退出済み・招待中でない参加者だけを表示対象にする（status 未設定は参加中扱い）。 */
export function isJoinedParticipant(participant: ConversationParticipant): boolean {
  return !participant.status || participant.status === "joined";
}

/**
 * グループチャットのヘッダー表示を作る。
 *
 * 参加者名（人間・AIキャラクター）を優先し、取得できていないときは
 * group_character_names へ戻る。名前が一つも分からないときは空の括弧を
 * 出さず見出しだけを返す（人間だけのグループでAIキャラがいないと、
 * 従来は「グループチャット ()」になっていた）。
 */
export function groupChatHeaderLabel(
  session: Pick<ConversationSession, "participants" | "group_character_names">,
  participants?: ConversationParticipant[] | null,
): string {
  const source = participants?.length ? participants : session.participants ?? [];
  const names: string[] = [];
  for (const participant of source) {
    if (!isJoinedParticipant(participant)) continue;
    const name = (participant.display_name ?? "").trim() || (participant.participant_id ?? "").trim();
    if (name && !names.includes(name)) names.push(name);
  }
  if (names.length === 0) {
    for (const raw of session.group_character_names ?? []) {
      const name = String(raw ?? "").trim();
      if (name && !names.includes(name)) names.push(name);
    }
  }
  return names.length > 0 ? `グループチャット (${names.join(", ")})` : "グループチャット";
}
