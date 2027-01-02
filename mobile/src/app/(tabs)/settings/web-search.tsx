import React, { useCallback, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useFocusEffect, useRouter } from "expo-router";
import { Button, List, Surface, Switch, Text, TextInput } from "react-native-paper";
import { ScreenHeader } from "../../../components/screen-header";
import { ScreenShell } from "../../../components/screen-primitives";
import { useAuth } from "../../../contexts/AuthContext";
import { goBackOrReplace } from "../../../lib/navigation";
import { settingsApi, type SettingPatchValue } from "../../../lib/settings-api";
import type { AppSettingsResponse } from "../../../types/api";

const PROVIDER_LABELS: Record<string, string> = {
  openai: "OpenAI検索",
  local: "汎用Web検索",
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

function getErrorMessage(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

export default function SettingsWebSearchScreen() {
  const router = useRouter();
  const { user, isAuthenticated } = useAuth();
  const isAdmin = user?.role === "admin";
  const [response, setResponse] = useState<AppSettingsResponse | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const [openaiModelInput, setOpenaiModelInput] = useState("");
  const [binaryPathInput, setBinaryPathInput] = useState("");
  const [patchedSha256Input, setPatchedSha256Input] = useState("");
  const hasPatchedSha256 = response?.settings?.web_acquisition?.firecrawl_local?.patched_sha256 !== undefined;
  const [homeDirInput, setHomeDirInput] = useState("data/web_acquisition/firecrawl_home");
  const [chromePathInput, setChromePathInput] = useState("");

  const load = useCallback(async () => {
    if (!isAuthenticated) {
      setResponse(null);
      setErrorText(null);
      return;
    }
    try {
      const data = await settingsApi.get();
      setResponse(data);
      setErrorText(null);
      setOpenaiModelInput(data.settings?.search?.openai_model ?? "");
      const fc = data.settings?.web_acquisition?.firecrawl_local;
      setBinaryPathInput(fc?.binary_path ?? "");
      setPatchedSha256Input(fc?.patched_sha256 ?? "");
      setHomeDirInput(fc?.home_dir ?? "data/web_acquisition/firecrawl_home");
      setChromePathInput(fc?.chrome_path ?? "");
    } catch (error) {
      setResponse(null);
      setErrorText(
        getErrorMessage(
          error,
          "検索・Web取得設定を取得できませんでした。通信状態を確認して再読み込みしてください。",
        ),
      );
    }
  }, [isAuthenticated]);

  useFocusEffect(
    useCallback(() => {
      void load();
    }, [load]),
  );

  const updateSetting = useCallback(
    async (keyPath: string, value: SettingPatchValue) => {
      setSaving(true);
      setErrorText(null);
      setStatusMessage(null);
      try {
        await settingsApi.update(keyPath, value, true);
        await load();
        setStatusMessage("設定を保存しました。");
      } catch (error) {
        setErrorText(
          getErrorMessage(error, "設定を保存できませんでした。通信状態を確認して再試行してください。"),
        );
      } finally {
        setSaving(false);
      }
    },
    [load],
  );

  const saveFirecrawlPaths = useCallback(async () => {
    setSaving(true);
    setErrorText(null);
    setStatusMessage(null);
    try {
      await settingsApi.updateBatch(
        [
          { key: "web_acquisition.firecrawl_local.binary_path", value: binaryPathInput.trim() },
          ...(hasPatchedSha256 ? [
            { key: "web_acquisition.firecrawl_local.patched_sha256", value: patchedSha256Input.trim() },
          ] : []),
          { key: "web_acquisition.firecrawl_local.home_dir", value: homeDirInput.trim() },
          { key: "web_acquisition.firecrawl_local.chrome_path", value: chromePathInput.trim() },
        ],
        true,
      );
      await load();
      setStatusMessage("Firecrawl Local の接続先設定を保存しました。");
    } catch (error) {
      setErrorText(getErrorMessage(error, "接続先設定を保存できませんでした。"));
    } finally {
      setSaving(false);
    }
  }, [binaryPathInput, chromePathInput, hasPatchedSha256, homeDirInput, load, patchedSha256Input]);

  const settings = response?.settings;
  const schema = response?.schema ?? {};
  const search = settings?.search;
  const acq = settings?.web_acquisition;
  const fc = acq?.firecrawl_local;
  const provider = search?.provider ?? "openai";
  const providerValues = schema["search.provider"]?.values ?? ["openai", "local"];
  const xProvider = search?.x_provider ?? "grok_build";
  const xProviderValues = schema["search.x_provider"]?.values ?? X_PROVIDER_VALUES;
  const localEngines = search?.local_engines ?? [];
  const exaSupported = schema["search.local_engines"]?.values?.includes("exa") ?? false;
  const hasWebAcquisition = Boolean(acq || schema["web_acquisition.scrapling_enabled"]);

  const updateExa = useCallback(
    async (enabled: boolean) => {
      const others = localEngines.filter((engine) => engine !== "exa");
      const next = enabled ? ["exa", ...others] : others;
      await updateSetting("search.local_engines", next);
    },
    [localEngines, updateSetting],
  );

  return (
    <ScreenShell
      scroll
      style={styles.container}
      contentContainerStyle={styles.content}
      header={
        <ScreenHeader
          title="Web検索・取得"
          subtitle="検索プロバイダと共通Web取得基盤の設定"
          onBack={() => goBackOrReplace(router, "/(tabs)/settings")}
        />
      }
    >
      {!isAuthenticated ? (
        <Surface style={styles.card} elevation={0}>
          <Text style={styles.description}>
            Web検索・取得設定はサーバーログイン中のみ利用できます。
          </Text>
        </Surface>
      ) : null}

      {isAuthenticated && errorText ? (
        <Surface style={styles.card} elevation={0}>
          <Text style={styles.errorText}>{errorText}</Text>
          <Button
            mode="outlined"
            textColor="#cdd6f4"
            onPress={() => void load()}
            style={styles.actionButton}
          >
            再読み込み
          </Button>
        </Surface>
      ) : null}

      {isAuthenticated && statusMessage ? (
        <Surface style={styles.card} elevation={0}>
          <Text style={styles.successText}>{statusMessage}</Text>
        </Surface>
      ) : null}

      {settings ? (
        <>
          <Surface style={styles.card} elevation={0}>
            <List.Item
              title="検索プロバイダ"
              description={PROVIDER_LABELS[provider] ?? provider}
              titleStyle={styles.title}
              descriptionStyle={styles.description}
            />
            <View style={styles.buttonGrid}>
              {providerValues.map((value) => (
                <Button
                  key={value}
                  mode={provider === value ? "contained" : "outlined"}
                  buttonColor={provider === value ? "#7c3aed" : undefined}
                  textColor="#cdd6f4"
                  compact
                  disabled={saving}
                  onPress={() => void updateSetting("search.provider", value)}
                >
                  {PROVIDER_LABELS[value] ?? value}
                </Button>
              ))}
            </View>
          </Surface>

          <Surface style={styles.card} elevation={0}>
            <List.Item title="X検索方式" description={X_PROVIDER_LABELS[xProvider] ?? xProvider} titleStyle={styles.title} descriptionStyle={styles.description} />
            <View style={styles.buttonGrid}>
              {xProviderValues.map((value) => (
                <Button key={value} mode={xProvider === value ? "contained" : "outlined"}
                  buttonColor={xProvider === value ? "#7c3aed" : undefined} textColor="#cdd6f4"
                  compact disabled={saving} onPress={() => void updateSetting("search.x_provider", value)}>
                  {X_PROVIDER_LABELS[value] ?? value}
                </Button>
              ))}
            </View>
          </Surface>

          {provider === "openai" ? (
            <Surface style={styles.card} elevation={0}>
              <View style={styles.inputSection}>
                <Text style={styles.title}>OpenAI検索モデル</Text>
                <TextInput
                  mode="outlined"
                  label="モデルID"
                  value={openaiModelInput}
                  onChangeText={setOpenaiModelInput}
                  disabled={saving}
                  style={styles.input}
                  textColor="#cdd6f4"
                />
                <Button
                  mode="outlined"
                  textColor="#cdd6f4"
                  disabled={saving || !openaiModelInput.trim()}
                  onPress={() => void updateSetting("search.openai_model", openaiModelInput.trim())}
                  style={styles.actionButton}
                >
                  モデルを保存
                </Button>
              </View>
            </Surface>
          ) : null}

          {provider === "local" && exaSupported ? (
            <Surface style={styles.card} elevation={0}>
              <List.Item
                title="Exa に検索語を送信する（無料）"
                titleStyle={styles.title}
                right={() => (
                  <Switch
                    value={localEngines.includes("exa")}
                    disabled={saving}
                    onValueChange={(value) => void updateExa(value)}
                  />
                )}
              />
            </Surface>
          ) : null}

          <Surface style={styles.card} elevation={0}>
            <List.Item
              title="通常検索で上位ページの本文を取得"
              description="検索結果の本文・原文抜粋・取得日時を取得します。"
              titleStyle={styles.title}
              descriptionStyle={styles.description}
              right={() => (
                <Switch
                  value={search?.fetch_content_enabled ?? true}
                  disabled={saving}
                  onValueChange={(value) => void updateSetting("search.fetch_content_enabled", value)}
                />
              )}
            />
          </Surface>

          <Surface style={styles.card} elevation={0}>
            <List.Item
              title="英語補完・複数クエリの並列検索"
              description="技術情報などを調査対象に応じた言語で並列検索します。"
              titleStyle={styles.title}
              descriptionStyle={styles.description}
              right={() => (
                <Switch
                  value={search?.multi_query_enabled ?? true}
                  disabled={saving}
                  onValueChange={(value) => void updateSetting("search.multi_query_enabled", value)}
                />
              )}
            />
          </Surface>

          <Surface style={styles.card} elevation={0}>
            <List.Item
              title="Jev 関連性再ランキング"
              description="公開検索候補を Jev で関連性順に再評価します。"
              titleStyle={styles.title}
              descriptionStyle={styles.description}
              right={() => (
                <Switch
                  value={search?.jev_rerank_enabled ?? false}
                  disabled={saving}
                  onValueChange={(value) => void updateSetting("search.jev_rerank_enabled", value)}
                />
              )}
            />
          </Surface>

          {hasWebAcquisition ? (
            <>
              {!isAdmin ? (
                <Surface style={styles.card} elevation={0}>
                  <Text style={styles.description}>
                    共通Web取得基盤（Scrapling / Firecrawl Local）の設定変更は管理者のみ実行できます。
                  </Text>
                </Surface>
              ) : null}

              <Surface style={styles.card} elevation={0}>
                <List.Item
                  title="Scrapling パーサー"
                  description="静的HTMLの本文・CSS・構造適応抽出に利用します。"
                  titleStyle={styles.title}
                  descriptionStyle={styles.description}
                  right={() => (
                    <Switch
                      value={acq?.scrapling_enabled ?? true}
                      disabled={saving || !isAdmin}
                      onValueChange={(value) => void updateSetting("web_acquisition.scrapling_enabled", value)}
                    />
                  )}
                />
              </Surface>

              <Surface style={styles.card} elevation={0}>
                <List.Item
                  title="Firecrawl Local"
                  description={`Cloud不使用 / 動的JS・PDF・Map・Crawl（${fc?.binary_detected ? "バイナリ検出済み" : "未検出"}）`}
                  titleStyle={styles.title}
                  descriptionStyle={styles.description}
                  right={() => (
                    <Switch
                      value={fc?.enabled ?? true}
                      disabled={saving || !isAdmin}
                      onValueChange={(value) => void updateSetting("web_acquisition.firecrawl_local.enabled", value)}
                    />
                  )}
                />
              </Surface>

              <Surface style={styles.card} elevation={0}>
                <List.Item
                  title="バックエンド選択方針"
                  description={acq?.selection_profile ?? "conservative"}
                  titleStyle={styles.title}
                  descriptionStyle={styles.description}
                />
                <View style={styles.buttonGrid}>
                  {SELECTION_PROFILES.map((mode) => (
                    <Button
                      key={mode}
                      mode={(acq?.selection_profile ?? "conservative") === mode ? "contained" : "outlined"}
                      buttonColor={(acq?.selection_profile ?? "conservative") === mode ? "#7c3aed" : undefined}
                      textColor="#cdd6f4"
                      compact
                      disabled={saving || !isAdmin}
                      onPress={() => void updateSetting("web_acquisition.selection_profile", mode)}
                    >
                      {mode}
                    </Button>
                  ))}
                </View>
              </Surface>

              <Surface style={styles.card} elevation={0}>
                <List.Item
                  title="Firecrawl ブラウザ動作"
                  description={fc?.browser ?? "auto"}
                  titleStyle={styles.title}
                  descriptionStyle={styles.description}
                />
                <View style={styles.buttonGrid}>
                  {FIRECRAWL_BROWSERS.map((mode) => (
                    <Button
                      key={mode}
                      mode={(fc?.browser ?? "auto") === mode ? "contained" : "outlined"}
                      buttonColor={(fc?.browser ?? "auto") === mode ? "#7c3aed" : undefined}
                      textColor="#cdd6f4"
                      compact
                      disabled={saving || !isAdmin}
                      onPress={() => void updateSetting("web_acquisition.firecrawl_local.browser", mode)}
                    >
                      {mode}
                    </Button>
                  ))}
                </View>
              </Surface>

              {isAdmin ? (
                <Surface style={styles.card} elevation={0}>
                  <View style={styles.inputSection}>
                    <Text style={styles.title}>Firecrawl Local 接続先・作業パス（管理者のみ）</Text>
                    <TextInput
                      mode="outlined"
                      label="バイナリパス (空欄でPATH探索)"
                      value={binaryPathInput}
                      onChangeText={setBinaryPathInput}
                      disabled={saving}
                      style={styles.input}
                      textColor="#cdd6f4"
                    />
                    <TextInput
                      mode="outlined"
                      label="ホームディレクトリ"
                      value={homeDirInput}
                      onChangeText={setHomeDirInput}
                      disabled={saving}
                      style={styles.input}
                      textColor="#cdd6f4"
                    />
                    <TextInput
                      mode="outlined"
                      label="Chrome 実行パス (空欄で自動検出)"
                      value={chromePathInput}
                      onChangeText={setChromePathInput}
                      disabled={saving}
                      style={styles.input}
                      textColor="#cdd6f4"
                    />
                    {hasPatchedSha256 && (
                      <TextInput
                        mode="outlined"
                        label="パッチ済みバイナリの SHA-256"
                        value={patchedSha256Input}
                        onChangeText={setPatchedSha256Input}
                        autoCapitalize="none"
                        autoCorrect={false}
                        disabled={saving}
                        style={styles.input}
                        textColor="#cdd6f4"
                      />
                    )}
                    <Button
                      mode="outlined"
                      textColor="#cdd6f4"
                      disabled={saving}
                      onPress={() => void saveFirecrawlPaths()}
                      style={styles.actionButton}
                    >
                      接続先設定を保存
                    </Button>
                  </View>
                </Surface>
              ) : null}
            </>
          ) : null}
        </>
      ) : null}
    </ScreenShell>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#11111b" },
  content: { padding: 16, gap: 12, paddingBottom: 32 },
  card: { backgroundColor: "#1e1e2e", borderRadius: 12, paddingVertical: 4 },
  inputSection: { padding: 14, gap: 10 },
  input: { backgroundColor: "#181825" },
  buttonGrid: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: 8,
    paddingHorizontal: 16,
    paddingBottom: 14,
  },
  actionButton: { marginTop: 4, alignSelf: "flex-start" },
  title: { color: "#cdd6f4", fontSize: 15, fontWeight: "500" },
  description: { color: "#a6adc8", paddingHorizontal: 14, paddingVertical: 8 },
  errorText: { color: "#f38ba8", paddingHorizontal: 14, paddingTop: 10 },
  successText: { color: "#a6e3a1", paddingHorizontal: 14, paddingVertical: 10 },
});
