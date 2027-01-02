"use client";

import { useEffect, useRef, useState } from "react";
import { pyFetch } from "../llm-model-section-types";

type MuseSignInState = { status: "ok" | "sign_in_required" | "signing_in" | "unknown"; checked_at: string | null; message: string };
const museSignInPath = "/settings/remote-targets/muse/sign-in";

export function MuseSignIn({ onFinished }: { onFinished: () => void }) {
  const [status, setStatus] = useState<MuseSignInState["status"]>("unknown");
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState(false);
  const [error, setError] = useState("");
  const onFinishedRef = useRef(onFinished);
  useEffect(() => { onFinishedRef.current = onFinished; }, [onFinished]);
  useEffect(() => {
    let active = true;
    void pyFetch<MuseSignInState>(museSignInPath).then(result => { if (active && result?.status) setStatus(result.status); }).catch(() => { if (active) setError("Muse のサインイン状態を確認できませんでした。"); });
    return () => { active = false; };
  }, []);
  useEffect(() => {
    if (status !== "signing_in") return;
    let active = true;
    const timer = window.setInterval(() => {
      void pyFetch<MuseSignInState>(museSignInPath).then(result => {
        if (!active || !result?.status) return;
        setStatus(result.status);
        if (result.status === "ok" || result.status === "sign_in_required") onFinishedRef.current();
      }).catch(() => { if (active) setError("Muse のサインイン状態を確認できませんでした。"); });
    }, 3000);
    return () => { active = false; window.clearInterval(timer); };
  }, [status]);
  const changeSignIn = async (cancelling = false) => {
    setBusy(true); setError("");
    if (!cancelling) setStarted(true);
    try {
      const result = await pyFetch<MuseSignInState>(museSignInPath, { method: cancelling ? "DELETE" : "POST" });
      setStatus(result.status);
      if (result.status === "ok" || result.status === "sign_in_required") onFinishedRef.current();
    } catch { setError("Muse のサインインを操作できませんでした。"); }
    finally { setBusy(false); }
  };
  return <span className="am-inline-action">
    <button type="button" className="tb-btn" disabled={busy} onClick={() => void changeSignIn(status === "signing_in")}>{status === "signing_in" ? "サインインを待っています…（取り消す）" : status === "ok" ? "サインインし直す" : "サインイン"}</button>
    {status === "signing_in" && <button type="button" className="tb-btn" disabled={busy} onClick={() => void changeSignIn(false)}>ログイン画面を表示</button>}
    {(started || status === "signing_in") && <span className="hint">別の窓で muse.ai が開きます。そこでサインインすると、取り込みと確認は自動で行われます。</span>}
    {error && <span role="alert" className="hint err">{error}</span>}
  </span>;
}
