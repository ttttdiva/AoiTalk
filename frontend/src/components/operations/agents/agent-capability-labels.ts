/** Japanese names of the Agent capability ids (src/services/agent_capabilities.py). Unknown ids fall back to the id. */
const CAPABILITY_LABELS: Record<string, string> = {
  workspace_read: "作業フォルダの読み取り",
  workspace_write: "作業フォルダへの書き込み",
  repo_map: "リポジトリ構成の把握",
  command_execute: "コマンドの実行",
  aoi_tools: "AoiTalk のツール",
  docs_read: "Docs の読み取り",
  docs_write: "Docs の書き込み",
  project_read: "プロジェクトの読み取り",
  project_write: "プロジェクトの書き込み",
  web_read: "Web の閲覧",
  browser_qa: "ブラウザでの動作確認",
  media: "画像・動画などのメディア",
  spotify: "Spotify の操作",
  crowdworks: "CrowdWorks の閲覧と応募案の作成",
  external_action_propose: "外部への操作の提案",
  remote_agent_delegate: "リモート Agent への委任",
  personal_deadline_read: "個人の期限の読み取り",
  personal_deadline_draft: "個人の期限の下書き",
  personal_inventory_read: "個人の在庫の読み取り",
  personal_inventory_draft: "個人の在庫の下書き",
  personal_finance_read: "個人の家計の読み取り",
  personal_career_context: "個人の経歴情報の参照",
};
const ACCESS_LABELS: Record<string, string> = { read: "読み取り", write: "書き込み" };

export function capabilityLabel(id: string): string {
  return CAPABILITY_LABELS[id] ?? id;
}

/** The raw id (and family / access) stays reachable as a tooltip. */
export function capabilityTitle(capability: { id: string; family?: string; access?: string }): string {
  const detail = [capability.family, capability.access ? ACCESS_LABELS[capability.access] ?? capability.access : ""].filter(Boolean).join(" / ");
  return detail ? `${capability.id}（${detail}）` : capability.id;
}
