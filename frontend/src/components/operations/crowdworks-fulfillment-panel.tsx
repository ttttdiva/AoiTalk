"use client";

import { AlertTriangle, CheckCircle2, Loader2, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { HelpPopover } from "@/components/ui/help-popover";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  FULFILLMENT_MAX_MATERIAL_CHARS,
  FULFILLMENT_MAX_NOTE_CHARS,
  FULFILLMENT_MAX_RECEIVED_MATERIALS,
  confirmCrowdWorksFulfillment,
  getCrowdWorksFulfillment,
  type CrowdWorksFulfillmentConditions,
  type CrowdWorksFulfillmentStatus,
} from "@/lib/crowdworks-fulfillment-api";
import { cn } from "@/lib/utils";
import { describeSettingsSaveError } from "@/components/settings/settings-connection";

/**
 * 受注後の開始前確認。制作の開始前確認が止めている理由と、人にしか確認できない前提
 * （顧客素材の受領・本人確認書類・契約上の納期）を記録するフォーム。AI はこの記録を作らない。
 */

/** CrowdWorks の受注案件か。API は受注済み、または受注 Job を持つ案件だけを扱う。 */
export function isCrowdWorksFulfillmentOpportunity(opportunity: {
  status?: string | null;
  source_url?: string | null;
  fulfillment_job_id?: unknown;
}): boolean {
  if (!String(opportunity.source_url ?? "").includes("crowdworks.jp")) return false;
  return opportunity.status === "contract_accepted"
    || (typeof opportunity.fulfillment_job_id === "string" && opportunity.fulfillment_job_id.trim() !== "");
}

const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "開始待ち",
  running: "実行中",
  waiting_human: "確認待ち",
  waiting_child: "子Jobの完了待ち",
  succeeded: "完了",
  failed: "失敗",
  cancelled: "中止",
};

const DEADLINE_SOURCE_LABELS: Record<string, string> = {
  listing_body: "案件詳細ページの記載",
  contract_page: "契約ページの記載",
  human: "人が入力",
};

/** この画面のフォームで解消できる止まり方。 */
const FORM_RESOLVABLE_CODES = new Set([
  "delivery_deadline_unconfirmed",
  "delivery_deadline_invalid",
  "delivery_deadline_passed",
  "materials_unconfirmed",
  "identity_documents_required",
]);

const BLOCKING_HINTS: Record<string, string> = {
  escrow_unconfirmed: "契約監視が仮払いの完了を確認すると解消します。",
  ai_use_forbidden: "AIで制作できない案件です。",
  personal_info_missing: "応募者プロフィールを入力すると解消します。",
  development_requirements_unresolved: "「開発開始前の必須確認」で要件を確認すると解消します。",
};

function formatDeadline(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.toLocaleString("ja-JP", {
    timeZone: "Asia/Tokyo", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
  })}（JST）`;
}

/** `<input type="date">` の値（JST の日付）。 */
function isoToDateInput(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Tokyo", year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
}

type FormState = {
  materialsConfirmed: boolean;
  identityConfirmed: boolean;
  receivedText: string;
  deadlineDate: string;
  deadlineNone: boolean;
  note: string;
};

const EMPTY_FORM: FormState = {
  materialsConfirmed: false, identityConfirmed: false, receivedText: "", deadlineDate: "", deadlineNone: false, note: "",
};

/** 既に記録された確認を初期値にする。日付は人が入力した納期だけを戻す（案件の記載で上書きしない）。 */
function formFromStatus(status: CrowdWorksFulfillmentStatus): FormState {
  const confirmation = status.confirmation;
  const deadline = status.conditions?.deadline;
  const received = confirmation?.received_materials ?? status.conditions?.materials?.received ?? [];
  return {
    materialsConfirmed: confirmation?.materials_confirmed === true,
    identityConfirmed: confirmation?.identity_confirmed === true,
    receivedText: received.join("\n"),
    deadlineDate: deadline?.source === "human" && deadline.delivery_deadline_at ? isoToDateInput(deadline.delivery_deadline_at) : "",
    deadlineNone: confirmation?.delivery_deadline_confirmed === true,
    note: confirmation?.note ?? "",
  };
}

function parseReceivedMaterials(text: string): { items: string[]; error: string | null } {
  const items: string[] = [];
  for (const line of text.split(/\r?\n/u)) {
    const value = line.trim();
    if (value && !items.includes(value)) items.push(value);
  }
  if (items.length > FULFILLMENT_MAX_RECEIVED_MATERIALS) {
    return { items, error: `受領済み素材は${FULFILLMENT_MAX_RECEIVED_MATERIALS}件までです（現在${items.length}件）。` };
  }
  const tooLong = items.find((item) => [...item].length > FULFILLMENT_MAX_MATERIAL_CHARS);
  if (tooLong) {
    return { items, error: `1件は${FULFILLMENT_MAX_MATERIAL_CHARS}文字までです（「${[...tooLong].slice(0, 20).join("")}…」）。` };
  }
  return { items, error: null };
}

function messageOf(error: unknown, fallback: string): string {
  return describeSettingsSaveError(error, fallback);
}

function Notice({ children, testId, tone = "error" }: { children: React.ReactNode; testId?: string; tone?: "error" | "success" | "warning" }) {
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      data-testid={testId}
      className={cn(
        "rounded-lg border px-3 py-2 text-sm",
        tone === "error" && "border-destructive/30 bg-destructive/10 text-destructive",
        tone === "success" && "border-emerald-500/40 bg-emerald-500/[0.06] text-emerald-900 dark:text-emerald-200",
        tone === "warning" && "border-amber-500/40 bg-amber-500/[0.06] text-amber-900 dark:text-amber-200",
      )}
    >
      {children}
    </div>
  );
}

function ConditionCell({ label, testId, status, children }: { label: string; testId: string; status?: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0 space-y-1 rounded-md border bg-background/60 p-2" data-testid={testId} data-status={status}>
      <p className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">{label}</p>
      {children}
    </div>
  );
}

function DeadlineCondition({ deadline }: { deadline: CrowdWorksFulfillmentConditions["deadline"] }) {
  const { status } = deadline;
  const headline = deadline.delivery_deadline_at
    ? formatDeadline(deadline.delivery_deadline_at)
    : status === "confirmed_none" ? "納期の定めなし（人が確認済み）"
      : status === "unconfirmed" ? "日付で確認できていません"
        : status === "invalid" ? "記録を解釈できません"
          : "—";
  const warning = status === "unconfirmed"
    ? "契約上の納期が日付で確認できていません。納期を入力するか、納期の定めが無いことを確認するまで、制作は始まりません。"
    : status === "passed" ? "納期を過ぎています。契約上の納期が変わっていれば、新しい納期を入力してください。"
      : status === "invalid" ? "納期の記録を解釈できません。納期を入力し直してください。"
        : null;
  return (
    <ConditionCell label="契約上の納期" testId="fulfillment-condition-deadline" status={status}>
      <p className="text-sm font-semibold">{headline}</p>
      {deadline.source ? <p className="text-[11px] text-muted-foreground">出典: {DEADLINE_SOURCE_LABELS[deadline.source] ?? deadline.source}</p> : null}
      {deadline.evidence ? <p className="whitespace-pre-wrap break-words text-[11px] text-muted-foreground">根拠: {deadline.evidence}</p> : null}
      {deadline.delivery_estimate ? <p className="text-[11px] text-muted-foreground">応募時の納期案: {deadline.delivery_estimate}</p> : null}
      {warning ? (
        <div
          data-testid="fulfillment-deadline-warning"
          className={cn(
            "flex items-start gap-1.5 rounded-md border px-2 py-1.5 text-xs font-medium",
            status === "unconfirmed"
              ? "border-amber-500/50 bg-amber-500/10 text-amber-900 dark:text-amber-200"
              : "border-destructive/40 bg-destructive/10 text-destructive",
          )}
        >
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
          <span>{warning}</span>
        </div>
      ) : null}
    </ConditionCell>
  );
}

function ConditionsGrid({ conditions }: { conditions: CrowdWorksFulfillmentConditions }) {
  const { ai_usage: aiUsage, materials, personal_info: personal } = conditions;
  return (
    <div className="grid gap-2 sm:grid-cols-2" data-testid="fulfillment-conditions">
      <DeadlineCondition deadline={conditions.deadline} />
      <ConditionCell label="AI利用条件" testId="fulfillment-condition-ai-usage" status={aiUsage.status}>
        <p className="text-sm font-semibold">
          {aiUsage.status === "allowed" ? "AIの利用が許可されています"
            : aiUsage.status === "forbidden" ? "AIの利用が禁止されています"
              : "AI利用の記載を確認できません"}
        </p>
        {aiUsage.evidence ? <p className="whitespace-pre-wrap break-words text-[11px] text-muted-foreground">根拠: {aiUsage.evidence}</p> : null}
      </ConditionCell>
      <ConditionCell label="顧客提供素材" testId="fulfillment-condition-materials" status={materials.confirmed ? "confirmed" : "unconfirmed"}>
        <p className="text-xs"><span className="font-semibold">必要な素材: </span>{(materials.required ?? []).length > 0 ? (materials.required ?? []).join("、") : "検出されていません"}</p>
        <p className="text-xs"><span className="font-semibold">人が登録した受領済み素材: </span>{(materials.received ?? []).length > 0 ? (materials.received ?? []).join("、") : "なし"}</p>
        <p className="text-xs"><span className="font-semibold">受領確認: </span>{materials.confirmed ? "確認済み" : "未確認"}</p>
      </ConditionCell>
      <ConditionCell label="本人情報" testId="fulfillment-condition-personal-info" status={personal.required ? "required" : "not_required"}>
        <p className="text-xs"><span className="font-semibold">必要な項目: </span>{personal.required ? ((personal.items ?? []).length > 0 ? (personal.items ?? []).join("、") : "あり（項目の特定なし）") : "不要"}</p>
        <p className="text-xs"><span className="font-semibold">応募者プロフィール: </span>{personal.profile_present ? "入力済み" : "未入力"}</p>
        <p className="text-[11px] text-muted-foreground">プロフィールの本文はここに表示しません。</p>
      </ConditionCell>
    </div>
  );
}

function CheckField({ id, testId, checked, disabled, onChange, label, hint }: {
  id: string; testId: string; checked: boolean; disabled?: boolean; onChange: (value: boolean) => void; label: string; hint?: string;
}) {
  return (
    <div className="flex items-start gap-2">
      <Checkbox
        id={id}
        data-testid={testId}
        checked={checked}
        disabled={disabled}
        onCheckedChange={(value) => onChange(value === true)}
        className="mt-0.5"
      />
      <label htmlFor={id} className="min-w-0 cursor-pointer text-xs leading-5">
        <span className="font-medium">{label}</span>
        {hint ? <span className="block text-[11px] text-muted-foreground">{hint}</span> : null}
      </label>
    </div>
  );
}

export function CrowdWorksFulfillmentPanel({ opportunityId, reloadKey }: {
  opportunityId: string;
  /** 案件詳細が再読込されたとき、受注後の状態も読み直すための値。 */
  reloadKey?: string;
}) {
  const [status, setStatus] = useState<CrowdWorksFulfillmentStatus | null>(null);
  const [hidden, setHidden] = useState(false);
  const [loadError, setLoadError] = useState<Error | null>(null);
  const [retryToken, setRetryToken] = useState(0);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitResult, setSubmitResult] = useState<{ message: string; resumed: boolean; reloadFailed: boolean } | null>(null);
  const dirtyRef = useRef(false);
  const submittingRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        const next = await getCrowdWorksFulfillment(opportunityId, controller.signal);
        if (controller.signal.aborted) return;
        setLoadError(null);
        if (next === null) {
          setHidden(true);
          setStatus(null);
          return;
        }
        setHidden(false);
        setStatus(next);
        // 入力中の内容は、背景の再読込で上書きしない。
        if (!dirtyRef.current) setForm(formFromStatus(next));
      } catch (error) {
        if (controller.signal.aborted) return;
        setLoadError(error instanceof Error ? error : new Error("受注後の状態を取得できませんでした"));
      }
    })();
    return () => controller.abort();
  }, [opportunityId, reloadKey, retryToken]);

  if (hidden) return null;

  if (!status) {
    return (
      <Card size="sm" data-testid="crowdworks-fulfillment-panel" data-state={loadError ? "error" : "loading"}>
        <CardHeader className="border-b border-border/70">
          <CardTitle className="text-sm">受注後の開始前確認</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 pt-3">
          {loadError ? (
            <>
              <Notice testId="fulfillment-load-error">取得できませんでした。{describeSettingsSaveError(loadError, "")}</Notice>
              <Button type="button" size="sm" variant="outline" onClick={() => { setLoadError(null); setRetryToken((value) => value + 1); }}>
                <RefreshCw className="size-3.5" /> 再取得
              </Button>
            </>
          ) : (
            <p className="flex items-center gap-2 text-xs text-muted-foreground" data-testid="fulfillment-loading">
              <Loader2 className="size-3.5 animate-spin" /> 読み込み中…
            </p>
          )}
        </CardContent>
      </Card>
    );
  }

  const conditions = status.conditions ?? null;
  const blocking = status.blocking ?? [];
  const active = status.status === "contract_accepted";
  const hasDate = form.deadlineDate.trim() !== "";
  const received = parseReceivedMaterials(form.receivedText);
  const canSubmit = active && !submitting && received.error === null && form.note.length <= FULFILLMENT_MAX_NOTE_CHARS;
  const jobStatus = status.fulfillment_job_status ?? null;
  const preflight = status.preflight ?? null;

  const update = (patch: Partial<FormState>) => {
    dirtyRef.current = true;
    setForm((current) => ({ ...current, ...patch }));
  };

  const submit = async () => {
    if (submittingRef.current || !canSubmit) return;
    submittingRef.current = true;
    setSubmitting(true);
    setSubmitError(null);
    setSubmitResult(null);
    try {
      const result = await confirmCrowdWorksFulfillment(opportunityId, {
        materials_confirmed: form.materialsConfirmed,
        identity_confirmed: form.identityConfirmed,
        delivery_deadline_confirmed: hasDate ? false : form.deadlineNone,
        delivery_deadline_at: hasDate ? form.deadlineDate.trim() : null,
        received_materials: received.items,
        note: form.note.trim(),
        resume_job: true,
      });
      // 記録は済んだので、状態を読み直す。読み直せなくても記録の成功は取り消さない。
      let refreshed: CrowdWorksFulfillmentStatus | null = null;
      let reloadFailed = false;
      try {
        refreshed = await getCrowdWorksFulfillment(opportunityId);
        reloadFailed = refreshed === null;
      } catch {
        reloadFailed = true;
      }
      if (!mountedRef.current) return;
      dirtyRef.current = false;
      if (refreshed) {
        setStatus(refreshed);
        setForm(formFromStatus(refreshed));
      }
      const stillBlocked = refreshed ? (refreshed.blocking ?? []).length > 0 : true;
      setSubmitResult({
        resumed: result.resumed === true,
        reloadFailed,
        message: result.resumed === true
          ? "記録して続行しました"
          : stillBlocked ? "記録しました。まだ止まっている項目があります" : "記録しました。止まっている項目はありません",
      });
    } catch (error) {
      if (mountedRef.current) setSubmitError(messageOf(error, "確認を記録できませんでした"));
    } finally {
      submittingRef.current = false;
      if (mountedRef.current) setSubmitting(false);
    }
  };

  return (
    <Card
      size="sm"
      className={cn(blocking.length > 0 ? "border-amber-500/40 bg-amber-500/[0.03]" : "border-primary/30 bg-primary/[0.03]")}
      data-testid="crowdworks-fulfillment-panel"
      data-state="ready"
    >
      <CardHeader className="border-b border-border/70">
        <CardTitle className="inline-flex items-center gap-1 text-sm">
          受注後の開始前確認
          <HelpPopover label="受注後の開始前確認">
            受注後、制作を始める前に、納期・AI利用条件・顧客提供素材・本人情報を確認します。顧客素材の受領、本人確認書類、契約上の納期は人にしか確認できないため、ここに記録してください。AIはこの記録を作りません。
          </HelpPopover>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 pt-3">
        {loadError ? <Notice testId="fulfillment-load-error">最新の状態を取得できませんでした。{describeSettingsSaveError(loadError, "")}</Notice> : null}

        <section className="space-y-2" data-testid="fulfillment-state">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="font-semibold">受注Jobの状態:</span>
            <span data-testid="fulfillment-job-status" data-status={jobStatus ?? ""}>
              {status.fulfillment_job_id
                ? `${JOB_STATUS_LABELS[jobStatus ?? ""] ?? jobStatus ?? "状態不明"}${jobStatus && JOB_STATUS_LABELS[jobStatus] ? `（${jobStatus}）` : ""}`
                : "受注Jobはまだ作成されていません"}
            </span>
          </div>
          {!active ? (
            <Notice tone="warning" testId="fulfillment-not-active">
              この案件は受注済みの状態ではありません（{status.status ?? "状態不明"}）。確認の記録はできません。
            </Notice>
          ) : null}
          {status.awaiting_human ? (
            <div className="rounded-md border border-primary/30 bg-background/70 p-2 text-xs" data-testid="fulfillment-awaiting-human">
              <p className="font-semibold">受注Jobが確認待ちです</p>
              <p className="mt-1 whitespace-pre-wrap break-words text-muted-foreground">{status.awaiting_human.question}</p>
              <p className="mt-1 text-muted-foreground">下のフォームで前提を記録し、止まっている項目が無くなると、Jobを「続行」させます。</p>
            </div>
          ) : null}
          <div className="rounded-md border bg-background/60 p-2" data-testid="fulfillment-blocking" data-count={blocking.length}>
            <p className="text-xs font-semibold">いま止まっている理由</p>
            {blocking.length > 0 ? (
              <ul className="mt-1 space-y-1.5 text-xs leading-5">
                {blocking.map((item) => (
                  <li key={`${item.code}:${item.message}`} data-code={item.code} className="flex gap-1.5">
                    <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-amber-600" />
                    <span className="min-w-0">
                      <span className="break-words">{item.message}</span>
                      <span className="block text-[11px] text-muted-foreground">
                        {FORM_RESOLVABLE_CODES.has(item.code)
                          ? "下のフォームで記録すると解消できます。"
                          : BLOCKING_HINTS[item.code] ?? "この画面では解消できません。"}
                      </span>
                    </span>
                  </li>
                ))}
              </ul>
            ) : conditions ? (
              <p className="mt-1 flex items-center gap-1.5 text-xs" data-testid="fulfillment-blocking-empty">
                <CheckCircle2 className="size-3.5 text-emerald-600" /> 前提は揃っています
              </p>
            ) : (
              <p className="mt-1 text-xs text-muted-foreground" data-testid="fulfillment-blocking-unknown">
                現在の開始前確認の結果を計算できませんでした。
              </p>
            )}
          </div>
          {preflight ? (
            <p className="text-[11px] text-muted-foreground" data-testid="fulfillment-preflight">
              最後の開始前確認: {preflight.passed ? "通過" : "停止"}
              {preflight.checked_at ? `（${formatDeadline(preflight.checked_at)}）` : ""}
            </p>
          ) : null}
          {status.fulfillment_blocked_reason ? (
            <p className="text-[11px] text-muted-foreground" data-testid="fulfillment-blocked-reason">
              Jobが止まった理由の記録: <code>{status.fulfillment_blocked_reason}</code>
            </p>
          ) : null}
        </section>

        {conditions ? <ConditionsGrid conditions={conditions} /> : null}

        <form
          className="space-y-3 rounded-md border bg-background/60 p-3"
          data-testid="fulfillment-confirm-form"
          onSubmit={(event) => { event.preventDefault(); void submit(); }}
        >
          <p className="text-xs font-semibold">人が確認した前提を記録</p>
          <CheckField
            id={`fulfillment-materials-${opportunityId}`}
            testId="fulfillment-materials-confirmed"
            checked={form.materialsConfirmed}
            disabled={!active || submitting}
            onChange={(value) => update({ materialsConfirmed: value })}
            label="顧客素材を受領した"
          />
          <CheckField
            id={`fulfillment-identity-${opportunityId}`}
            testId="fulfillment-identity-confirmed"
            checked={form.identityConfirmed}
            disabled={!active || submitting}
            onChange={(value) => update({ identityConfirmed: value })}
            label="本人確認書類など本人情報を用意した"
          />
          <div className="space-y-1">
            <label htmlFor={`fulfillment-received-${opportunityId}`} className="text-xs font-medium">受領済み素材（1行に1件）</label>
            <Textarea
              id={`fulfillment-received-${opportunityId}`}
              data-testid="fulfillment-received-materials"
              value={form.receivedText}
              disabled={!active || submitting}
              rows={3}
              placeholder={"例: ロゴ画像（共有フォルダ/logo.png）\n例: 原稿テキスト（メール添付）"}
              aria-invalid={received.error ? true : undefined}
              onChange={(event) => update({ receivedText: event.target.value })}
            />
            <p className={cn("text-[11px]", received.error ? "text-destructive" : "text-muted-foreground")} data-testid="fulfillment-received-hint">
              {received.error ?? `${received.items.length} / ${FULFILLMENT_MAX_RECEIVED_MATERIALS}件（1件${FULFILLMENT_MAX_MATERIAL_CHARS}文字まで）。名称や保管場所のメモを書きます。`}
            </p>
          </div>
          <div className="space-y-1">
            <label htmlFor={`fulfillment-deadline-${opportunityId}`} className="text-xs font-medium">契約上の納期</label>
            <Input
              id={`fulfillment-deadline-${opportunityId}`}
              data-testid="fulfillment-deadline-date"
              type="date"
              value={form.deadlineDate}
              disabled={!active || submitting}
              className="max-w-48"
              onChange={(event) => update({ deadlineDate: event.target.value })}
            />
            <p className="text-[11px] text-muted-foreground">日付だけ入力した場合は、その日の終わり（JST）を納期として記録します。</p>
          </div>
          <CheckField
            id={`fulfillment-deadline-none-${opportunityId}`}
            testId="fulfillment-deadline-confirmed"
            checked={!hasDate && form.deadlineNone}
            disabled={!active || submitting || hasDate}
            onChange={(value) => update({ deadlineNone: value })}
            label="納期の定めが無い（相談）ことを確認した"
            hint={hasDate ? "納期の日付を入力しているため不要です。" : undefined}
          />
          <div className="space-y-1">
            <label htmlFor={`fulfillment-note-${opportunityId}`} className="text-xs font-medium">メモ</label>
            <Textarea
              id={`fulfillment-note-${opportunityId}`}
              data-testid="fulfillment-note"
              value={form.note}
              disabled={!active || submitting}
              rows={2}
              maxLength={FULFILLMENT_MAX_NOTE_CHARS}
              onChange={(event) => update({ note: event.target.value })}
            />
            <p className="text-[11px] text-muted-foreground">{form.note.length} / {FULFILLMENT_MAX_NOTE_CHARS}文字</p>
          </div>

          {submitError ? <Notice testId="fulfillment-confirm-error">{submitError}</Notice> : null}
          {submitResult ? (
            <Notice tone="success" testId="fulfillment-confirm-result">
              {submitResult.message}
              {submitResult.reloadFailed ? "（最新の状態は再取得できませんでした。「経過・詳細を再読込」で確認してください）" : ""}
            </Notice>
          ) : null}

          <Button type="submit" size="sm" disabled={!canSubmit} data-testid="fulfillment-confirm-submit">
            {submitting ? <><Loader2 className="size-3.5 animate-spin" /> 記録中…</> : "確認を記録して続行"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
