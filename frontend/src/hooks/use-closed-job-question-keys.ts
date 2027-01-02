"use client";

import { useEffect, useMemo } from "react";
import useSWR from "swr";
import { jobsApi, jobsListKey } from "@/lib/jobs-api";
import { closedJobQuestionKeys } from "@/lib/job-question-reply";

const NONE: ReadonlySet<string> = new Set();

/**
 * 相談元のチャットに配送された Job の質問のうち、Job の現在状態から見てもう回答できない
 * もの（別画面で回答済み・指示の更新で取り消された・Job が終了した）の key。
 *
 * Job 一覧（Job パネルが読むものと同じ SWR key）を共有するので、追加の取得は発生しない。
 * 履歴に残る通知だけでは判断できない質問（作業セッションや Job API で回答した場合の
 * 取りこぼしなど）を補う。一覧に無い Job は判断せず、返信先のまま残す。
 */
export function useClosedJobQuestionKeys(
  originSessionId: string | null,
  event?: { type?: string } | null,
): ReadonlySet<string> {
  const jobs = useSWR(
    originSessionId ? jobsListKey({ originRef: originSessionId }) : null,
    () => jobsApi.list({ origin_ref: originSessionId ?? undefined, limit: "50", offset: "0" }),
    { refreshInterval: 15000 },
  );
  const mutateJobs = jobs.mutate;
  useEffect(() => {
    if (originSessionId && event?.type === "job.updated") void mutateJobs();
  }, [originSessionId, event, mutateJobs]);
  return useMemo(() => (jobs.data?.length ? closedJobQuestionKeys(jobs.data) : NONE), [jobs.data]);
}
