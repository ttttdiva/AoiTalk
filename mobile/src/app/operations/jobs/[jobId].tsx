import React from "react";
import { useLocalSearchParams } from "expo-router";

import { decodeId } from "../../../features/resources/resource-display";
import { JobConversationScreen } from "../../../features/jobs/conversation/job-conversation-screen";

export default function OperationsJobConversationRoute() {
  const params = useLocalSearchParams<{ jobId: string; focus?: string }>();
  const jobId = decodeId(params.jobId);
  const focus = typeof params.focus === "string" && params.focus ? decodeId(params.focus) : null;
  return <JobConversationScreen jobId={jobId} focusParam={focus} />;
}
