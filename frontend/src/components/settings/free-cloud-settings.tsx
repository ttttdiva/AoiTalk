"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { HelpPopover } from "@/components/ui/help-popover";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { isFreeCloudProvider } from "@/lib/free-cloud-providers";

/** `FreeCloudProviderState` of src/llm/free_cloud_providers.py `setup_state` (never contains a key). */
export type FreeCloudState = {
  provider: string;
  label: string;
  key_required: boolean;
  key_configured: boolean | null;
  available: boolean;
  reason: string | null;
  limits: string;
  signup_url: string;
  steps: string;
  enabled: boolean;
  needs_account_id: boolean;
  account_configured: boolean | null;
  confirm_text: string;
  free_plan_confirmed: boolean | null;
  connection_verified: boolean | null;
  prompt_may_be_used: boolean;
  substitutes: boolean;
  credit_budget?: { balance_usd: string | null; used_or_reserved_usd: string | null; limit_usd: string } | null;
};

const endpoint = "/api/python-proxy/llm/free-cloud";
export const FREE_CLOUD_KEY_SAVED_EVENT = "free-cloud-key-saved";
export const freeCloudReasonText: Record<string, string> = {
  disabled_by_owner: "無効です（下のチェックで有効にできます）",
  key_not_configured: "API キー未設定のため無効（設定すると使えます）",
  account_id_not_configured: "アカウント ID 未設定のため無効",
  free_plan_disabled: "無料枠利用がOFFのため無効",
  free_plan_not_confirmed: "無料枠利用がOFFのため無効",
  connection_not_verified: "キーは保存済みです。接続確認が済むまで無効",
};
const verifyText = (result: { ok?: boolean; error?: string | null; substituted?: boolean | null; verified?: boolean; tools_verified?: boolean }) => {
  if (result.verified) return result.tools_verified === false ? "接続を確認しました（ツール呼び出しは未確認）" : "接続を確認しました";
  if (result.substituted) return "要求したモデルとは別のモデルが応答したため確認できませんでした";
  if (result.error === "auth_failed") return "キーが受け付けられませんでした（認証エラー）";
  if (result.error === "rate_limited") return "利用枠の上限のため確認できませんでした。時間をおいて再実行してください";
  if (result.error === "free_plan_disabled" || result.error === "free_plan_not_confirmed") return "無料枠利用がOFFです";
  if (result.error === "account_id_not_configured") return "アカウント ID を設定してから接続を確認してください";
  return "接続を確認できませんでした";
};

export function FreeCloudSettings({ provider, isAdmin = true }: { provider: string; isAdmin?: boolean }) {
  const [state, setState] = useState<FreeCloudState | null>(null);
  const [account, setAccount] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const busy = useRef(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const response = await fetch(endpoint, { credentials: "include", cache: "no-store" });
      if (!response.ok) throw new Error();
      const data: { providers?: FreeCloudState[] } = await response.json();
      const found = data.providers?.find((item) => item.provider === provider) ?? null;
      if (!found) throw new Error();
      setState(found);
      setError("");
    } catch {
      setState(null);
      setError("無料クラウドの状態を取得できませんでした");
    } finally {
      setLoading(false);
    }
  }, [provider]);

  useEffect(() => {
    if (isAdmin && isFreeCloudProvider(provider)) void Promise.resolve().then(load);
  }, [isAdmin, provider, load]);
  useEffect(() => {
    if (!isAdmin) return;
    const refresh = () => void load();
    window.addEventListener(FREE_CLOUD_KEY_SAVED_EVENT, refresh);
    return () => window.removeEventListener(FREE_CLOUD_KEY_SAVED_EVENT, refresh);
  }, [isAdmin, load]);

  const post = async (path: string, body?: Record<string, unknown>) => {
    if (busy.current) return;
    busy.current = true;
    setWorking(true);
    setError("");
    setMessage("");
    try {
      const response = await fetch(`${endpoint}/${provider}/${path}`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: body ? JSON.stringify(body) : undefined,
      });
      if (!response.ok) throw new Error();
      const data: { state?: FreeCloudState; ok?: boolean; error?: string | null; substituted?: boolean | null; verified?: boolean; tools_verified?: boolean } = await response.json();
      if (data.state) setState(data.state);
      if ("verified" in data) setMessage(verifyText(data));
      setAccount("");
    } catch {
      setError("設定を保存できませんでした");
    } finally {
      busy.current = false;
      setWorking(false);
    }
  };

  if (!isAdmin || !isFreeCloudProvider(provider)) return null;
  const status = state
    ? state.available
      ? "接続確認済み（無料枠向け）"
      : freeCloudReasonText[state.reason ?? ""] ?? "無効"
    : "";
  return (
    <section className="space-y-3 rounded-md border p-3 text-sm" aria-label="無料クラウドの利用状態">
      <div className="flex items-center gap-1">
        <h3 className="font-semibold">{state?.label ?? "無料クラウド"}</h3>
        <HelpPopover label="無料クラウド">
          無料枠向けのモデルだけを使い、有料モデルへの自動切替や支払い操作は行いません。実際の課金は提供元の契約に依存します。登録・キー作成は各サービスの画面で行い、
          キーはこの画面の API key 欄に入力してください（画面に再表示されません）。
        </HelpPopover>
      </div>
      {error && <p role="alert">{error}</p>}
      {loading && <p>状態を確認中</p>}
      {!loading && !state && <Button type="button" variant="outline" onClick={() => void load()}>再読み込み</Button>}
      {state && (
        <>
          <p role="status">{status}</p>
          <p>無料枠: {state.limits}</p>
          {state.credit_budget && <p>クレジット残高: {state.credit_budget.balance_usd === null ? "未取得" : "$" + state.credit_budget.balance_usd} / 30日間の確定・予約額: {state.credit_budget.used_or_reserved_usd === null ? "未取得" : "$" + state.credit_budget.used_or_reserved_usd}（上限 {"$" + state.credit_budget.limit_usd}）</p>}
          {state.prompt_may_be_used && <p>入力が提供元の改善に使われる可能性があるため、リポジトリ作業には既定で使いません</p>}
          {state.key_required && (
            <p>
              <a href={state.signup_url} target="_blank" rel="noreferrer" className="underline">登録・キー作成ページ</a>
              {state.steps ? `（${state.steps}）` : ""}
            </p>
          )}
          {state.needs_account_id && (
            <div className="space-y-1">
              <Label htmlFor={`free-cloud-account-${provider}`} className="text-xs">
                Account ID{state.account_configured ? "（設定済み。変更する場合のみ入力）" : ""}
              </Label>
              <div className="flex gap-2">
                <Input
                  id={`free-cloud-account-${provider}`}
                  value={account}
                  onChange={(event) => setAccount(event.target.value)}
                  autoComplete="off"
                  className="h-8"
                  disabled={working}
                />
                <Button type="button" size="sm" variant="outline" disabled={working || !account.trim()}
                  onClick={() => void post("settings", { account_id: account.trim() })}>保存</Button>
              </div>
            </div>
          )}
          {state.confirm_text && (
            <label className="flex items-center gap-2">
              <Checkbox
                checked={state.free_plan_confirmed === true}
                disabled={working}
                onCheckedChange={(checked) => void post("settings", { free_plan_confirmed: checked === true })}
              />
              <span>{state.confirm_text}</span>
            </label>
          )}
          <label className="flex items-center gap-2">
            <Checkbox
              checked={state.enabled}
              disabled={working}
              onCheckedChange={(checked) => void post("settings", { enabled: checked === true })}
            />
            <span>このサービスを使う</span>
          </label>
          <div className="flex flex-wrap items-center gap-2">
            {state.key_required && (
              <Button type="button" size="sm" variant="outline" disabled={working || !state.key_configured}
                onClick={() => void post("verify")}>接続確認</Button>
            )}
            <Button type="button" size="sm" variant="ghost" disabled={working || loading} onClick={() => void load()}>状態を更新</Button>
            {message && <span role="status">{message}</span>}
          </div>
        </>
      )}
    </section>
  );
}
