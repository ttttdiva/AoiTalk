export const DOCS_NAV_LABEL = "Docs";
export const DOCS_ROUTE = "/docs";
export const PROJECT_INFORMATION_HUB_TITLE = "プロジェクト";
export const PROJECT_HUB_TITLES = [PROJECT_INFORMATION_HUB_TITLE, "案件情報"];
export const PROJECT_LIST_TITLE = "プロジェクト一覧";

export const DOCS_NODE_TYPES = ["node", "search", "day", "system"] as const;
export type DocsNodeType = (typeof DOCS_NODE_TYPES)[number];

export const DOCS_BASE_TYPES = [
  "note",
  "task",
  "decision",
  "risk",
  "question",
  "meeting",
  "person",
  "vendor",
  "device",
  "spec",
  "estimate",
  "evidence",
  "email",
  "url",
  "project",
  "project_information",
  "day",
  "record",
] as const;

export type DocsBaseType = (typeof DOCS_BASE_TYPES)[number];

export const DOCS_FIELD_TYPES = [
  "text",
  "long_text",
  "options",
  "options_from_supertag",
  "number",
  "date",
  "checkbox",
  "url",
  "email",
  "user",
  "reference",
] as const;
export type DocsFieldType = (typeof DOCS_FIELD_TYPES)[number];

export type DefaultDocsField = {
  name: string;
  systemKey?: string;
  fieldType: DocsFieldType;
  required?: boolean;
  options?: Record<string, unknown>;
  defaultValue?: unknown;
};

export type DefaultDocsSupertag = {
  name: string;
  systemKey?: string;
  baseType: DocsBaseType;
  parentName?: string;
  description: string;
  icon: string;
  color: string;
  fields: DefaultDocsField[];
  pinnedFieldKeys: string[];
  templateJson: Record<string, unknown>;
  aiInstructions: string;
  configJson?: Record<string, unknown>;
  parentSystemKey?: string;
};

function scaffold(blocks: Array<{ type: string; text: string }>) {
  return { format: "doc_block_template", blocks };
}

export const DEFAULT_DOCS_SUPERTAGS: DefaultDocsSupertag[] = [
  {
    name: "アルバム",
    systemKey: "album",
    baseType: "record",
    description: "写真とイベントの参加記録",
    icon: "images",
    color: "#0e7490",
    pinnedFieldKeys: ["開催日", "場所"],
    fields: [
      { name: "関連イベント", systemKey: "album_event", fieldType: "reference" },
      { name: "関連人物", systemKey: "album_person", fieldType: "reference" },
      { name: "開催日", systemKey: "album_date", fieldType: "date" },
      { name: "場所", systemKey: "album_place", fieldType: "text" },
    ],
    templateJson: {},
    aiInstructions: "イベントや訪問の写真を1つのアルバムにまとめ、参加メモはDocs本文へ書く。イベントや人物は既存ノードを参照する。",
  },
  { name: "Card", systemKey: "card", baseType: "record", description: "", icon: "square", color: "#6366f1", pinnedFieldKeys: [], templateJson: {}, configJson: { default_layout: "cards", clip_eligible: true }, aiInstructions: "1 つの情報を 1 枚のカードにする。タイトルは短い名称、descriptionは1文のリード、要点は3行以内。", fields: [{ name: "出典", fieldType: "url" }] },
  { name: "生成プロンプト", systemKey: "generation_prompt", parentSystemKey: "card", baseType: "record", description: "", icon: "square", color: "#6366f1", pinnedFieldKeys: [], templateJson: {}, configJson: { default_layout: "cards", clip_eligible: true }, aiInstructions: "画像・動画生成のプロンプトと作例を1ノードで管理する。プロンプトとネガティブは原文のまま。作例画像は子の画像行。ジャンルは短い名詞。", fields: [
    { name: "用途", fieldType: "options", options: { values: ["画像", "動画"] } }, { name: "ツール", fieldType: "text" }, { name: "モデル", fieldType: "text" }, { name: "プロンプト", fieldType: "long_text", options: { verbatim: true } }, { name: "ネガティブ", fieldType: "long_text", options: { verbatim: true } }, { name: "パラメータ", fieldType: "long_text" }, { name: "ジャンル", fieldType: "options", options: { values: [] } }, { name: "LoRA", fieldType: "text" }
  ] },

  {
    name: "モデルベンチマーク",
    systemKey: "model_benchmark",
    baseType: "record",
    description: "モデル性能の計測1回=1レコード。数値は型付きフィールドで保持し表・グラフで比較する",
    icon: "gauge",
    color: "#8b5cf6",
    templateJson: {},
    pinnedFieldKeys: ["モデル名", "生成速度 (tok/s)", "応答完了時間 (秒)", "VRAM使用量 (GB)", "タスク所要時間 (秒)", "タスク成功率 (%)"],
    configJson: {
      default_layout: "dashboard",
      accent_color: "#8b5cf6",
      amount_field_key: "model_benchmark_tokens_per_second",
      category_field_key: "model_benchmark_model_name",
      date_field_key: "model_benchmark_measured_at",
      dashboard_aggregation: "average",
    },
    fields: [
      { name: "モデル名", systemKey: "model_benchmark_model_name", fieldType: "text", required: true },
      { name: "生成速度 (tok/s)", systemKey: "model_benchmark_tokens_per_second", fieldType: "number" },
      { name: "応答完了時間 (秒)", systemKey: "model_benchmark_completion_seconds", fieldType: "number" },
      { name: "TTFT (秒)", systemKey: "model_benchmark_ttft_seconds", fieldType: "number" },
      { name: "VRAM使用量 (GB)", systemKey: "model_benchmark_vram_gb", fieldType: "number" },
      { name: "タスク所要時間 (秒)", systemKey: "model_benchmark_task_seconds", fieldType: "number" },
      { name: "タスク成功率 (%)", systemKey: "model_benchmark_task_success_rate", fieldType: "number" },
      { name: "ツール呼び出し数", systemKey: "model_benchmark_tool_calls", fieldType: "number" },
      { name: "ツールエラー数", systemKey: "model_benchmark_tool_errors", fieldType: "number" },
      { name: "計測日時", systemKey: "model_benchmark_measured_at", fieldType: "date" },
    ],
    aiInstructions: "モデル性能の計測は1回=1ノードで記録する。生Markdown（見出し・表）を本文へ貼らない。モデル名・生成速度・応答完了時間・VRAM使用量・TTFT・タスク所要時間・タスク成功率・ツール呼び出し数・ツールエラー数・計測日時は必ず型付きフィールドへ入れ、数値は単位なしの数値で保存する。",
  },
  {
    name: "家計簿",
    systemKey: "ledger_entry",
    baseType: "record",
    description: "日々の支出・収入とレシートを記録する家計簿レコード",
    icon: "wallet",
    color: "#10b981",
    templateJson: {},
    pinnedFieldKeys: ["取引日", "金額", "区分", "カテゴリ"],
    configJson: {
      default_layout: "dashboard",
      accent_color: "#10b981",
      theme_preset: "emerald",
      date_field_key: "ledger_date",
      amount_field_key: "ledger_amount",
      category_field_key: "ledger_category",
      kind_field_key: "ledger_kind",
    },
    fields: [
      { name: "取引日", systemKey: "ledger_date", fieldType: "date", required: true, options: { default: "today" } },
      { name: "金額", systemKey: "ledger_amount", fieldType: "number", required: true, options: { currency: "JPY", integer: true } },
      { name: "区分", systemKey: "ledger_kind", fieldType: "options", required: true, options: { values: ["支出", "収入"] }, defaultValue: "支出" },
      {
        name: "カテゴリ",
        systemKey: "ledger_category",
        fieldType: "options",
        options: {
          values: [
            "食費", "日用品", "交通費", "住居・光熱", "通信",
            "趣味・娯楽", "交際費", "医療・健康", "衣服・美容",
            "教育・書籍", "旅行・イベント", "給与・収入", "その他",
          ],
        },
        defaultValue: "食費",
      },
      { name: "店舗・購入先", systemKey: "ledger_merchant", fieldType: "text" },
      {
        name: "支払い方法",
        systemKey: "ledger_payment_method",
        fieldType: "options",
        options: { values: ["現金", "クレジットカード", "電子マネー", "QR決済", "口座振替", "その他"] },
      },
      { name: "関連ノード", systemKey: "ledger_related_node", fieldType: "reference" },
      { name: "重複防止キー", systemKey: "ledger_dedupe_key", fieldType: "text" },
    ],
    aiInstructions: "1取引=1ノードとして家計簿に記録する。金額は必ず整数円（JPY）で保存し、不明な項目は推測せず空にする。",
  },
  {
    name: "家計簿予算",
    systemKey: "ledger_budget",
    baseType: "record",
    description: "月別・カテゴリ別の家計簿予算設定",
    icon: "piggy-bank",
    color: "#0ea5e9",
    templateJson: {},
    pinnedFieldKeys: ["対象月", "カテゴリ", "予算額"],
    configJson: {
      default_layout: "table",
      accent_color: "#0ea5e9",
    },
    fields: [
      { name: "対象月", systemKey: "ledger_budget_month", fieldType: "text", required: true },
      {
        name: "カテゴリ",
        systemKey: "ledger_budget_category",
        fieldType: "options",
        required: true,
        options: {
          values: [
            "全体", "食費", "日用品", "交通費", "住居・光熱", "通信",
            "趣味・娯楽", "交際費", "医療・健康", "衣服・美容",
            "教育・書籍", "旅行・イベント", "その他",
          ],
        },
        defaultValue: "全体",
      },
      { name: "予算額", systemKey: "ledger_budget_amount", fieldType: "number", required: true, options: { currency: "JPY", integer: true } },
    ],
    aiInstructions: "月別・カテゴリ別の予算を1設定=1ノードで管理する。対象月はYYYY-MMまたはdefault。予算額は整数円。",
  },
  {
    name: "案件情報",
    systemKey: "project_info",
    baseType: "project_information",
    description: "案件概要、体制、決定事項、課題、タスク、参照をまとめる正本ページ",
    icon: "book-open",
    color: "#2563eb",
    pinnedFieldKeys: ["Project", "Page Role", "Progress Digest"],
    fields: [
      { name: "Project", fieldType: "reference", required: true, options: { default: "ancestor_project" } },
      { name: "Page Role", fieldType: "options", options: { values: ["canonical", "child", "archive"] }, defaultValue: "canonical" },
      { name: "Agent Update Policy", fieldType: "long_text", defaultValue: { require_source_refs: true, preserve_headings: true } },
      { name: "Q&A Enabled", fieldType: "checkbox", defaultValue: true },
      { name: "Source Scope", fieldType: "long_text", defaultValue: { conversations: "project", docs: "project", records: "project" } },
      { name: "Progress Digest", fieldType: "text" },
    ],
    templateJson: scaffold([
      { type: "heading_1", text: "概要" },
      { type: "heading_2", text: "体制" },
      { type: "heading_2", text: "決定事項" },
      { type: "heading_2", text: "課題" },
      { type: "heading_2", text: "タスク" },
      { type: "heading_2", text: "参照" },
    ]),
    aiInstructions: "このページを案件情報の正本として扱う。本文更新では既存見出しを尊重し、根拠とrevisionを必ず残す。",
  },
  {
    name: "Task",
    systemKey: "task",
    baseType: "task",
    description: "次アクションや作業項目",
    icon: "check-square",
    color: "#22c55e",
    pinnedFieldKeys: ["状態", "期日"],
    fields: [
      { name: "状態", systemKey: "task_status", fieldType: "options", options: { values: ["todo", "doing", "done"] }, defaultValue: "todo" },
      { name: "開始", systemKey: "task_start", fieldType: "date" },
      { name: "期日", systemKey: "task_due", fieldType: "date", options: { default: "today" } },
      { name: "優先度", systemKey: "task_priority", fieldType: "options", options: { values: ["low", "normal", "high", "urgent"] }, defaultValue: "normal" },
      { name: "担当", fieldType: "text" },
      { name: "案件", systemKey: "task_project", fieldType: "reference", options: { default: "ancestor_project" } },
    ],
    templateJson: scaffold([{ type: "paragraph", text: "完了条件: " }]),
    aiInstructions: "作業項目として、状態・期日・担当・案件を明示して更新する。完了時は根拠になる会話やDocs参照を残す。",
  },
  {
    name: "メール",
    systemKey: "email",
    baseType: "email",
    description: "プロジェクトへ取り込んだメールの恒久記録",
    icon: "mail",
    color: "#0284c7",
    pinnedFieldKeys: ["メール日時", "From", "Message-ID"],
    fields: [
      { name: "件名", systemKey: "email_subject", fieldType: "text" },
      { name: "メール日時", systemKey: "email_date", fieldType: "text" },
      { name: "From", systemKey: "email_from", fieldType: "text" },
      { name: "To", systemKey: "email_to", fieldType: "long_text" },
      { name: "CC", systemKey: "email_cc", fieldType: "long_text" },
      { name: "BCC", systemKey: "email_bcc", fieldType: "long_text" },
      { name: "Message-ID", systemKey: "email_message_id", fieldType: "text" },
      { name: "In-Reply-To", systemKey: "email_in_reply_to", fieldType: "text" },
      { name: "References", systemKey: "email_references", fieldType: "long_text" },
      { name: "本文", systemKey: "email_body", fieldType: "long_text" },
      { name: "元ファイル名", systemKey: "email_source_filename", fieldType: "text" },
      { name: "元ファイルのプロジェクト内パス", systemKey: "email_source_path", fieldType: "text" },
      { name: "重複判定キー", systemKey: "email_dedupe_key", fieldType: "text" },
    ],
    templateJson: scaffold([{ type: "paragraph", text: "本文" }]),
    aiInstructions: "1メール=1ノード。同じプロジェクトの過去メールに関する質問では、ヘッダーと本文を根拠として使う。",
  },
  {
    name: "メールメッセージ",
    systemKey: "email_message",
    baseType: "email",
    description: "メール原本の引用チェーンから復元した、個別に参照できる1通",
    icon: "mail-open",
    color: "#0ea5e9",
    pinnedFieldKeys: ["送信日時", "From"],
    fields: [
      { name: "件名", systemKey: "email_message_subject", fieldType: "text" },
      { name: "送信日時", systemKey: "email_message_date", fieldType: "text" },
      { name: "From", systemKey: "email_message_from", fieldType: "text" },
      { name: "To", systemKey: "email_message_to", fieldType: "long_text" },
      { name: "CC", systemKey: "email_message_cc", fieldType: "long_text" },
      { name: "本文", systemKey: "email_message_body", fieldType: "long_text" },
      { name: "原本", systemKey: "email_message_source", fieldType: "reference" },
      { name: "復元キー", systemKey: "email_message_source_key", fieldType: "text" },
    ],
    templateJson: scaffold([]),
    aiInstructions: "メールの経緯を裏付ける個別メッセージ。要約の事実は該当メッセージへ直接リンクする。",
  },
  {
    name: "Inbox項目",
    systemKey: "work_intake",
    baseType: "record",
    description: "/inboxで受け付けた問い合わせ・依頼・情報共有の管理単位",
    icon: "inbox",
    color: "#6366f1",
    pinnedFieldKeys: ["Inbox ID", "対応状態", "受付日時"],
    fields: [
      { name: "Inbox ID", systemKey: "inbox_item_id", fieldType: "text" },
      { name: "分類", systemKey: "inbox_classification", fieldType: "options", options: { values: ["質問", "依頼", "情報共有"] } },
      { name: "対応状態", systemKey: "inbox_status", fieldType: "options", options: { values: ["受付", "対応中", "確認待ち", "レビュー待ち", "完了", "保存のみ"] }, defaultValue: "受付" },
      { name: "受付元", systemKey: "inbox_source_type", fieldType: "options", options: { values: ["チャット", "メール", "複合"] } },
      { name: "受付日時", systemKey: "inbox_received_at", fieldType: "date" },
      { name: "最終更新", systemKey: "inbox_last_updated_at", fieldType: "date" },
      { name: "受付内容", systemKey: "inbox_instruction", fieldType: "long_text" },
      { name: "取りまとめ", systemKey: "inbox_summary", fieldType: "long_text" },
    ],
    templateJson: scaffold([]),
    aiInstructions: "1回の/inbox受付を1つのInbox項目として扱う。概要を最優先し、内容に必要な章だけを作る。複数回の応酬は経緯を意味的に要約し、各事実の直下へ根拠をリンクする。確認事項・次の対応・参考資料・更新履歴を固定で作らない。追加情報は同じUUIDの文書全体へ統合し、新しい項目を推測で作らない。",
  },
  {
    name: "Day",
    systemKey: "day",
    baseType: "day",
    description: "日付単位のキャプチャと日次メモ",
    icon: "calendar",
    color: "#0ea5e9",
    pinnedFieldKeys: ["日付"],
    fields: [
      { name: "日付", fieldType: "date", options: { default: "today" } },
    ],
    templateJson: scaffold([{ type: "heading_2", text: "Capture" }, { type: "heading_2", text: "Notes" }]),
    aiInstructions: "日次ページは一時キャプチャの入口として扱い、案件に属する情報は適切な案件ページへ移す。",
  },
  {
    name: "Meeting",
    systemKey: "meeting",
    baseType: "meeting",
    description: "会議メモと議事",
    icon: "calendar-days",
    color: "#a855f7",
    pinnedFieldKeys: ["日時", "出席者"],
    fields: [
      { name: "日時", systemKey: "meeting_date", fieldType: "date", options: { default: "today" } },
      { name: "出席者", fieldType: "text" },
      { name: "案件", fieldType: "reference", options: { default: "ancestor_project" } },
    ],
    templateJson: scaffold([{ type: "heading_2", text: "議題" }, { type: "heading_2", text: "決定事項" }, { type: "heading_2", text: "宿題" }]),
    aiInstructions: "会議メモは議題、決定、宿題、未確認事項を分ける。後続のDecisionやTaskへつながる根拠として扱う。",
  },
  {
    name: "Person",
    systemKey: "person",
    baseType: "person",
    description: "関係者",
    icon: "user",
    color: "#ec4899",
    pinnedFieldKeys: ["所属"],
    fields: [
      { name: "所属", fieldType: "text" },
      { name: "連絡先", fieldType: "text" },
      { name: "役割", fieldType: "text" },
    ],
    templateJson: scaffold([{ type: "paragraph", text: "担当領域: " }]),
    aiInstructions: "人物情報は所属・連絡先・役割を区別して扱う。推測の個人情報は書かない。",
  },
  {
    name: "Contact", systemKey: "contact", baseType: "person",
    description: "知人連絡帳の人物", icon: "user", color: "#ec4899",
    pinnedFieldKeys: ["関係", "所属"], templateJson: {},
    fields: [
      { name: "関係", systemKey: "contact_relationship", fieldType: "text" },
      { name: "所属", systemKey: "contact_affiliation", fieldType: "text" },
      { name: "連絡先", systemKey: "contact_details", fieldType: "text" },
      { name: "知り合った経緯", systemKey: "contact_met", fieldType: "long_text" },
    ],
    aiInstructions: "知人を1人1ノードで管理する。推測で同一人物を結合せず、曖昧な候補は確認する。アカウントと交流は別ノードで人物を参照する。",
  },
  {
    name: "ContactAccount", systemKey: "contact_account", baseType: "record",
    description: "知人が共有したアカウント", icon: "at-sign", color: "#8b5cf6",
    pinnedFieldKeys: ["人物", "サービス", "ID"], templateJson: {},
    fields: [
      { name: "人物", systemKey: "contact_account_person", fieldType: "reference" },
      { name: "サービス", systemKey: "contact_account_platform", fieldType: "text" },
      { name: "ID", systemKey: "contact_account_handle", fieldType: "text" },
      { name: "URL", systemKey: "contact_account_url", fieldType: "url" },
      { name: "役割", systemKey: "contact_account_role", fieldType: "text" },
    ],
    aiInstructions: "ユーザーが知るアカウントを1件1ノードで記録し人物を参照する。未公開の別名義を推測しない。",
  },
  {
    name: "ContactInteraction", systemKey: "contact_interaction", baseType: "record",
    description: "知人との交流・共有記録", icon: "message-circle", color: "#0ea5e9",
    pinnedFieldKeys: ["人物", "日時"], templateJson: {},
    fields: [
      { name: "人物", systemKey: "contact_interaction_person", fieldType: "reference" },
      { name: "日時", systemKey: "contact_interaction_date", fieldType: "date" },
      { name: "出典URL", systemKey: "contact_interaction_source_url", fieldType: "url" },
      { name: "出典", systemKey: "contact_interaction_source", fieldType: "reference" },
      { name: "元の内容", systemKey: "contact_interaction_original", fieldType: "long_text" },
      { name: "要約・メモ", systemKey: "contact_interaction_summary", fieldType: "long_text" },
    ],
    aiInstructions: "交流や共有を1件ずつ記録し、元の内容と要約を分ける。添付や出典を保持し、共有者を作者と決めつけない。",
  },
  {
    name: "Device",
    baseType: "device",
    description: "機材、製品、構成要素",
    icon: "cpu",
    color: "#06b6d4",
    pinnedFieldKeys: ["型番"],
    fields: [
      { name: "型番", fieldType: "text" },
      { name: "数量", fieldType: "number" },
      { name: "用途", fieldType: "text" },
    ],
    templateJson: scaffold([{ type: "paragraph", text: "構成上の役割: " }]),
    aiInstructions: "機器は型番、数量、用途、関連仕様を分けて記録する。曖昧な数量は要確認へ回す。",
  },
  {
    name: "Evidence",
    baseType: "evidence",
    description: "候補や判断の根拠となる証跡（対象候補・出典・信頼度で管理）",
    icon: "file-check",
    color: "#14b8a6",
    pinnedFieldKeys: ["対象候補", "信頼度"],
    fields: [
      { name: "対象候補", fieldType: "reference" },
      { name: "出典", fieldType: "text" },
      { name: "信頼度", fieldType: "options", options: { values: ["低", "中", "高"] }, defaultValue: "中" },
      { name: "案件", fieldType: "reference", options: { default: "ancestor_project" } },
    ],
    templateJson: scaffold([{ type: "quote", text: "根拠: " }]),
    aiInstructions: "Evidenceは候補や判断の根拠として使う。対象候補・出典・信頼度を分けて記録し、本文には出典と要約を残す。",
  },
  {
    name: "Candidate",
    systemKey: "candidate",
    baseType: "note",
    description: "製品候補。製品・台数・価格・状態を保持し、Evidenceで根拠を裏付ける",
    icon: "package",
    color: "#f97316",
    pinnedFieldKeys: ["状態", "本体価格"],
    fields: [
      { name: "製品", fieldType: "reference" },
      { name: "台数", fieldType: "number" },
      { name: "本体価格", fieldType: "number" },
      { name: "ケーブル価格", fieldType: "number" },
      { name: "状態", fieldType: "options", options: { values: ["第一候補", "代替案", "不成立", "採用"] }, defaultValue: "第一候補" },
    ],
    templateJson: scaffold([{ type: "paragraph", text: "選定理由: " }]),
    aiInstructions: "製品候補として、製品・台数・本体価格・ケーブル価格・状態を分けて記録する。根拠はEvidenceで裏付け、状態は採用/不成立まで更新する。",
  },
];

export function normalizeDocsNodeType(value: unknown): DocsNodeType {
  if (value === "page" || value === "block" || value === "object") return "node";
  return DOCS_NODE_TYPES.includes(value as DocsNodeType)
    ? (value as DocsNodeType)
    : "node";
}

export function normalizeDocsBaseType(value: unknown): DocsBaseType {
  return DOCS_BASE_TYPES.includes(value as (typeof DOCS_BASE_TYPES)[number])
    ? (value as DocsBaseType)
    : "note";
}

export function normalizeDocsFieldType(value: unknown): DocsFieldType {
  if (value === "select" || value === "multi_select") return "options";
  if (value === "node_ref" || value === "multi_node_ref" || value === "project_ref" || value === "task_ref") {
    return "reference";
  }
  if (value === "datetime") return "date";
  if (value === "json") return "long_text";
  return DOCS_FIELD_TYPES.includes(value as DocsFieldType)
    ? (value as DocsFieldType)
    : "text";
}
