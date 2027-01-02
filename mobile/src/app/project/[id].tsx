import { workspacePalette } from "../../components/workspace-palette";
import { ProjectExecutionPanel } from "../../features/tasks/project-execution-panel";
import { RepositoryPicker } from "../../components/apps/repository-picker";
import { repositoryReads, type Read, type Repository } from "../../repositories/repository-reads";
import { useNetworkStore } from "../../stores/network";
import React, { useCallback, useState } from 'react';
import { Alert, ScrollView, StyleSheet, View } from 'react-native';
import { useFocusEffect, useLocalSearchParams, useRouter } from 'expo-router';
import { goBackOrReplace } from "../../lib/navigation";
import {
  Button,
  Dialog,
  Portal,
  Surface,
  Switch,
  Text,
  TextInput,
} from 'react-native-paper';
import { ProjectColorPicker } from '../../components/project-color-picker';
import { ScreenHeader } from '../../components/screen-header';
import { EmptyState, ErrorState, LoadingState } from '../../components/screen-primitives';
import { useAuth } from '../../contexts/AuthContext';
import {
  getProjectColor,
  DEFAULT_PROJECT_COLOR,
  normalizeProjectColor,
} from '../../lib/project-colors';
import { getProjectCapabilities, projectApi } from '../../lib/project-api';
import { taskApi } from '../../lib/task-api';
import type {
  Project,
  ProjectMember,
  ProjectNotificationSetting,
  ProjectStorageUsage,
} from '../../types/api';

export default function ProjectDetailScreen() {
  const router = useRouter();
  const { id } = useLocalSearchParams<{ id: string }>();
  const { user, isAuthenticated } = useAuth();
  const online = useNetworkStore(state => state.connected ?? state.online);
  const actor = React.useRef(user?.user_id); actor.current = user?.user_id;
  const [repositories, setRepositories] = useState<Read<Repository[]>>({state: "unavailable", data: null});
  const [repositoryId, setRepositoryId] = useState<string | null>(null);
  const [project, setProject] = useState<Project | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [members, setMembers] = useState<ProjectMember[]>([]);
  const [usage, setUsage] = useState<ProjectStorageUsage | null>(null);
  const [notifications, setNotifications] = useState<ProjectNotificationSetting | null>(null);
  const [dialogVisible, setDialogVisible] = useState(false);
  const [saving, setSaving] = useState(false);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [color, setColor] = useState(DEFAULT_PROJECT_COLOR);
  const [allowJoinRequests, setAllowJoinRequests] = useState(false);
  const [storageQuotaMb, setStorageQuotaMb] = useState('');
  const capabilities = project ? getProjectCapabilities(project, user) : null;
  const canManageSettings = capabilities?.canManageSettings === true;

  const load = useCallback(async () => {
    if (!id) return;
    setLoading(true);
    setLoadError(null);
    try {
      const [nextProject, nextMembers, nextUsage, nextNotifications] = await Promise.all([
        projectApi.get(id),
        projectApi.listMembers(id),
        projectApi.getStorageUsage(id),
        taskApi.getNotificationSettings(id),
      ]);
      setProject(nextProject);
      setRepositoryId(typeof nextProject.metadata?.repository_id === "string" ? nextProject.metadata.repository_id : null);
      setMembers(nextMembers);
      setUsage(nextUsage);
      setNotifications(nextNotifications);
      setName(nextProject.name);
      setDescription(nextProject.description ?? '');
      setColor(getProjectColor(nextProject));
      setAllowJoinRequests(Boolean(nextProject.allow_join_requests));
      setStorageQuotaMb(
        nextProject.storage_quota_mb != null ? String(nextProject.storage_quota_mb) : '',
      );
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : 'Projectの読み込みに失敗しました。');
    } finally {
      setLoading(false);
    }
  }, [id]);

  useFocusEffect(
    useCallback(() => {
      void load();
    }, [load]),
  );

  React.useEffect(() => { let active = true; setRepositories({state: "unavailable", data: null}); if (isAuthenticated) void repositoryReads.list().then(result => { if (active) setRepositories(result); }); return () => { active = false; }; }, [user?.user_id, isAuthenticated, online]);
  const canEditRepository = !!project && project.owner_id === user?.user_id;
  const handleSave = async () => {
    if (!id || !name.trim() || !canManageSettings || !online || !isAuthenticated || (canEditRepository && repositories.state !== "fresh")) return;
    setSaving(true);
    try {
      if (canEditRepository) { const requestedActor = user?.user_id; const current = await repositoryReads.list(); if (current.state !== "fresh") setRepositories(current); if (actor.current !== requestedActor || current.state !== "fresh" || (repositoryId && !current.data.some(r => r.id === repositoryId && r.owner_user_id === user?.user_id))) throw new Error("リポジトリを確認できません"); }
      const updated = await projectApi.update(id, {
        name: name.trim(),
        description: description.trim() || null,
        project_metadata: {
          ...(project?.metadata ?? {}),
          color: normalizeProjectColor(color),
          ...(canEditRepository ? { repository_id: repositoryId, repo_path: null } : {}),
        },
        allow_join_requests: allowJoinRequests,
        storage_quota_mb: storageQuotaMb.trim() ? Number(storageQuotaMb) : undefined,
      });
      setProject(updated);
      setDialogVisible(false);
      await load();
    } catch (error) {
      Alert.alert('Project', error instanceof Error ? error.message : 'Update failed');
    } finally {
      setSaving(false);
    }
  };

  return (
    <View style={styles.container}>
      <ScreenHeader
        title={project?.name || 'Project'}
        subtitle={project?.slug || undefined}
        onBack={() => goBackOrReplace(router, '/projects')}
        right={
          canManageSettings ? (
            <Button
              compact
              mode="outlined"
              textColor="#89b4fa"
              contentStyle={styles.headerButtonContent}
              accessibilityLabel="プロジェクトを編集"
              onPress={() => setDialogVisible(true)}
            >
              Edit
            </Button>
          ) : null
        }
      />

      <ScrollView contentContainerStyle={styles.content}>
        {loading && !project ? <LoadingState label="Projectを読み込み中…" /> : null}
        {!loading && loadError && !project ? (
          <ErrorState
            message={loadError}
            action={
              <Button mode="outlined" onPress={() => void load()}>
                Retry
              </Button>
            }
          />
        ) : null}
        {!loading && !loadError && !project ? (
          <EmptyState message="Projectが見つかりません。" />
        ) : null}
        {project ? <>
        <ProjectExecutionPanel key={project.id} projectId={project.id} online={Boolean(online && isAuthenticated)}
          onOpenTask={taskId => router.push({ pathname: "/(tabs)/tasks/[taskId]", params: { taskId } })}
          onOpenJob={jobId => router.push({ pathname: "/operations/resources/job/[jobId]", params: { jobId } })}
          onOpenConversation={jobId => router.push({ pathname: "/operations/jobs/[jobId]", params: { jobId } })} />
        <Surface style={styles.card} elevation={0}>
          <Text style={styles.cardTitle}>Overview</Text>
          <Text style={styles.bodyText}>{project?.description || 'No description'}</Text>
          <View style={styles.colorRow}>
            <View
              style={[
                styles.colorDot,
                { backgroundColor: getProjectColor(project) },
              ]}
            />
            <Text style={styles.metaText}>Color: {getProjectColor(project)}</Text>
          </View>
          <Text style={styles.metaText}>
            Join requests: {project?.allow_join_requests ? 'Enabled' : 'Disabled'}
          </Text>
          <Text style={styles.metaText}>Quota: {project?.storage_quota_mb ?? 0} MB</Text>
          <Text style={styles.metaText}>Used: {project?.storage_used_mb?.toFixed(2) ?? '0.00'} MB</Text>
        </Surface>

        <Surface style={styles.card} elevation={0}>
          <Text style={styles.cardTitle}>Storage</Text>
          <Text style={styles.metaText}>Used: {usage?.usage?.total_mb?.toFixed(2) || '0.00'} MB</Text>
          <Text style={styles.metaText}>Files: {usage?.usage?.file_count ?? 0}</Text>
          <Text style={styles.metaText}>Folders: {usage?.usage?.directory_count ?? 0}</Text>
        </Surface>

        <Surface style={styles.card} elevation={0}>
          <Text style={styles.cardTitle}>Notifications</Text>
          <Text style={styles.metaText}>
            Webhook: {notifications?.discord_webhook_url ? 'Configured' : 'Not set'}
          </Text>
          <Text style={styles.metaText}>
            Default reminders: {(notifications?.default_reminder_offsets || []).join(', ') || 'None'}
          </Text>
          <Text style={styles.metaText}>
            Overdue alerts: {notifications?.notify_overdue ? 'Enabled' : 'Disabled'}
          </Text>
          {canManageSettings ? (
            <Button mode="outlined" textColor="#89b4fa" onPress={() => router.push('/(tabs)/settings/connection')}>
              Open Notification Settings
            </Button>
          ) : null}
        </Surface>

        <Surface style={styles.card} elevation={0}>
          <Text style={styles.cardTitle}>Members</Text>
          {members.map((member) => (
            <View key={member.id} style={styles.memberRow}>
              <Text style={styles.memberName}>
                {member.display_name || member.username || member.user_id}
              </Text>
              <Text style={styles.memberRole}>{member.role || 'member'}</Text>
            </View>
          ))}
          {members.length === 0 ? <Text style={styles.bodyText}>No members listed.</Text> : null}
        </Surface>
        </> : null}
      </ScrollView>

      <Portal>
        <Dialog
          visible={dialogVisible && canManageSettings}
          onDismiss={() => setDialogVisible(false)}
          style={styles.dialog}
        >
          <Dialog.Title style={styles.dialogTitle}>Edit Project</Dialog.Title>
          <Dialog.Content>
            <TextInput
              label="Name"
              value={name}
              onChangeText={setName}
              mode="outlined"
              style={styles.input}
              disabled={!canManageSettings}
            />
            <TextInput
              label="Description"
              value={description}
              onChangeText={setDescription}
              mode="outlined"
              multiline
              style={styles.input}
              disabled={!canManageSettings}
            />
            {canEditRepository ? <RepositoryPicker repositories={(repositories.data ?? []).filter(r => r.owner_user_id === user?.user_id)} value={repositoryId} onChange={setRepositoryId} disabled={!online || repositories.state !== "fresh"} /> : null}
            <ProjectColorPicker
              value={color}
              onChange={setColor}
            />
            <TextInput
              label="Storage Quota (MB)"
              value={storageQuotaMb}
              onChangeText={setStorageQuotaMb}
              mode="outlined"
              keyboardType="numeric"
              style={styles.input}
              disabled={!canManageSettings}
            />
            <View style={styles.switchRow}>
              <Text style={styles.switchLabel}>Allow Join Requests</Text>
              <Switch
                value={allowJoinRequests}
                onValueChange={setAllowJoinRequests}
                disabled={!canManageSettings}
              />
            </View>
          </Dialog.Content>
          <Dialog.Actions>
            <Button textColor={workspacePalette.muted} onPress={() => setDialogVisible(false)}>
              Cancel
            </Button>
            <Button
              textColor="#7c3aed"
              onPress={() => void handleSave()}
              disabled={saving || !name.trim() || !canManageSettings || !online || !isAuthenticated || (canEditRepository && repositories.state !== "fresh")}
            >
              Save
            </Button>
          </Dialog.Actions>
        </Dialog>
      </Portal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: workspacePalette.background },
  content: { padding: 16, gap: 12, paddingBottom: 32 },
  card: { backgroundColor: workspacePalette.surface, borderRadius: 12, padding: 16 },
  cardTitle: { color: '#7c3aed', fontSize: 13, fontWeight: '700', marginBottom: 10 },
  bodyText: { color: workspacePalette.text, fontSize: 13, lineHeight: 19 },
  metaText: { color: workspacePalette.muted, fontSize: 13, marginBottom: 6 },
  colorRow: { flexDirection: 'row', alignItems: 'center', gap: 8, marginTop: 10 },
  colorDot: {
    width: 14,
    height: 14,
    borderRadius: 7,
    borderWidth: 1,
    borderColor: workspacePalette.text,
  },
  memberRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    paddingVertical: 6,
    borderBottomWidth: 1,
    borderBottomColor: workspacePalette.raised,
  },
  memberName: { color: workspacePalette.text, fontSize: 13, flex: 1 },
  memberRole: { color: '#89b4fa', fontSize: 12, marginLeft: 8 },
  dialog: { backgroundColor: workspacePalette.surface },
  dialogTitle: { color: workspacePalette.text },
  headerButtonContent: { minHeight: 44, paddingHorizontal: 8 },
  input: { marginBottom: 12 },
  switchRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginTop: 4,
  },
  switchLabel: { color: workspacePalette.text, fontSize: 14 },
});
