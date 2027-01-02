"use client";

import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { HelpPopover } from "@/components/ui/help-popover";
import { Textarea } from "@/components/ui/textarea";
import { getUserSettings, patchUserSettings } from "@/lib/user-settings";

function profileValue(settings: Record<string, unknown>): string {
  return typeof settings.crowdworks_applicant_profile === "string"
    ? settings.crowdworks_applicant_profile : "";
}

export function ApplicantProfileEditor() {
  const [value, setValue] = useState("");
  const [saved, setSaved] = useState("");
  const [loading, setLoading] = useState(true);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");

  const reload = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const profile = profileValue(await getUserSettings());
      setValue(profile);
      setSaved(profile);
      setReady(true);
    } catch {
      setReady(false);
      setError("応募者情報の読み込みに失敗しました。");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    getUserSettings().then((settings) => {
      if (!active) return;
      const profile = profileValue(settings);
      setValue(profile);
      setSaved(profile);
      setReady(true);
    }).catch(() => {
      if (active) setError("応募者情報の読み込みに失敗しました。");
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, []);

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoading(true);
    setError("");
    try {
      const profile = profileValue(await patchUserSettings({ crowdworks_applicant_profile: value }));
      setValue(profile);
      setSaved(profile);
    } catch {
      setError("応募者情報の保存に失敗しました。");
    } finally {
      setLoading(false);
    }
  }

  return (
    <Card size="sm">
      <CardHeader className="border-b border-border/70">
        <CardTitle className="inline-flex items-center gap-1 text-sm">
          応募者情報/経歴
          <HelpPopover label="応募者情報/経歴">本人の経験やスキルなど、応募時に使える事実を入力します。空欄は未登録として扱います。</HelpPopover>
        </CardTitle>
      </CardHeader>
      <CardContent>
        <form className="space-y-3" onSubmit={save}>
          <label htmlFor="crowdworks-applicant-profile" className="text-sm">応募者情報/経歴</label>
          <Textarea id="crowdworks-applicant-profile" value={value} onChange={(event) => setValue(event.target.value)} disabled={loading || !ready} rows={5} maxLength={2000} />
          {ready && <p className="text-xs text-muted-foreground" role="status">{value !== saved ? "未保存" : saved.trim() ? "登録済み" : "未登録"}</p>}
          {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
          <div className="flex gap-2">
            <Button type="submit" size="sm" disabled={loading || !ready || value === saved}>保存</Button>
            <Button type="button" variant="outline" size="sm" onClick={() => void reload()} disabled={loading || (ready && value !== saved)}>再読込</Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}
