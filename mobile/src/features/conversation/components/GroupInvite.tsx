import React, { useRef, useState } from "react";
import { ScrollView, StyleSheet, View } from "react-native";
import { Button, Checkbox, Dialog, IconButton, Portal, Text } from "react-native-paper";
import { isApiConnectionError, isApiHttpError, isApiTimeoutError } from "../../../lib/api-client";
import { chatApi, type GroupUserCandidate } from "../../../lib/chat-api";
import type { ConversationSession } from "../../../types/api";

type Props = {
  session: ConversationSession;
  /** Called after the server unlinked the conversation from its Project, so the
   * local copy and the header can follow without waiting for the next sync. */
  onProjectDetached?: () => void;
};

/**
 * Explain a failed request without leaking the raw `API Error 404: {"detail":...}`
 * body. The server answers a missing/forbidden group, an inactive user and a
 * Project the actor or invitee cannot write to with the same 404, so the text
 * names the checks the user can act on.
 */
function describeInviteError(error: unknown, action: "invite" | "candidates"): string {
  const failure = action === "invite" ? "招待できませんでした。" : "ユーザー候補を取得できませんでした。";
  if (isApiTimeoutError(error)) {
    return action === "invite"
      ? "応答を確認できませんでした。参加者を確認してから、必要なら再試行してください。"
      : "応答を確認できませんでした。閉じてからもう一度開いてください。";
  }
  if (isApiConnectionError(error)) {
    return "AoiTalkサーバーに接続できません。通信状態を確認して再試行してください。";
  }
  if (isApiHttpError(error)) {
    if (error.status === 401) return "ログイン状態を確認してから再試行してください。";
    if (error.status === 403 || error.status === 404) {
      return action === "invite"
        ? `${failure}グループの管理権限と、招待するユーザーのアクセス権（Project付きの場合はProjectの書き込み権限）を確認してください。`
        : `${failure}グループまたはProjectへのアクセス権を確認してください。`;
    }
    if (error.status >= 500) {
      return `サーバーで処理できませんでした（HTTP ${error.status}）。しばらくしてから再試行してください。`;
    }
    return `${failure}（HTTP ${error.status}）`;
  }
  return `${failure}しばらくしてから再試行してください。`;
}

/** Invitation changes server membership immediately; it is unavailable offline. */
export function GroupInvite({ session, onProjectDetached }: Props) {
  const [visible, setVisible] = useState(false);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const [users, setUsers] = useState<GroupUserCandidate[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [added, setAdded] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [readable, setReadable] = useState(true);
  // The Project link was removed by an earlier invitation from this screen.
  const [projectRemoved, setProjectRemoved] = useState(false);
  // The user explicitly chose to leave the Project with this invitation.
  const [detachRequested, setDetachRequested] = useState(false);
  // Inviting with the Project failed; offer the same way out as at creation.
  const [failedWithProject, setFailedWithProject] = useState(false);
  const listRequest = useRef(0);
  const attachedProjectId = projectRemoved ? null : session.project_id ?? null;
  const effectiveProjectId = detachRequested ? null : attachedProjectId;
  const joined = new Set((session.participants ?? [])
    .filter((p) => p.participant_type === "user" && p.status === "joined")
    .map((p) => String(p.participant_id)));
  added.forEach((id) => joined.add(id));
  const ineligibleSelected = users.filter((user) => selected.includes(user.id) && user.eligible === false);
  const hasIneligibleSelection = effectiveProjectId !== null && ineligibleSelected.length > 0;
  const projectUnreadable = effectiveProjectId !== null && !readable;

  const loadCandidates = async (projectId: string | null) => {
    const request = ++listRequest.current;
    setLoading(true);
    setError(null);
    try {
      const result = await chatApi.listGroupUserCandidates(projectId);
      if (request !== listRequest.current) return;
      setUsers(result.users);
      setReadable(result.project_readable);
    } catch (e) {
      if (request !== listRequest.current) return;
      setError(describeInviteError(e, "candidates"));
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  };
  const open = async () => {
    setVisible(true);
    setSelected([]);
    setDetachRequested(false);
    setFailedWithProject(false);
    await loadCandidates(attachedProjectId);
  };
  const detachProject = async () => {
    setDetachRequested(true);
    setFailedWithProject(false);
    setReadable(true);
    await loadCandidates(null);
  };
  const keepProject = async () => {
    setDetachRequested(false);
    await loadCandidates(attachedProjectId);
  };
  const invite = async () => {
    if (savingRef.current || !selected.length || !readable || hasIneligibleSelection) return;
    savingRef.current = true;
    setSaving(true);
    setError(null);
    try {
      const detachProjectNow = detachRequested && attachedProjectId !== null;
      const result = await chatApi.inviteGroupUsers(session.id, selected, { detachProject: detachProjectNow });
      setAdded((previous) => [...previous, ...result.added_user_ids]);
      if (result.project_detached) {
        setProjectRemoved(true);
        onProjectDetached?.();
      }
      setVisible(false);
    } catch (e) {
      setError(describeInviteError(e, "invite"));
      if (effectiveProjectId !== null) setFailedWithProject(true);
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };
  return <>
    <IconButton icon="account-plus-outline" accessibilityLabel="グループにユーザーを招待" onPress={() => void open()} />
    <Portal><Dialog visible={visible} onDismiss={() => { if (!saving) setVisible(false); }}>
      <Dialog.Title>ユーザーを招待</Dialog.Title>
      <Dialog.Content>
        {detachRequested && attachedProjectId !== null ? <View>
          <Text>この会話からProjectを外して招待します（選択は保持しています）。</Text>
          <Button disabled={saving} onPress={() => void keepProject()}>Project付きに戻す</Button>
        </View> : null}
        {loading ? <Text>候補を読み込み中…</Text> : null}
        {projectUnreadable ? <View>
          <Text>このプロジェクトへのアクセスを確認できません。</Text>
          <Button disabled={saving} onPress={() => void detachProject()}>Projectを外して招待</Button>
        </View> : null}
        {hasIneligibleSelection ? <View>
          <Text>
            選択中の{ineligibleSelected.slice(0, 3).map((user) => user.display_name || user.username).join("、")}
            {ineligibleSelected.length > 3 ? ` ほか${ineligibleSelected.length - 3}名` : ""}
            はこのProjectでは送信できません
            {ineligibleSelected[0]?.ineligible_reason ? `（${ineligibleSelected[0].ineligible_reason}）` : ""}。
          </Text>
          <Button disabled={saving} onPress={() => void detachProject()}>Projectを外して招待</Button>
        </View> : null}
        {failedWithProject && effectiveProjectId !== null ? <View>
          <Text>Project付きでの招待に失敗しました。Projectを外して招待することもできます（選択は保持しています）。</Text>
          <Button disabled={saving} onPress={() => void detachProject()}>Projectを外して招待</Button>
        </View> : null}
        {error ? <Text accessibilityRole="alert">{error}</Text> : null}
        {!loading && !error && readable && users.length === 0 ? <Text>招待可能なユーザーがいません</Text> : null}
        <ScrollView style={styles.list}>
          {projectUnreadable ? null : users.map((user) => {
            const disabled = saving || joined.has(user.id);
            return <View key={user.id}><Checkbox.Item label={user.display_name || user.username}
              status={selected.includes(user.id) ? "checked" : "unchecked"} disabled={disabled}
              onPress={() => setSelected((previous) => previous.includes(user.id)
                ? previous.filter((id) => id !== user.id) : [...previous, user.id])} />
              {joined.has(user.id) ? <Text>参加済み</Text> : user.eligible === false ? <Text>{user.ineligible_reason || "プロジェクトへの参加権限がありません"}</Text> : null}
            </View>;
          })}
        </ScrollView>
      </Dialog.Content>
      <Dialog.Actions>
        <Button disabled={saving} onPress={() => setVisible(false)}>キャンセル</Button>
        <Button disabled={loading || saving || !readable || selected.length === 0 || hasIneligibleSelection} onPress={() => void invite()}>
          {detachRequested && attachedProjectId !== null ? "Projectを外して招待" : "招待"}
        </Button>
      </Dialog.Actions>
    </Dialog></Portal>
  </>;
}
const styles = StyleSheet.create({ list: { maxHeight: 320 } });
