export type MobileSettingsCategoryId =
  | "personal"
  | "ai"
  | "connections"
  | "data";

export type MobileSettingsVisibilityContext = {
  isAuthenticated: boolean;
  isAnonymous: boolean;
  isAdmin: boolean;
};

export type MobileSettingsItem = {
  id: string;
  category: MobileSettingsCategoryId;
  label: string;
  icon: string;
  route: string;
  keywords: readonly string[];
  visible?: (context: MobileSettingsVisibilityContext) => boolean;
};

export const MOBILE_SETTINGS_CATEGORIES: readonly {
  id: MobileSettingsCategoryId;
  label: string;
}[] = [
  { id: "personal", label: "個人設定" },
  { id: "ai", label: "AI・会話" },
  { id: "connections", label: "通知・連携" },
  { id: "data", label: "データ・アプリ" },
] as const;

export const MOBILE_SETTINGS_ITEMS: readonly MobileSettingsItem[] = [
  { id: "profile", category: "personal", label: "プロフィール", icon: "account-circle-outline", route: "/(tabs)/settings/profile", keywords: ["アカウント","ログイン","ログアウト","ユーザー","profile","account"] },
  { id: "audio", category: "personal", label: "音声・再生", icon: "music-note-outline", route: "/(tabs)/settings/audio", keywords: ["音声","再生","audio","player","shuffle","repeat"] },
  { id: "appearance", category: "personal", label: "表示・外観", icon: "palette-outline", route: "/(tabs)/settings/appearance", keywords: ["表示","外観","テーマ","チャット","背景","アニメーション","波紋","appearance","background","animation"] },
  { id: "ai-model", category: "ai", label: "AIモデル", icon: "brain", route: "/(tabs)/settings/ai-model", keywords: ["モデル","LLM","API","provider","reasoning","effort","fallback","フォールバック","クリップ"] },
  { id: "web-search", category: "ai", label: "Web検索・取得", icon: "web", route: "/(tabs)/settings/web-search", keywords: ["検索","Web検索","Scrapling","Firecrawl","再ランキング","本文取得","search","web_acquisition","exa"], visible: ({ isAuthenticated }) => isAuthenticated },
  { id: "provider-usage", category: "ai", label: "AI利用枠", icon: "chart-bar", route: "/(tabs)/settings/provider-usage", keywords: ["利用枠", "上限", "レート制限", "Codex", "Claude Code", "Grok", "Antigravity", "OpenAI", "OpenRouter", "Gemini", "無料枠", "quota"], visible: ({ isAuthenticated }) => isAuthenticated },
  { id: "custom-instructions", category: "ai", label: "会話カスタム指示", icon: "message-text-outline", route: "/(tabs)/settings/custom-instructions", keywords: ["カスタム指示","指示","prompt","instruction","会話"], visible: ({ isAuthenticated }) => isAuthenticated },
  { id: "shared-character", category: "ai", label: "共有キャラクター", icon: "account-group-outline", route: "/(tabs)/settings/shared-character", keywords: ["共有", "キャラクター", "shared"], visible: ({ isAuthenticated }) => isAuthenticated },
  { id: "character", category: "ai", label: "キャラクター", icon: "account-star-outline", route: "/(tabs)/settings/character", keywords: ["キャラクター","character","persona"] },
  { id: "memory", category: "ai", label: "ユーザーメモリ", icon: "database-outline", route: "/(tabs)/settings/memory", keywords: ["メモリ","memory","ユーザー情報"] },
  { id: "notifications", category: "connections", label: "通知・カレンダー", icon: "bell-outline", route: "/(tabs)/settings/notifications", keywords: ["通知","カレンダー","calendar","Google Calendar","予定"] },
  { id: "connection", category: "connections", label: "サーバー / ネットワーク", icon: "lan-connect", route: "/(tabs)/settings/connection", keywords: ["サーバー","ネットワーク","API URL","接続","server","network"] },
  { id: "server-power", category: "connections", label: "PCサーバーの起動・停止", icon: "power", route: "/(tabs)/settings/server-power", keywords: ["サーバー","起動","停止","電源","自宅","PC","LAN","外部回線","power","start","stop"] },
  { id: "mcp", category: "connections", label: "MCP / エージェント", icon: "robot-outline", route: "/(tabs)/settings/mcp", keywords: ["MCP","エージェント","agent","tool","ツール","個人Agent","期限","期限候補","候補","日付"] },
  { id: "remote-servers", category: "connections", label: "外部サーバー接続", icon: "server-network", route: "/(tabs)/settings/remote-servers", keywords: ["外部サーバー","remote","server","接続"] },
  { id: "media-storage", category: "data", label: "写真・動画の保存", icon: "image-multiple-outline", route: "/(tabs)/settings/media-storage", keywords: ["写真", "動画", "ダウンロード", "キャッシュ", "容量"], visible: ({ isAuthenticated }) => isAuthenticated },
  { id: "docs-resync", category: "data", label: "Docs再同期", icon: "database-sync-outline", route: "/(tabs)/settings/docs-resync", keywords: ["Docs","同期","再同期","resync","データ"], visible: ({ isAuthenticated }) => isAuthenticated },
  { id: "sync-status", category: "data", label: "同期の状態", icon: "sync", route: "/(tabs)/settings/sync-status", keywords: ["同期","状態","競合","移行","request id","diagnostics"], visible: ({ isAuthenticated }) => isAuthenticated },
  { id: "personal-finance", category: "data", label: "家計・個人財務", icon: "wallet-outline", route: "/personal-finance", keywords: ["家計", "個人財務", "明細", "レシート", "CSV", "Moneytree", "マネーフォワード", "finance"], visible: ({ isAuthenticated }) => isAuthenticated },
  { id: "apps", category: "data", label: "Apps", icon: "application-brackets-outline", route: "/(tabs)/apps", keywords: ["Apps","アプリ","workspace","ワークスペース"] },
  { id: "about", category: "data", label: "アプリ情報", icon: "information-outline", route: "/(tabs)/settings/about", keywords: ["バージョン","version","診断","about","アプリ情報"] },
] as const;

export function filterMobileSettingsItems(query: string, context: MobileSettingsVisibilityContext) {
  const normalized = query.trim().toLocaleLowerCase("ja-JP");
  return MOBILE_SETTINGS_ITEMS.filter((item) => {
    if (item.visible && !item.visible(context)) return false;
    if (!normalized) return true;
    return [item.label, ...item.keywords].join(" ").toLocaleLowerCase("ja-JP").includes(normalized);
  });
}
