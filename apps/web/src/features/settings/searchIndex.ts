import { pageTitleForSection } from './sections';

export type SearchEntry = {
  /** セクション key（sections.tsx の key と一致） */
  section: string;
  /** 検索候補に表示する設定名 */
  label: string;
  /** 検索キーワード（スペース区切り） */
  terms: string;
  /** 該当する折りたたみ・行の data-sub（任意） */
  sub?: string | undefined;
  /** 実画面の data-setting / Row label / Disclosure title と照合する文字列（省略時は label） */
  setting?: string | undefined;
};

export const normalizeSearch = (value: string) =>
  value.normalize('NFKC').trim().toLocaleLowerCase();

export const searchIndex: readonly SearchEntry[] = [
  // アカウント
  { section: 'account', label: 'プロフィール画像', terms: 'アイコン アバター 写真 JPEG PNG WebP' },
  { section: 'account', label: '表示名', terms: '名前 ニックネーム ユーザー名' },
  { section: 'account', label: '名前の文字色', terms: 'ユーザー名 色 カラー 自由色 プロフィール' },
  { section: 'account', label: '名前のフォント', terms: 'ユーザー名 書体 ゴシック 明朝 手書き 等幅' },
  { section: 'account', label: '外観', terms: 'アカウントと外観 テーマ ダーク ライト システム 色' },
  { section: 'account', label: 'パスワード', terms: 'ログイン 変更 セキュリティ' },
  { section: 'account', label: 'ログイン名', terms: 'アカウント ID ユーザー名' },
  { section: 'account', label: '権限', terms: '管理者 role ユーザー権限' },
  { section: 'account', label: '認証方式', terms: 'SSO ローカル 認証' },
  { section: 'account', label: '利用環境', terms: 'プロファイル personal enterprise' },

  // 通知
  { section: 'notifications', label: 'ブラウザ通知', terms: '通知 許可 デスクトップ プッシュ' },
  { section: 'notifications', label: '新しいタスクの通知', terms: 'タスク 既定 オン' },
  { section: 'notifications', label: 'タスク開始前の通知', terms: '事前通知のタイミング 分前 リマインダー 予定' },

  // 定型文
  { section: 'snippets', label: '呼び出し名', terms: 'スニペット 定型文 プレフィックス 短縮' },
  { section: 'snippets', label: 'クイック送信', terms: 'スニペット 定型文 即送信' },

  // モデル（以前の呼び名でも見つかるよう「使うモデル」「使用するモデル」を残す）
  { section: 'routes', label: '要約', terms: '使うモデル 使用するモデル 要約 状態分析 ローカルモデル' },
  { section: 'routes', label: '画像認識', terms: '使うモデル 使用するモデル 画像 読み取り vision' },
  { section: 'routes', label: 'クリップ取り込み', terms: '使うモデル 使用するモデル クリップ 取り込み 高精度 clip_ingest' },
  { section: 'routes', label: 'クリップ取り込み（高精度）', terms: '使うモデル 使用するモデル クリップ 取り込み 高精度 clip_ingest_strong' },
  { section: 'routes', label: 'その他の用途', terms: 'コード レビュー 調査 タイトル 画像生成 ルーティング 優先順位', setting: 'その他の用途 コード レビュー 調査 タイトル 画像生成' },
  { section: 'decision', label: '判定モデル', terms: 'DecisionRouter Gemini Decision 2 Jev Torchcast ローカル判定 フォールバック card_difficulty 難易度判定 試行順', setting: '判定モデル DecisionRouter フォールバック順' },
  { section: 'media', label: '画像の読み取り', terms: '画像・音声・動画の読み取り 画像認識 メディア モデルの接続' },
  { section: 'media', label: '動画の読み取り', terms: '画像・音声・動画の読み取り 動画認識 メディア モデルの接続' },
  { section: 'media', label: '音声認識', terms: '画像・音声・動画の読み取り メディア 文字起こし モデル' },
  { section: 'media', label: '動画認識', terms: '画像・音声・動画の読み取り メディア モデル' },

  // AoiDots（自動化と連携）
  { section: 'assignees', label: '担当の選び方', terms: 'AoiDots 担当 役割 順位 温存 同時に動ける担当の人数 選出', sub: 'selection' },
  { section: 'assignees', label: '担当の提供元', terms: 'プロバイダー ログイン 有効 無効 停止', sub: 'providers', setting: '提供元' },
  { section: 'assignees', label: '担当の利用モデル', terms: 'モデル 有効 無効 単価', sub: 'models', setting: 'モデル' },
  { section: 'assignees', label: '学んだスキル', terms: '担当 スキル 手順', sub: 'skills' },
  { section: 'assignees', label: '自動化', terms: '定期実行 予定 スケジュール', sub: 'automation' },
  { section: 'assignees', label: 'リソース', terms: '資源 GPU ブラウザ 占有 解放', sub: 'resources' },
  { section: 'assignees', label: '外部連携', terms: '接続 SNS アカウント 投稿 生成', sub: 'connections' },
  { section: 'assignees', label: '担当の詳細設定', terms: 'コンテキスト キャッシュ コマンド プロンプト', sub: 'advanced', setting: '詳細設定' },

  // 提供元（以前の「モデルの接続」）
  { section: 'connection', label: '提供元', terms: 'モデルの接続 接続設定 プロバイダー OpenAI Gemini Claude Ollama ローカルLLM' },
  { section: 'connection', label: '提供元の状態', terms: '接続状態 稼働 再確認' },
  { section: 'connection', label: '既定モデル', terms: '接続モデル モデル選択 接続先' },
  { section: 'connection', label: 'カスタムモデル ID', terms: '手動入力 モデルID 直接指定 カスタムモデルID', setting: 'カスタムモデル ID カスタムモデルID' },
  { section: 'connection', label: 'Free Team の候補', terms: 'Free Team 予備候補 無料枠', setting: 'Free Team の候補 Free Team 予備候補' },

  // 使用量（以前の「利用枠と料金」）
  { section: 'usage', label: '提供元の使用量', terms: '利用枠と料金 提供元の残り 利用枠 使用率 残量 グラフ クォータ', setting: '提供元の残り 利用枠' },
  { section: 'usage', label: '日次無料枠', terms: '利用枠と料金 無料枠 無料トークン 残り UTC', setting: '日次無料枠 日次無料トークン' },
  { section: 'usage', label: '月のクレジット', terms: '月次配布クレジット 残額 実効上限 契約', setting: '月のクレジット 月次配布クレジット' },
  { section: 'usage', label: '提供元の内訳', terms: '提供元ごとの利用枠 プロバイダー別の利用枠 残量 更新予定 無料トークン 利用枠 クォータ', setting: '提供元ごとの利用枠 プロバイダー別の利用枠 残量 更新予定' },
  { section: 'usage', label: '確認記録と補正値', terms: 'クレジット 月次配布 Duet 確認記録 契約プラン 料金 安全補正値', setting: '安全補正値 確認記録 契約プラン' },
  { section: 'usage', label: 'Claude Duet の残高', terms: '残高を記録 Duet 残高 確認記録 Claude', setting: 'Duet 残高 確認記録' },

  // 機密保護（以前の「機密情報の保護」）
  { section: 'external-sending', label: '送信方針', terms: '外部への送信 外部送信 外部への送信方針 プライバシー 保護 ローカルのみ', setting: '外部送信' },
  { section: 'external-sending', label: '送信前の確認', terms: '外部への送信 外部送信 プライバシー 保護' },
  { section: 'cloud-masking', label: 'クラウドへ送る前に機密情報を伏せる', terms: '機密情報の保護 マスキング クラウド 機密 保護 伏せ字' },
  { section: 'cloud-masking', label: '伏せ字の判断モデル', terms: 'マスキング クラウド 機密 保護 ローカルモデル 停止' },
  { section: 'cloud-masking', label: 'クラウドへの作業依頼', terms: '作業依頼 送り先 マスキング モデル名 管理者', setting: 'クラウドへの作業依頼 クラウド 作業依頼 送り先 モデル名' },

  // 記憶（以前の「AIの記憶」「記憶とスキル」）
  { section: 'memory', label: '自動記憶', terms: 'メモリ AIの記憶 記憶とスキル 自動抽出 会話' },
  { section: 'memory', label: '記憶の管理画面', terms: 'メモリ 一覧 編集 削除' },
  { section: 'skills', label: 'よく頼む作業を見つけて提案する', terms: 'スキル提案 自動提案 頻出作業' },
  { section: 'skills', label: '承認待ちのスキル', terms: 'スキル 承認 却下', setting: '承認待ち スキル 承認 却下' },
  { section: 'skills', label: '過去の提案', terms: 'スキル 履歴 却下 巻き戻し' },

  // 音声（以前の「声と読み上げ」）
  { section: 'voice', label: '対象キャラクター', terms: '声と読み上げ キャラクター アシスタント 音声 TTS 選択' },
  { section: 'voice', label: '読み上げ方式', terms: '声と読み上げ 音声 TTS 読み上げ キャラクター Drama3 VOICEVOX AivisSpeech Irodori Gemini' },
  { section: 'voice', label: '使用モデル', terms: 'Drama3 Irodori Gemini TTS モデル Small Q4_K Q5_K' },
  { section: 'voice', label: 'Drama3 の音声サービス', terms: 'ローカル音声サービス 起動 状態 確認' },
  { section: 'voice', label: 'チャットの返事を自動で読む', terms: '自動読み上げ ローカル読み上げ 端末内' },
  { section: 'voice', label: '音声入力の認識', terms: '音声入力 認識 マイク TinyASR Whisper', setting: '音声入力 認識 マイク TinyASR Whisper' },
  { section: 'voice', label: 'Drama3 の詳細', terms: 'Drama3 感情タグ 参照音声 録音 試聴 固定音声', sub: 'drama' },
  { section: 'voice', label: '生成条件', terms: 'Drama3 シード Temperature Top K Top P', sub: 'drama', setting: 'シード Temperature Top K Top P' },
  { section: 'voice', label: '参照音声の管理', terms: 'Drama3 録音 WAV 文字起こし', sub: 'drama', setting: '参照音声 録音 WAV 文字起こし' },
  { section: 'voice', label: '声デザイン', terms: 'irodori プリセット 声質 演技 Seed', sub: 'voicedesign' },
  { section: 'voice', label: 'この端末での読み上げ', terms: 'ローカル読み上げ chibi tts オフライン yamato mio 話速 WASM ライセンス 導入 削除', sub: 'local-tts' },
  { section: 'voice', label: '話速', terms: '読み上げ速度 スピード ローカルTTS', sub: 'local-tts' },
  { section: 'voice', label: 'WASM 実行経路', terms: 'ランタイム SIMD スレッド 実行方式 ローカルTTS', sub: 'local-tts' },
  { section: 'local-tts-benchmark', label: '端末内の読み上げ速度を計測', terms: 'ベンチマーク 速度 計測 ローカルTTS' },

  // ペット（以前の「画面のペット」）
  { section: 'pet', label: 'ペットを表示する', terms: '画面のペット 表示 オン オフ 表示サイズ マウス 効果音 アニメーション' },
  { section: 'pet', label: '表示サイズ', terms: '画面のペット 大きさ px' },
  { section: 'pet', label: '表示位置', terms: '画面のペット 位置 リセット Home' },
  { section: 'pet', label: '動きと効果音', terms: 'マウス アニメーション 感情エフェクト 効果音 居眠り' },
  { section: 'pet', label: 'サーバーのペット登録とプレビュー', terms: 'ペット サーバー登録 プレビュー 置き換え 削除 Codex' },

  // クリップと資料（以前の「取り込み先と参照資料」）
  { section: 'clip-ingest', label: '取り込み先を追加', terms: '取り込み先と参照資料 クリップ 保存先 振り分け Clip取込先' },
  { section: 'knowledge-sources', label: '会話で参照資料を検索', terms: '会話で使う ナレッジソース 会話でナレッジ検索を使用する 社内Wiki 参照資料 検索', setting: '会話でナレッジ検索を使用する 会話で使う' },
  { section: 'knowledge-sources', label: '登録済みの参照資料', terms: '取り込み先と参照資料 ナレッジソース 一覧 同期 プロジェクト作業領域' },
  { section: 'knowledge-sources', label: '参照資料の検索を試す', terms: 'ナレッジ検索を試す 試験検索 文書 参照資料', setting: 'ナレッジを検索 検索' },
  { section: 'knowledge-sources', label: 'GROWI（社内Wiki）を追加', terms: 'Wiki URL APIトークン ソース追加', setting: 'GROWI 追加 URL APIトークン' },

  // 連携アカウント
  { section: 'connections', label: '連携アカウント', terms: '外部サービス連携 カレンダー Webex Google Drive 健康データ スキャン書類 OAuth' },
  { section: 'connections', label: 'Google カレンダー', terms: '予定 タスク 同期 通知 連携アカウント', sub: 'calendar', setting: 'Google カレンダー' },
  { section: 'connections', label: 'Webex', terms: 'スペース メッセージ 検索 連携アカウント', sub: 'webex', setting: 'Webex' },
  { section: 'connections', label: 'Google Drive（健康データ）', terms: 'Health Sync フォルダ 自動同期 健康', sub: 'drive', setting: 'Google Drive（健康データ）' },
  { section: 'connections', label: 'Google Drive（スキャン書類）', terms: 'OCR AI認識 ゴミ箱 フォルダ 書類', sub: 'drive-documents', setting: 'Google Drive（スキャン書類）' },
  { section: 'cookie-management', label: 'X の Cookie 状態', terms: 'Twitter X Cookie 認証 連携アカウント' },
  { section: 'cookie-management', label: 'X の Cookie ファイルの更新', terms: 'X Cookie アップロード .txt .cookies .har', setting: 'Cookie ファイルの更新' },

  // PCとブラウザ（以前の「パソコンとブラウザ」）
  { section: 'bridge', label: '他のPCの操作を許可', terms: 'パソコンとブラウザ 他のPCの制御 PC接続 Bridge 遠隔操作 Edge', setting: '他のPCの制御 他のPCの操作を許可' },
  { section: 'bridge', label: '使うPCの状態', terms: 'PC接続 オンライン Edge 選択 PC Bridge', setting: '使うPCの状態 接続中のPC' },
  { section: 'bridge', label: 'PC Bridge の導入・ダウンロード', terms: 'Windows クライアント exe ダウンロード', setting: 'PC Bridge ダウンロード' },
  { section: 'browser', label: 'ブラウザ操作を許可', terms: 'Chromium 専用ブラウザ 自動操作' },
  { section: 'browser', label: 'Jevによる自動操作を許可', terms: 'Jev ブラウザ エージェント' },
  { section: 'browser', label: '最大ステップ数', terms: 'ブラウザ 操作上限 ステップ' },
  { section: 'browser', label: '制限時間', terms: 'ブラウザ タイムアウト 秒' },
  { section: 'browser', label: 'Jev APIキー・モデル・従来の経路', terms: 'Jevモデル APIキー 従来のBridge専用経路 詳細設定', setting: '最大ステップ数 制限時間 Jevモデル APIキー 従来のBridge専用経路' },

  // 入出力（以前の「マイク・スピーカー・Discord」）
  { section: 'runtime', label: '入出力と連携', terms: 'マイク・スピーカー・Discord Discord マイク スピーカー コンソール WebUI' },

  // サーバー（以前の「ツールと外部サーバー」）
  { section: 'mcp', label: 'MCP連携', terms: 'ツールと外部サーバー MCPサーバー ツール 外部ツール' },
  { section: 'mcp', label: 'つながっているサーバー', terms: 'MCPサーバー 接続状態 ツール一覧', setting: 'つながっているサーバー MCPサーバー' },
  { section: 'remote', label: '外部への接続', terms: 'ツールと外部サーバー 外部サーバー リモート AoiTalk' },
  { section: 'remote', label: '接続先を追加', terms: '外部サーバー URL トークン', setting: '接続先を追加 サーバーURL トークン' },

  // 管理と記録（専用ページへの入口）
  { section: 'model-lab', label: 'モデルラボ', terms: 'モデル試験場 ベンチマーク 評価 RP ローカルLLM GGUF' },
  { section: 'model-performance', label: 'モデルベンチマーク', terms: '生成速度 TTFT VRAM 実測' },
  { section: 'models', label: 'モデル一覧', terms: '提供元 導入済み ローカル インストール' },
  { section: 'lifecycle', label: '採用・評価の記録', terms: '採否理由 導入日 用途 測定条件' },
  { section: 'users', label: 'ユーザー管理', terms: 'メールアドレス 権限 ローカルユーザー 利用者' },
  { section: 'cli', label: 'CLIセッション', terms: '開発CLI メッセージ 作業フォルダ' },
  { section: 'feedback', label: 'フィードバック', terms: '解決済み 自動記録 エラー 報告' },
  { section: 'history', label: 'ログイン履歴', terms: 'IP 失敗理由 認証 監査' },
];

export type SearchMatch = SearchEntry & {
  pageTitle: string;
};

export function searchSettings(query: string, visibleKeys: ReadonlySet<string>): SearchMatch[] {
  const normalized = normalizeSearch(query);
  if (!normalized) return [];
  const tokens = normalized.split(/\s+/).filter(Boolean);
  if (!tokens.length) return [];

  const matched: { entry: SearchMatch; rank: number }[] = [];
  for (const item of searchIndex) {
    if (!visibleKeys.has(item.section)) continue;
    const pageTitle = pageTitleForSection(item.section);
    const labelNorm = normalizeSearch(item.label);
    const haystack = normalizeSearch([item.label, item.terms, item.section, pageTitle].join(' '));
    if (!tokens.every(token => haystack.includes(token))) continue;
    const rank = labelNorm === normalized ? 0 : labelNorm.startsWith(normalized) ? 1 : labelNorm.includes(normalized) ? 2 : 3;
    matched.push({ entry: { ...item, pageTitle }, rank });
  }
  matched.sort((a, b) => a.rank - b.rank);
  return matched.map(m => m.entry);
}
