import React, { useEffect, useState } from "react";
import { ScrollView, View } from "react-native";
import {
  ActivityIndicator,
  Button,
  Checkbox,
  Dialog,
  IconButton,
  Portal,
  Text,
  TextInput,
} from "react-native-paper";
import { agentApi, type AgentRecord } from "../lib/agents-api";
import {
  MAX_TASK_AGENT_ASSIGNEES,
  normalizeTaskAgentAssignees,
  taskAgentAssigneeKey,
  type TaskAgentAssignee,
  isEffectiveTaskAssignment,
} from "../lib/task-agent-assignees";
import type { useTaskRegisteredAgents } from "../lib/use-task-registered-agents";
import type { TaskAssigneeCandidate } from "../types/api";

export function TaskAssigneeDialog({
  visible,
  onDismiss,
  server,
  online,
  humans,
  humanIds,
  agents,
  registered,
  onHumansChange,
  onAgentsChange,
}: {
  visible: boolean;
  onDismiss: () => void;
  server: string | null;
  online: boolean;
  humans: TaskAssigneeCandidate[];
  humanIds: string[];
  agents: TaskAgentAssignee[];
  registered: ReturnType<typeof useTaskRegisteredAgents>;
  onHumansChange: (ids: string[]) => void;
  onAgentsChange: (values: TaskAgentAssignee[]) => void;
}) {
  const [candidates, setCandidates] = useState<AgentRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [source, setSource] = useState("dot");
  const [workerId, setWorkerId] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    setCandidates([]);
    setLoadFailed(false);
    if (!visible || !online || !server || !registered.canManage) {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    void agentApi
      .list(server, controller.signal)
      .then(({ agents: rows }) => {
        if (!controller.signal.aborted)
          setCandidates(rows.filter((row) => row.state !== "retired"));
      })
      .catch(() => {
        if (!controller.signal.aborted) setLoadFailed(true);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [visible, online, server, registered.canManage]);

  const updateAgents = (next: TaskAgentAssignee[]) => {
    try {
      onAgentsChange(normalizeTaskAgentAssignees(next));
      setError("");
      return true;
    } catch {
      setError("エージェントの識別元・ID・表示名を確認してください");
      return false;
    }
  };
  if (!visible) return null;
  return (
    <Portal>
      <Dialog visible={visible} onDismiss={onDismiss}>
        <Dialog.Title>担当</Dialog.Title>
        <Dialog.ScrollArea>
          <ScrollView
            keyboardShouldPersistTaps="handled"
            style={{ maxHeight: 440 }}
          >
            <Text variant="titleSmall">人間の担当</Text>
            <Checkbox.Item
              label="未設定"
              status={humanIds.length === 0 ? "checked" : "unchecked"}
              onPress={() => onHumansChange([])}
            />
            {humans.map((human) => (
              <Checkbox.Item
                key={human.user_id}
                label={human.display_name || human.username || human.user_id}
                status={
                  humanIds.includes(human.user_id) ? "checked" : "unchecked"
                }
                onPress={() =>
                  onHumansChange(
                    humanIds.includes(human.user_id)
                      ? humanIds.filter((id) => id !== human.user_id)
                      : [...humanIds, human.user_id],
                  )
                }
              />
            ))}
            <Text variant="titleSmall">エージェントの担当</Text>
            {!registered.verified && <Text>{registered.projection ? "保存済みの登録担当です。変更にはオンライン確認が必要です。" : online ? "登録担当を確認中、または取得できません" : "登録担当はオンラインで確認してください"}</Text>}
            {registered.failed && <Button onPress={registered.reload}>登録担当を再読み込み</Button>}
            {registered.projection?.truncated && <Text>登録担当が多いため一部のみ表示しています</Text>}
            {registered.projection?.assignments.map((row) => (
              <View key={row.id} style={{ flexDirection: "row", alignItems: "center" }}>
                <View style={{ flex: 1 }}>
                  <Text>{row.display_name}</Text>
                  <Text variant="bodySmall">{row.agent_id}</Text>
                  <Text variant="bodySmall">{row.assignment_role}{!isEffectiveTaskAssignment(row) ? "（有効期間外）" : ""}</Text>
                  {(row.active_from || row.active_until) && <Text variant="bodySmall">{row.active_from || "開始指定なし"} ～ {row.active_until || "終了指定なし"}</Text>}
                </View>
                {registered.canManage && <IconButton icon="close" disabled={registered.saving} accessibilityLabel={`${row.display_name}の${row.assignment_role}担当を外す`} onPress={() => { void registered.revoke(row.agent_id, row.id).then((ok) => { if (!ok) setError("保存結果を確認してください。自動再送はしていません。"); }); }} />}
              </View>
            ))}
            {agents.map((agent) => (
              <View
                key={taskAgentAssigneeKey(agent)}
                style={{ flexDirection: "row", alignItems: "center" }}
              >
                <View style={{ flex: 1 }}>
                  <Text>{agent.display_name}</Text>
                  <Text variant="bodySmall">
                    {agent.source}: {agent.id}
                  </Text>
                </View>
                <IconButton
                  icon="close"
                  accessibilityLabel={`${agent.display_name}の担当を外す`}
                  onPress={() =>
                    updateAgents(
                      agents.filter(
                        (row) =>
                          taskAgentAssigneeKey(row) !==
                          taskAgentAssigneeKey(agent),
                      ),
                    )
                  }
                />
              </View>
            ))}
            {loading ? (
              <ActivityIndicator accessibilityLabel="エージェント候補を取得中" />
            ) : null}
            {loadFailed ? (
              <Text>登録エージェント候補を取得できません</Text>
            ) : null}
            {registered.canManage && candidates.map((agent) => {
              const hasOwner = registered.projection?.assignments.some((row) => row.agent_id === agent.id && row.assignment_role === "owner");
              return <Button key={agent.id} disabled={registered.saving || hasOwner} onPress={() => { void registered.assign(agent.id).then((ok) => { if (!ok) setError("保存結果を確認してください。自動再送はしていません。"); }); }}>
                {agent.display_name}{hasOwner ? "（owner設定済み）" : "を担当にする"}
              </Button>;
            })}
            <Text variant="titleSmall">外部エージェント</Text>
            <TextInput
              label="識別元"
              accessibilityLabel="識別元"
              value={source}
              onChangeText={setSource}
              maxLength={64}
              autoCapitalize="none"
            />
            <TextInput
              label="エージェントID"
              accessibilityLabel="エージェントID"
              value={workerId}
              onChangeText={value => setWorkerId(Array.from(value).slice(0, 512).join(""))}
              autoCapitalize="none"
            />
            <TextInput
              label="表示名"
              accessibilityLabel="表示名"
              value={name}
              onChangeText={value => setName(Array.from(value).slice(0, 160).join(""))}
            />
            <Button
              disabled={
                agents.length >= MAX_TASK_AGENT_ASSIGNEES ||
                !source.trim() ||
                !workerId.trim() ||
                !name.trim()
              }
              onPress={() => {
                if (source.trim() === "aoitalk") {
                  setError("登録エージェントは候補から選択してください");
                  return;
                }
                if (
                  updateAgents([
                    ...agents,
                    { source, id: workerId, display_name: name },
                  ])
                ) {
                  setWorkerId("");
                  setName("");
                }
              }}
            >
              担当を追加
            </Button>
            {error ? <Text accessibilityRole="alert">{error}</Text> : null}
          </ScrollView>
        </Dialog.ScrollArea>
        <Dialog.Actions>
          <Button onPress={onDismiss}>閉じる</Button>
        </Dialog.Actions>
      </Dialog>
    </Portal>
  );
}
