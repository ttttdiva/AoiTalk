import { lazy, type Component } from 'solid-js';
import { autonomous, remoteAvailable, type ScreenProps } from '../../platform';
import { persona } from '../../shell/persona';
import type { IconName } from './Section';
import Account from './Account';
import Notifications from './Notifications';
import Memory from './Memory';
const ManagementEntries = lazy(() => import('./ManagementEntries'));

const PetSettings = persona.loadPetSettings && lazy(persona.loadPetSettings);
// edition:personal begin voice
const VoiceSettings = lazy(() => import('./VoiceSettings'));
const LocalTtsBenchmark = lazy(() => import('./LocalTts'), { export: 'LocalTtsBenchmark' });
// edition:personal end voice
const voiceGroup = persona.available ? `声と${persona.noun}` : '声';
const SnippetSettings = lazy(() => import('./SnippetSettings'));
const Knowledge = lazy(() => import('./KnowledgeSources'));
const ClipTargets = lazy(() => import('./ClipTargets'));
const CloudMasking = lazy(() => import('./CloudMasking'));
const Feedback = lazy(() => import('./Feedback'));
const History = lazy(() => import('./History'));
// edition:personal begin sns
const Cookies = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined : lazy(() => import('./CookieSettings'));
// edition:personal end sns
// edition:personal begin personal
const Assignees = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined : lazy(() => import('./assignees/SettingsTab'));
// edition:personal end personal
const Models = lazy(() => import('./Models'));
const ModelConnection = lazy(() => import('./ModelConnection'));
const MediaReading = lazy(() => import('./PreferenceModes'), { export: 'MediaReading' });
const ExternalSending = lazy(() => import('./PreferenceModes'), { export: 'ExternalSending' });
const ModelPerformance = lazy(() => import('./ModelPerformance'));
const Quotas = lazy(() => import('./Quotas'));
const Routes = lazy(() => import('./ModelRoutes'));
const DecisionModels = lazy(() => import('./DecisionModels'));
const Lifecycle = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined : lazy(() => import('./Lifecycle'));
const Bridge = lazy(() => import('./Connections'), { export: 'Bridge' });
const Cli = lazy(() => import('./Connections'), { export: 'Cli' });
const Trash = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined : lazy(() => import('./Trash'));
const Users = lazy(() => import('./Users'));
const SkillSuggestions = lazy(() => import('./SkillSuggestions'));

type Extension = { default: Component<{ screen: ScreenProps }> };
const extensions = new Map<string, Component<{ screen: ScreenProps }>>();
if (import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise') {
  for (const [path, load] of Object.entries(import.meta.glob<Extension>(
    '../personal-integrations/{Browser,ConnectedAccounts,Mcp,RemoteServers,Runtime}.tsx',
  ))) {
    const name = path.split('/').at(-1)?.split('.')[0]?.toLowerCase();
    if (name) extensions.set(name === 'connectedaccounts' ? 'connections' : name === 'remoteservers' ? 'remote' : name, lazy(load));
  }
}

const personal = (screen: ScreenProps) =>
  import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' && screen.capabilities?.profile === 'personal';
const enterprise = (screen: ScreenProps) => screen.capabilities?.profile === 'enterprise';
const admin = (screen: ScreenProps) => screen.user?.role === 'admin';

export type Definition = {
  group: string;
  key: string;
  title: string;
  icon: IconName;
  kind: 'section' | 'page' | 'link';
  component: Extension['default'] | undefined;
  skeletonRows: number;
  terms: string;
  visible: (screen: ScreenProps) => boolean;
  /** 専用ページを開いた時にサイドバーで選択状態にする親ページkey */
  parentPage?: string | undefined;
};

export type PageDefinition = {
  group: string;
  key: string;
  title: string;
  icon: IconName;
  sectionKeys: readonly string[];
};

export type VisiblePage = PageDefinition & {
  sections: Definition[];
};

function def(
  group: string,
  key: string,
  title: string,
  icon: IconName,
  kind: 'section' | 'page' | 'link',
  component: Extension['default'] | undefined,
  skeletonRows: number,
  terms: string,
  visible: (screen: ScreenProps) => boolean = () => true,
  parentPage?: string,
): Definition {
  return { group, key, title, icon, kind, component, skeletonRows, terms, visible, parentPage };
}

export const sections: Definition[] = [
  // ===== 個人 =====
  def('個人', 'account', 'アカウント', 'personal', 'section', Account, 4,
    '画像 外観 テーマ ユーザー名 表示名 権限 認証方式 プロファイル パスワード', () => true),
  def('個人', 'notifications', '通知', 'notifications', 'section', Notifications, 3,
    '返事がいる時に知らせる スマホ Web Push ブラウザ通知 新しいタスク 分前 タイミング 事前通知', () => true),
  def('個人', 'snippets', 'スニペット', 'edit', 'section', SnippetSettings, 3,
    '呼び出し名 本文 説明 クイック送信 定型文', () => true),
  def('個人', 'memory', '記憶', 'memories', 'section', Memory, 2,
    'AIの記憶 自動記憶 メモリ memories 個人Agent', () => true),
  def('個人', 'skills', 'スキル提案', 'automation', 'section', SkillSuggestions, 3,
    'skill スキル よく頼む作業 頻出 承認 却下 巻き戻し', enterprise),

  // ===== AIとモデル =====
  def('AIとモデル', 'routes', 'モデル', 'agents', 'section', Routes, 5,
    '使うモデル 使用するモデル モデルの切り替え 要約 画像認識 クリップ取り込み コード レビュー 調査 タイトル 料金 強さ 画像生成', () => true),
  def('AIとモデル', 'decision', '判定モデル', 'agents', 'section', DecisionModels, 3,
    'DecisionRouter Gemini Decision 2 Jev Torchcast ローカル判定 フォールバック card_difficulty 難易度判定 試行順', () => true),
  def('AIとモデル', 'media', '読み取り', 'files', 'section', MediaReading, 4,
    '画像・音声・動画の読み取り 画像認識 音声認識 動画認識 メディア', () => true),
  // edition:personal begin personal
  def('AIとモデル', 'assignees', 'AoiDots', 'agents', 'page', Assignees, 5,
    'AoiDots 担当の選び方 同時に動ける担当の人数 提供元 プロバイダー 選出 スキル 自動化 資源 リソース 接続 外部連携 温存 プロンプト', screen => autonomous(screen.capabilities)),
  // edition:personal end personal
  def('AIとモデル', 'connection', '提供元', 'server', 'section', ModelConnection, 4,
    'モデルの接続 既定モデル カスタムモデルID Free Team', () => true),
  def('AIとモデル', 'cloud-masking', 'クラウド送信', 'status', 'section', CloudMasking, 3,
    'クラウド送信の保護 マスキング 伏せ字 機密 クラウド masking 作業依頼 送り先', () => true),
  def('AIとモデル', 'external-sending', '外部送信', 'external', 'section', ExternalSending, 2,
    '外部への送信 送信方針 送信前の確認 ローカルのみ', () => true),
  def('AIとモデル', 'usage', '使用量', 'reports', 'section', Quotas, 5,
    '利用枠と料金 安全補正値 クレジット 無料トークン Duet 確認記録 契約 利用枠', () => true),

  // edition:personal begin voice
  // ===== 声とキャラクター（Drama3・ローカル読み上げ・声デザインを1つに統合） =====
  def(voiceGroup, 'voice', '音声', 'volume', 'section', VoiceSettings, 5,
    `キャラクター ${persona.noun} ${persona.settingsTerms ?? ''} ローカル読み上げ chibi tts 音声 オフライン yamato mio 話速 WASM ライセンス drama3 感情タグ 参照音声 録音 試聴 声デザイン irodori プリセット 声質 演技 Seed`,
    personal),
  def(voiceGroup, 'local-tts-benchmark', '端末内の読み上げ速度を計測', 'reports', 'page', LocalTtsBenchmark, 2,
    '読み上げ ベンチマーク 速度 計測', screen => personal(screen) && screen.capabilities?.features.tts_output === true, 'voice'),
  // edition:personal end voice
  def(voiceGroup, 'pet', 'ペット', 'flag', 'section', PetSettings, 4,
    '画面のペット 表示サイズ マウス 効果音 ペット アニメーション',
    screen => personal(screen) && screen.capabilities?.features.entertainment === true),

  // ===== 取り込みと連携 =====
  def('取り込みと連携', 'clip-ingest', 'クリップ取り込み先', 'docs', 'section', ClipTargets, 3,
    'Clip取込先 保存先 説明', () => true),
  def('取り込みと連携', 'knowledge-sources', 'ナレッジソース', 'files', 'section', Knowledge, 3,
    '知識ソース GROWI ワークスペース 検索', () => true),
  // edition:personal begin personal
  def('取り込みと連携', 'assignees', '自動化と連携', 'automation', 'page', Assignees, 3,
    '自動化 資源 リソース 外部連携', screen => personal(screen) && screen.capabilities?.features.autonomous_agent_runtime === false),
  // edition:personal end personal
  def('取り込みと連携', 'connections', '外部サービス連携', 'external', 'section', extensions.get('connections'), 4,
    'カレンダー Webex Google Drive 健康データ スキャン書類 OAuth', personal),
  // edition:personal begin sns
  def('取り込みと連携', 'cookie-management', 'Cookie管理', 'tag', 'section', Cookies, 2,
    'X Cookie', personal),
  // edition:personal end sns
  // edition:personal begin voice
  def('取り込みと連携', 'runtime', '入出力', 'mic', 'section', extensions.get('runtime'), 4,
    'Discord マイク スピーカー コンソール WebUI', personal),
  // edition:personal end voice
  def('取り込みと連携', 'browser', 'ブラウザ操作', 'apps', 'section', extensions.get('browser'), 3,
    'Jev ステップ 制限時間 Chromium Edge', personal),
  def('取り込みと連携', 'mcp', 'MCPサーバー', 'jobs', 'section', extensions.get('mcp'), 3,
    'ツール MCP', personal),
  def('取り込みと連携', 'bridge', 'PC接続', 'headset', 'section', Bridge, 3,
    'Bridge 他のPC Edge', () => true),
  def('取り込みと連携', 'remote', '外部サーバー', 'server', 'section', extensions.get('remote'), 3,
    '接続先 URL トークン 外部接続', remoteAvailable),

  // ===== 管理と記録 =====
  def('管理と記録', 'tools', '管理と記録', 'apps', 'section', ManagementEntries, 4,
    '専用ページ 入口 一覧 試験', () => true),

  // 専用ページ定義（サイドバーには並べず、親ページ「管理と記録」から開く）
  // edition:personal begin personal
  def('管理と記録', 'model-lab', 'モデルラボ', 'jobs', 'link', undefined, 8,
    'モデル試験場 ベンチマーク benchmark 評価 RP ローカルLLM GGUF 試験 実行ログ ターン 生成条件',
    screen => admin(screen) && personal(screen), 'tools'),
  // edition:personal end personal
  def('管理と記録', 'model-performance', 'モデルベンチマーク', 'reports', 'page', ModelPerformance, 6,
    '生成速度 TTFT VRAM 実測', () => true, 'tools'),
  def('管理と記録', 'models', 'モデル一覧', 'server', 'page', Models, 8,
    '提供元 導入済み ローカル インストール', () => true, 'tools'),
  def('管理と記録', 'lifecycle', '採用・評価の記録', 'docs', 'page', Lifecycle, 8,
    '採否理由 導入日 用途 測定条件',
    screen => admin(screen) && autonomous(screen.capabilities), 'tools'),
  def('管理と記録', 'users', 'ユーザー管理', 'people', 'page', Users, 8,
    'メールアドレス 権限 有効 ローカルユーザー', admin, 'tools'),
  def('管理と記録', 'cli', 'CLIセッション', 'panel', 'page', Cli, 6,
    'メッセージ 作業フォルダ', admin, 'tools'),
  def('管理と記録', 'trash', '担当のゴミ箱', 'trash', 'page', Trash, 6,
    '削除 復元 戻す 容量 ファイル', screen => admin(screen) && personal(screen), 'tools'),
  def('管理と記録', 'feedback', 'フィードバック', 'help', 'page', Feedback, 6,
    '解決済み 自動記録 エラー', admin, 'tools'),
  def('管理と記録', 'history', 'ログイン履歴', 'time', 'page', History, 6,
    'IP 失敗理由 認証', admin, 'tools'),
];

/** 左サイドバーの1項目 = 1ページの定義（1ページに1〜3セクションを束ねる）。題名は短い名詞にし、変える前の名前は searchIndex.ts の検索語に残す。 */
export const pages: PageDefinition[] = [
  // 個人
  { group: '個人', key: 'account', title: 'アカウント', icon: 'personal', sectionKeys: ['account'] },
  { group: '個人', key: 'notifications', title: '通知', icon: 'notifications', sectionKeys: ['notifications'] },
  { group: '個人', key: 'snippets', title: '定型文', icon: 'edit', sectionKeys: ['snippets'] },
  // AI
  { group: 'AI', key: 'routes', title: 'モデル', icon: 'agents', sectionKeys: ['routes', 'decision', 'media'] },
  { group: 'AI', key: 'connection', title: '提供元', icon: 'server', sectionKeys: ['connection'] },
  { group: 'AI', key: 'usage', title: '使用量', icon: 'reports', sectionKeys: ['usage'] },
  { group: 'AI', key: 'cloud-masking', title: '機密保護', icon: 'status', sectionKeys: ['cloud-masking', 'external-sending'] },
  { group: 'AI', key: 'memory', title: '記憶', icon: 'memories', sectionKeys: ['memory', 'skills'] },
  { group: 'AI', key: 'assignees', title: 'AoiDots', icon: 'agents', sectionKeys: ['assignees'] },
  // 声とキャラクター（または 声）
  { group: voiceGroup, key: 'voice', title: '音声', icon: 'volume', sectionKeys: ['voice'] },
  { group: voiceGroup, key: 'pet', title: 'ペット', icon: 'flag', sectionKeys: ['pet'] },
  // 取り込みと連携
  { group: '取り込みと連携', key: 'clip-ingest', title: 'クリップと資料', icon: 'docs', sectionKeys: ['clip-ingest', 'knowledge-sources'] },
  { group: '取り込みと連携', key: 'connections', title: '連携アカウント', icon: 'external', sectionKeys: ['connections', 'cookie-management'] },
  { group: '取り込みと連携', key: 'bridge', title: 'PCとブラウザ', icon: 'headset', sectionKeys: ['bridge', 'browser'] },
  { group: '取り込みと連携', key: 'runtime', title: '入出力', icon: 'mic', sectionKeys: ['runtime'] },
  { group: '取り込みと連携', key: 'mcp', title: 'サーバー', icon: 'jobs', sectionKeys: ['mcp', 'remote'] },
  // 管理
  { group: '管理', key: 'tools', title: '管理と記録', icon: 'apps', sectionKeys: ['tools'] },
];

export const pageGroups = [...new Set(pages.map(item => item.group))];
export const groups = [...new Set(sections.map(item => item.group))];

export function visibleSections(screen: ScreenProps) {
  return sections.filter(item => (item.component || item.kind === 'link') && item.visible(screen));
}

export function visibleSettingsSections(screen: ScreenProps) {
  return visibleSections(screen).filter(item => item.kind === 'section');
}

export function visiblePages(screen: ScreenProps): VisiblePage[] {
  const byKey = new Map(visibleSections(screen).filter(item => item.kind !== 'link').map(item => [item.key, item]));
  const result: VisiblePage[] = [];
  for (const page of pages) {
    const pageSections = page.sectionKeys
      .map(key => byKey.get(key))
      .filter((item): item is Definition => item !== undefined);
    if (pageSections.length > 0) {
      result.push({ ...page, title: pageTitleForVisibleSections(page, pageSections), sections: pageSections });
    }
  }
  return result;
}

/** 見えているセクションに応じてページの題名を決める。 */
function pageTitleForVisibleSections(page: PageDefinition, pageSections: Definition[]): string {
  // 担当の設定は、使える機能によって中身が変わるので、見えているセクションの題名に合わせる。
  if (page.key === 'assignees') return pageSections[0]!.title;
  return page.title;
}

export function findPageForSection(list: readonly VisiblePage[], key?: string): VisiblePage | undefined {
  if (!key) return list[0];
  return list.find(page => page.key === key || page.sections.some(s => s.key === key));
}

export function findParentPageForSubpage(list: readonly VisiblePage[], subpage: Definition): VisiblePage | undefined {
  if (!subpage.parentPage) return list[0];
  return list.find(page => page.key === subpage.parentPage) ?? list[0];
}

export function pageTitleForSection(sectionKey: string): string {
  const page = pages.find(item => item.key === sectionKey || item.sectionKeys.includes(sectionKey));
  if (page) return page.title;
  const defItem = sections.find(item => item.key === sectionKey);
  if (defItem?.parentPage) {
    const parent = pages.find(item => item.key === defItem.parentPage);
    if (parent) return parent.title;
  }
  return defItem?.title ?? '';
}

/** 旧キー（drama / voicedesign / local-tts / characters）を統合後の設定セクションへ解決する */
export function resolveSectionRoute(id?: string, sub?: string): { key?: string | undefined; sub?: string | undefined; expand?: string | undefined } {
  if (!id) return {};
  if (id === 'drama') return { key: 'voice', sub, expand: 'drama' };
  if (id === 'voicedesign') return { key: 'voice', sub, expand: 'voicedesign' };
  if (id === 'local-tts') return { key: 'voice', sub, expand: 'local-tts' };
  if (id === 'characters') return { key: 'voice', sub, expand: 'characters' };
  return { key: id, sub };
}
