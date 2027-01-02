import { Suspense } from "react";
import { JobConversationPage } from "@/components/jobs/conversation/job-conversation-page";

export default async function OperationsJobConversationRoute({
  params,
}: {
  params: Promise<{ jobId: string }>;
}) {
  const { jobId } = await params;
  return (
    <Suspense fallback={<div className="p-6 text-sm text-muted-foreground">やり取りを読み込んでいます…</div>}>
      <JobConversationPage jobId={jobId} />
    </Suspense>
  );
}
