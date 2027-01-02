import React, { useCallback } from "react";
import { ScrollView, View } from "react-native";
import { useLocalSearchParams, useRouter } from "expo-router";
import { Button, Text, useTheme } from "react-native-paper";
import { ScreenHeader } from "../../../../components/screen-header";
import { JobCard } from "../../../../features/jobs/jobs-panel";
import { type Job } from "../../../../lib/jobs-api";
import { goBackOrReplace } from "../../../../lib/navigation";
import { useAuth } from "../../../../contexts/AuthContext";
import { fetchApiAtServerFingerprint } from "../../../../lib/api-client";
import { useResourceRead } from "../../../../features/resources/use-resource-read";
import { decodeId } from "../../../../features/resources/resource-display";
export default function ResourceJobScreen() {
  const router = useRouter();
  const theme = useTheme();
  const id = decodeId(useLocalSearchParams<{ jobId: string }>().jobId);
  const { user, authServerFingerprint } = useAuth();
  const loader = useCallback((server: string, signal: AbortSignal) =>
    fetchApiAtServerFingerprint<Job>(server, `/api/jobs/${encodeURIComponent(id)}`, { signal }), [id]);
  const { data: job, error, refresh: load } = useResourceRead(`${authServerFingerprint ?? ""}:${user?.user_id ?? ""}:${user?.role ?? ""}:job:${id}`, loader);
  return (
    <View style={{ flex: 1, backgroundColor: theme.colors.background }}>
      <ScreenHeader
        title="Job"
        onBack={() => goBackOrReplace(router, "/operations/resources")}
      />
      <ScrollView contentContainerStyle={{ padding: 16 }}>
        {error ? <Text accessibilityRole="alert">{error}</Text> : null}
        {job ? (
          <JobCard job={job} refresh={() => void load()} />
        ) : (
          <Button onPress={() => void load()}>再読み込み</Button>
        )}
      </ScrollView>
    </View>
  );
}
