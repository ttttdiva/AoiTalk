"use client";

import { useCallback, useState } from "react";
import useSWR from "swr";
import { Search } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { SettingsDisclosure } from "@/components/settings/settings-disclosure";
import { SettingsInlineNotice, describeSettingsSaveError } from "@/components/settings/settings-connection";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { HelpPopover } from "@/components/ui/help-popover";

interface FirecrawlLocalSettingsPayload {
  enabled?: boolean;
  browser?: string;
  binary_path?: string;
  patched_sha256?: string;
  home_dir?: string;
  chrome_path?: string;
  binary_detected?: boolean;
  chrome_detected?: boolean;
  scrape_timeout_ms?: number;
  crawl_limit_max?: number;
  map_limit_max?: number;
}

interface WebAcquisitionSettingsPayload {
  selection_profile?: string;
  scrapling_enabled?: boolean;
  public_cache_ttl_seconds?: number;
  min_quality_score?: number;
  firecrawl_local?: FirecrawlLocalSettingsPayload;
}

interface SettingsPayload {
  settings?: {
    search?: {
      provider?: string;
      x_provider?: string;
      openai_model?: string;
      local_engines?: string[];
      fetch_content_enabled?: boolean;
      multi_query_enabled?: boolean;
      jev_rerank_enabled?: boolean;
      fetch_content_max_urls?: number;
    };
    web_acquisition?: WebAcquisitionSettingsPayload;
  };
  schema?: Record<string, { type: string; values?: string[] }>;
}

const SEARCH_PROVIDER_LABELS: Record<string, string> = {
  openai: "OpenAI検索",
  local: "汎用Web検索",
};

const SEARCH_PROVIDER_DESCRIPTIONS: Record<string, string> = {
  openai:
    "OpenAI APIのHosted Searchを使います。確認モードでは実行前に許可確認を表示します。",
  local:
    "AoiTalkに設定された検索エンジンと共通Web取得基盤（Scrapling / Firecrawl Local）を使います。",
};

const X_PROVIDER_LABELS: Record<string, string> = {
  grok_build: "Grok Build",
  grok_api: "Grok API",
  x_api: "X API",
  grok_bot: "Grok Bot",
  grok_web: "Grok Web",
  x_cookie: "X Cookie",
  yahoo: "Yahoo!リアルタイム検索（互換）",
};
const X_PROVIDER_VALUES = Object.keys(X_PROVIDER_LABELS);

const SELECTION_PROFILES = ["conservative", "measured"] as const;
const FIRECRAWL_BROWSERS = ["auto", "always", "never"] as const;

async function pyFetch<T = unknown>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/python-proxy${path}`, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
    ...init,
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(detail.detail || `API Error: ${res.status}`);
  }
  return res.json();
}

interface SearchSettingsState {
  provider: string | null;
  providerValues: string[];
  xProvider: string;
  xProviderValues: string[];
  openaiModel: string | null;
  localEngines: string[];
  exaSupported: boolean;
  fetchContentEnabled: boolean;
  multiQueryEnabled: boolean;
  jevRerankEnabled: boolean;
  scraplingEnabled: boolean;
  firecrawlEnabled: boolean;
  selectionProfile: string;
  firecrawlBrowser: string;
  firecrawlBinaryPath: string;
  firecrawlPatchedSha256: string | undefined;
  firecrawlHomeDir: string;
  firecrawlChromePath: string;
  firecrawlBinaryDetected: boolean;
  firecrawlChromeDetected: boolean;
  hasWebAcquisitionSchema: boolean;
}

const INITIAL_SEARCH_STATE: SearchSettingsState = {
  provider: null,
  providerValues: ["openai", "local"],
  xProvider: "grok_build",
  xProviderValues: X_PROVIDER_VALUES,
  openaiModel: null,
  localEngines: [],
  exaSupported: false,
  fetchContentEnabled: true,
  multiQueryEnabled: true,
  jevRerankEnabled: false,
  scraplingEnabled: true,
  firecrawlEnabled: true,
  selectionProfile: "conservative",
  firecrawlBrowser: "auto",
  firecrawlBinaryPath: "",
  firecrawlPatchedSha256: undefined,
  firecrawlHomeDir: "data/web_acquisition/firecrawl_home",
  firecrawlChromePath: "",
  firecrawlBinaryDetected: false,
  firecrawlChromeDetected: false,
  hasWebAcquisitionSchema: false,
};

export function SearchSettingsSection({ isAdmin = true }: { isAdmin?: boolean } = {}) {
  // 検索設定（サーバー状態）は SWR で管理。取得タイミングは従来どおりマウント時に
  // 駆動するため自動 revalidation は無効化する。失敗時は stale 値と再試行を表示する。
  const { data = INITIAL_SEARCH_STATE, error: searchError, isLoading: loading, mutate: mutateSearch } = useSWR<SearchSettingsState>(
    "settings/search-provider",
    async () => {
      const payload = await pyFetch<SettingsPayload>("/settings");
      const search = payload.settings?.search;
      const acq = payload.settings?.web_acquisition;
      const fc = acq?.firecrawl_local;
      return {
        provider: search?.provider ?? "openai",
        providerValues:
          payload.schema?.["search.provider"]?.values ?? ["openai", "local"],
        xProvider: search?.x_provider ?? "grok_build",
        xProviderValues: payload.schema?.["search.x_provider"]?.values ?? X_PROVIDER_VALUES,
        openaiModel: search?.openai_model ?? null,
        localEngines: search?.local_engines ?? [],
        exaSupported: payload.schema?.["search.local_engines"]?.values?.includes("exa") ?? false,
        fetchContentEnabled: search?.fetch_content_enabled ?? true,
        multiQueryEnabled: search?.multi_query_enabled ?? true,
        jevRerankEnabled: search?.jev_rerank_enabled ?? false,
        scraplingEnabled: acq?.scrapling_enabled ?? true,
        firecrawlEnabled: fc?.enabled ?? true,
        selectionProfile: acq?.selection_profile ?? "conservative",
        firecrawlBrowser: fc?.browser ?? "auto",
        firecrawlBinaryPath: fc?.binary_path ?? "",
        firecrawlPatchedSha256: fc?.patched_sha256,
        firecrawlHomeDir: fc?.home_dir ?? "data/web_acquisition/firecrawl_home",
        firecrawlChromePath: fc?.chrome_path ?? "",
        firecrawlBinaryDetected: fc?.binary_detected ?? false,
        firecrawlChromeDetected: fc?.chrome_detected ?? false,
        hasWebAcquisitionSchema: Boolean(acq || payload.schema?.["web_acquisition.scrapling_enabled"]),
      };
    },
    {
      revalidateOnMount: true,
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      revalidateIfStale: false,
      keepPreviousData: true,
      dedupingInterval: 0,
    },
  );
  const { provider, providerValues, openaiModel } = data;
  const [saving, setSaving] = useState(false);
  const [openaiModelDraft, setOpenaiModelDraft] = useState<{ previous: string | null; value: string } | null>(null);
  const [binaryPathDraft, setBinaryPathDraft] = useState<string | null>(null);
  const [patchedSha256Draft, setPatchedSha256Draft] = useState<string | null>(null);
  const [homeDirDraft, setHomeDirDraft] = useState<string | null>(null);
  const [chromePathDraft, setChromePathDraft] = useState<string | null>(null);
  const binaryPathInput = binaryPathDraft ?? data.firecrawlBinaryPath;
  const patchedSha256Input = patchedSha256Draft ?? data.firecrawlPatchedSha256 ?? "";
  const homeDirInput = homeDirDraft ?? data.firecrawlHomeDir;
  const chromePathInput = chromePathDraft ?? data.firecrawlChromePath;
  const openaiModelInput = openaiModelDraft?.previous === openaiModel ? openaiModelDraft.value : openaiModel ?? "";

  const loadSettings = useCallback(async () => {
    try {
      await mutateSearch();
    } catch {
      // SWR exposes the error for the inline retry state below.
    }
  }, [mutateSearch]);

  const patchKey = useCallback(
    async (
      key: string,
      value: unknown,
      optimisticUpdate?: (current: SearchSettingsState) => SearchSettingsState,
    ) => {
      setSaving(true);
      if (optimisticUpdate) {
        await mutateSearch(
          (current = INITIAL_SEARCH_STATE) => optimisticUpdate(current),
          { revalidate: false },
        );
      }
      try {
        await pyFetch("/settings", {
          method: "PATCH",
          body: JSON.stringify({ key, value }),
        });
        toast.success("検索設定を保存しました");
      } catch (error) {
        toast.error(describeSettingsSaveError(error, "検索設定を保存できませんでした"));
        void mutateSearch();
      } finally {
        setSaving(false);
      }
    },
    [mutateSearch],
  );

  const updateProvider = useCallback(
    async (value: string) => {
      setOpenaiModelDraft(null);
      await patchKey("search.provider", value, (current) => ({ ...current, provider: value }));
    },
    [patchKey],
  );

  const updateExa = useCallback(async (enabled: boolean) => {
    const previous = data.localEngines;
    const otherEngines = previous.filter((engine) => engine !== "exa");
    const value = enabled ? ["exa", ...otherEngines] : otherEngines;
    setSaving(true);
    try {
      await mutateSearch(
        (current = INITIAL_SEARCH_STATE) => ({ ...current, localEngines: value }),
        { revalidate: false },
      );
      await pyFetch("/settings", {
        method: "PATCH",
        body: JSON.stringify({ key: "search.local_engines", value }),
      });
      toast.success("検索設定を保存しました");
    } catch (error) {
      await mutateSearch(
        (current = INITIAL_SEARCH_STATE) => ({ ...current, localEngines: previous }),
        { revalidate: false },
      );
      toast.error(describeSettingsSaveError(error, "検索設定を保存できませんでした"));
    } finally {
      setSaving(false);
    }
  }, [data.localEngines, mutateSearch]);

  const saveOpenaiModel = useCallback(async () => {
    if (provider !== "openai") return;
    const value = openaiModelInput.trim();
    if (!value) return;
    const previousModel = data.openaiModel;
    setOpenaiModelDraft(null);

    await mutateSearch(
      (current = INITIAL_SEARCH_STATE) => ({ ...current, openaiModel: value }),
      { revalidate: false },
    );
    setSaving(true);
    try {
      await pyFetch("/settings", {
        method: "PATCH",
        body: JSON.stringify({ key: "search.openai_model", value }),
      });
      toast.success("検索設定を保存しました");
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "検索設定を保存できませんでした"));
      await mutateSearch(
        (current = INITIAL_SEARCH_STATE) => ({ ...current, openaiModel: previousModel }),
        { revalidate: false },
      );
      void mutateSearch();
    } finally {
      setSaving(false);
    }
  }, [data.openaiModel, mutateSearch, openaiModelInput, provider]);

  const saveFirecrawlPaths = useCallback(async () => {
    setSaving(true);
    try {
      await pyFetch("/settings/batch", {
        method: "PATCH",
        body: JSON.stringify({
          items: [
            { key: "web_acquisition.firecrawl_local.binary_path", value: binaryPathInput.trim() },
            ...(data.firecrawlPatchedSha256 === undefined ? [] : [
              { key: "web_acquisition.firecrawl_local.patched_sha256", value: patchedSha256Input.trim() },
            ]),
            { key: "web_acquisition.firecrawl_local.home_dir", value: homeDirInput.trim() },
            { key: "web_acquisition.firecrawl_local.chrome_path", value: chromePathInput.trim() },
          ],
        }),
      });
      toast.success("Web取得の接続先設定を保存しました");
      setBinaryPathDraft(null);
      setPatchedSha256Draft(null);
      setHomeDirDraft(null);
      setChromePathDraft(null);
      void mutateSearch();
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "Web取得の接続先設定を保存できませんでした"));
    } finally {
      setSaving(false);
    }
  }, [binaryPathInput, chromePathInput, data.firecrawlPatchedSha256, homeDirInput, mutateSearch, patchedSha256Input]);

  return (
    <SettingsDisclosure
      id="search-settings"
      targetId="search-provider"
      title="検索プロバイダ"
      icon={<Search className="size-4" />}
      summary={
        provider ? (
          <Badge variant="secondary">{SEARCH_PROVIDER_LABELS[provider] ?? provider}</Badge>
        ) : null
      }
    >
      {searchError ? (
        <SettingsInlineNotice
          tone="error"
          action={{ label: "再読み込み", onClick: () => void loadSettings() }}
        >
          検索設定を取得できませんでした。{data.provider ? "前回の値を表示しています。" : ""}
        </SettingsInlineNotice>
      ) : loading ? (
        <Skeleton className="h-8 w-64 rounded" />
      ) : (
        <div className="space-y-4">
          <div className="space-y-2">
            <div className="inline-flex items-center gap-1">
              <Label className="text-xs">検索プロバイダ</Label>
              {provider ? (
                <HelpPopover label="検索プロバイダ">
                  {SEARCH_PROVIDER_DESCRIPTIONS[provider] ?? ""}
                </HelpPopover>
              ) : null}
            </div>
            <Select
              value={provider ?? ""}
              onValueChange={(value) => {
                if (typeof value === "string") void updateProvider(value);
              }}
              disabled={saving || !provider}
            >
              <SelectTrigger className="w-full max-w-xs">
                <span>{provider ? (SEARCH_PROVIDER_LABELS[provider] ?? provider) : ""}</span>
              </SelectTrigger>
              <SelectContent>
                {providerValues.map((value) => (
                  <SelectItem key={value} value={value}>
                    {SEARCH_PROVIDER_LABELS[value] ?? value}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-2">
            <Label htmlFor="x-search-provider" className="text-xs">X検索方式</Label>
            <Select
              value={data.xProvider}
              onValueChange={(value) => {
                if (typeof value === "string") void patchKey("search.x_provider", value, (current) => ({ ...current, xProvider: value }));
              }}
              disabled={saving}
            >
              <SelectTrigger id="x-search-provider" className="w-full max-w-xs">
                <span>{X_PROVIDER_LABELS[data.xProvider] ?? data.xProvider}</span>
              </SelectTrigger>
              <SelectContent>
                {data.xProviderValues.map((value) => (
                  <SelectItem key={value} value={value}>{X_PROVIDER_LABELS[value] ?? value}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {provider === "local" && data.exaSupported && (
            <div className="flex items-center gap-2">
              <Checkbox
                id="search-exa-enabled"
                checked={data.localEngines.includes("exa")}
                onCheckedChange={(checked) => void updateExa(checked === true)}
                disabled={saving}
              />
              <Label htmlFor="search-exa-enabled" className="text-xs">Exa に検索語を送信する（無料）</Label>
            </div>
          )}

          {provider === "openai" && (
            <form
              className="space-y-2"
              onSubmit={(event) => {
                event.preventDefault();
                void saveOpenaiModel();
              }}
            >
              <Label htmlFor="search-openai-model" className="text-xs">
                OpenAI検索モデル
              </Label>
              <div className="flex max-w-xl items-center gap-2">
                <Input
                  id="search-openai-model"
                  value={openaiModelInput}
                  onChange={(event) => setOpenaiModelDraft({ previous: openaiModel, value: event.target.value })}
                  disabled={saving}
                  className="h-8"
                />
                <Button
                  type="submit"
                  size="sm"
                  variant="outline"
                  disabled={saving || !openaiModelInput.trim()}
                >
                  モデルを保存
                </Button>
              </div>
            </form>
          )}

          {data.hasWebAcquisitionSchema && (
            <div className="space-y-3 border-t border-border/60 pt-3">
              <div className="text-xs font-medium text-foreground">
                共通Web取得基盤（Scrapling / Firecrawl Local）
              </div>
              <div className="space-y-2">
                <div className="flex items-center gap-2">
                  <Checkbox
                    id="search-fetch-content-enabled"
                    checked={data.fetchContentEnabled}
                    onCheckedChange={(checked) =>
                      void patchKey("search.fetch_content_enabled", checked === true, (c) => ({
                        ...c,
                        fetchContentEnabled: checked === true,
                      }))
                    }
                    disabled={saving}
                  />
                  <Label htmlFor="search-fetch-content-enabled" className="text-xs">
                    通常検索で上位ページの本文を取得する
                  </Label>
                </div>
                <div className="flex items-center gap-2">
                  <Checkbox
                    id="search-multi-query-enabled"
                    checked={data.multiQueryEnabled}
                    onCheckedChange={(checked) =>
                      void patchKey("search.multi_query_enabled", checked === true, (c) => ({
                        ...c,
                        multiQueryEnabled: checked === true,
                      }))
                    }
                    disabled={saving}
                  />
                  <Label htmlFor="search-multi-query-enabled" className="text-xs">
                    英語補完・複数クエリの並列検索を有効にする
                  </Label>
                </div>
                <div className="flex items-center gap-2">
                  <Checkbox
                    id="search-jev-rerank-enabled"
                    checked={data.jevRerankEnabled}
                    onCheckedChange={(checked) =>
                      void patchKey("search.jev_rerank_enabled", checked === true, (c) => ({
                        ...c,
                        jevRerankEnabled: checked === true,
                      }))
                    }
                    disabled={saving}
                  />
                  <Label htmlFor="search-jev-rerank-enabled" className="text-xs">
                    Jev による関連性再ランキングを有効にする
                  </Label>
                </div>
                <div className="flex items-center gap-2">
                  <Checkbox
                    id="web-acq-scrapling-enabled"
                    checked={data.scraplingEnabled}
                    onCheckedChange={(checked) =>
                      void patchKey("web_acquisition.scrapling_enabled", checked === true, (c) => ({
                        ...c,
                        scraplingEnabled: checked === true,
                      }))
                    }
                    disabled={saving || !isAdmin}
                  />
                  <Label htmlFor="web-acq-scrapling-enabled" className="text-xs">
                    Scrapling パーサーを有効にする（静的HTML・CSS/構造適応抽出）
                  </Label>
                </div>
                <div className="flex items-center gap-2">
                  <Checkbox
                    id="web-acq-firecrawl-enabled"
                    checked={data.firecrawlEnabled}
                    onCheckedChange={(checked) =>
                      void patchKey("web_acquisition.firecrawl_local.enabled", checked === true, (c) => ({
                        ...c,
                        firecrawlEnabled: checked === true,
                      }))
                    }
                    disabled={saving || !isAdmin}
                  />
                  <Label htmlFor="web-acq-firecrawl-enabled" className="text-xs">
                    Firecrawl Local を有効にする（Cloud不使用 / 動的JS・PDF・Map・Crawl）
                  </Label>
                  {data.firecrawlBinaryDetected ? (
                    <Badge variant="outline" className="text-[10px]">検出済み</Badge>
                  ) : null}
                  {data.firecrawlChromeDetected ? (
                    <Badge variant="outline" className="text-[10px]">Chrome検出</Badge>
                  ) : null}
                </div>
              </div>

              {!isAdmin && (
                <SettingsInlineNotice>
                  共通Web取得基盤（Scrapling / Firecrawl Local）の設定変更は管理者のみ実行できます。
                </SettingsInlineNotice>
              )}

              <div className="flex flex-wrap items-center gap-4">
                <div className="space-y-1">
                  <Label className="text-xs">バックエンド選択方針</Label>
                  <div className="flex gap-1">
                    {SELECTION_PROFILES.map((mode) => (
                      <Button
                        key={mode}
                        type="button"
                        size="sm"
                        variant={data.selectionProfile === mode ? "default" : "outline"}
                        disabled={saving || !isAdmin}
                        onClick={() =>
                          void patchKey("web_acquisition.selection_profile", mode, (c) => ({
                            ...c,
                            selectionProfile: mode,
                          }))
                        }
                      >
                        {mode}
                      </Button>
                    ))}
                  </div>
                </div>
                <div className="space-y-1">
                  <Label className="text-xs">Firecrawl ブラウザ動作</Label>
                  <div className="flex gap-1">
                    {FIRECRAWL_BROWSERS.map((mode) => (
                      <Button
                        key={mode}
                        type="button"
                        size="sm"
                        variant={data.firecrawlBrowser === mode ? "default" : "outline"}
                        disabled={saving || !isAdmin}
                        onClick={() =>
                          void patchKey("web_acquisition.firecrawl_local.browser", mode, (c) => ({
                            ...c,
                            firecrawlBrowser: mode,
                          }))
                        }
                      >
                        {mode}
                      </Button>
                    ))}
                  </div>
                </div>
              </div>

              {isAdmin && (
                <form
                  className="space-y-2 rounded-md border border-border/50 p-3"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void saveFirecrawlPaths();
                  }}
                >
                  <div className="text-xs font-medium">Firecrawl Local 接続先・作業パス（管理者のみ）</div>
                  <div className="grid gap-2 sm:grid-cols-2">
                    <div className="space-y-1">
                      <Label htmlFor="firecrawl-binary-path" className="text-xs">
                        バイナリパス (空欄でPATH探索)
                      </Label>
                      <Input
                        id="firecrawl-binary-path"
                        value={binaryPathInput}
                        onChange={(e) => setBinaryPathDraft(e.target.value)}
                        placeholder="例: temp/firecrawl/bin/firecrawl-local.exe"
                        disabled={saving}
                        className="h-8 text-xs"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label htmlFor="firecrawl-home-dir" className="text-xs">
                        ホームディレクトリ
                      </Label>
                      <Input
                        id="firecrawl-home-dir"
                        value={homeDirInput}
                        onChange={(e) => setHomeDirDraft(e.target.value)}
                        disabled={saving}
                        className="h-8 text-xs"
                      />
                    </div>
                    <div className="space-y-1 sm:col-span-2">
                      <Label htmlFor="firecrawl-chrome-path" className="text-xs">
                        Chrome 実行パス (空欄で自動検出)
                      </Label>
                      <Input
                        id="firecrawl-chrome-path"
                        value={chromePathInput}
                        onChange={(e) => setChromePathDraft(e.target.value)}
                        disabled={saving}
                        className="h-8 text-xs"
                      />
                    </div>
                  </div>
                  {data.firecrawlPatchedSha256 !== undefined && (
                    <div className="space-y-1">
                      <Label htmlFor="firecrawl-patched-sha256" className="text-xs">
                        パッチ済みバイナリの SHA-256
                      </Label>
                      <Input
                        id="firecrawl-patched-sha256"
                        value={patchedSha256Input}
                        onChange={(e) => setPatchedSha256Draft(e.target.value)}
                        spellCheck={false}
                        disabled={saving}
                        className="h-8 font-mono text-xs"
                      />
                    </div>
                  )}
                  <Button type="submit" size="sm" variant="outline" disabled={saving}>
                    接続先設定を保存
                  </Button>
                </form>
              )}
            </div>
          )}
        </div>
      )}
    </SettingsDisclosure>
  );
}
