import type { JSX } from '@solidjs/web';
import type { Capabilities, ScreenProps } from '../../platform';
import type { ChatMessage, ChatPreferences, Conversation, Receipt } from './conversation';
import type { ChatMode } from './mode';

export interface ToolDialog {
  title: string;
  load: (signal: AbortSignal) => Promise<void>;
  body: () => JSX.Element;
  save?: (signal: AbortSignal) => Promise<void>;
  submitLabel?: string;
  submitIcon?: 'add' | 'settings';
  /** 閉じるボタンの表示。自動保存の画面では「キャンセル」にしない。 */
  closeLabel?: string;
  /** 2 列で見せる画面。 */
  wide?: boolean;
}

export interface ToolContext {
  id: () => string;
  actor: () => string;
  lock: (locked: boolean) => void;
  last: () => ChatMessage | undefined;
  assistant: () => ChatMessage | undefined;
  projectContext: () => boolean;
  restoreProjectContext: (include: boolean) => void;
  refreshHistory: () => void;
  live: () => boolean;
  available: () => boolean;
  session: () => Conversation | undefined;
  settings: () => ChatPreferences;
  capabilities: () => Capabilities | undefined;
  online: () => boolean;
  working: () => boolean;
  room?: () => boolean;
  disabled: () => boolean;
  setSession: (session: Conversation) => void;
  setSettings: (settings: ChatPreferences) => void;
  append: (text: string) => void;
  /** 入力欄の文。 */
  draft: () => string;
  open: (dialog: ToolDialog) => void;
  navigate: ScreenProps['navigate'];
  openSession: (id: string) => void;
  /** 入力欄を止めて会話への操作を 1 件実行し、失敗は画面の通知に出す。 */
  manage: <T>(status: string, command: (id: string, signal: AbortSignal) => Promise<T>) => Promise<T | undefined>;
  /** 会話の履歴をサーバーから読み直す。 */
  reloadMessages: () => Promise<void>;
  /** 画面外で送った応答の受付を、生成中の表示へ反映する。 */
  accepted: (receipt: Receipt) => void;
  /** チャットのモード。モード切替が無い環境では undefined（担当を種別で絞らない）。 */
  mode?: (() => ChatMode | undefined) | undefined;
}

export interface CharacterEntry {
  slug: string;
  name: string;
  /** 担当の種別。未設定は assistant 扱い。 */
  character_type?: string | undefined;
  /** Same-origin API path of this character's face image, when one is registered. */
  avatar_url?: string | undefined;
  has_model?: boolean;
}

export interface CharacterCatalog {
  options: CharacterEntry[];
  /** Slug of the character used when none is chosen. */
  current?: string | undefined;
  /**
   * サーバーの既定の担当が現在のモードの種別と違う。新しい会話では既定の行を
   * 選択肢にせず、モードに合う担当を明示して作成する。
   */
  noDefault?: boolean | undefined;
}

export interface CharacterPicker {
  load: (signal:AbortSignal) => Promise<CharacterCatalog>;
  change: (session:Conversation,slug:string,signal:AbortSignal) => Promise<Conversation>;
}

/** The character shown on the composer's route button. */
export interface CharacterIdentity {
  name: string;
  avatar?: string | undefined;
}

interface Tools {
  characters: () => CharacterPicker | undefined;
  identity: () => CharacterIdentity | undefined;
  /** 新しい会話で「既定」として画面に出している担当の slug。サーバーは名前が無いと
   * 別の既定を使うため、送信時に明示する。一覧の取得前と個人プロファイル以外は undefined。 */
  defaultCharacter: () => string | undefined;
  /** 会話の character_name が属するモード。一覧を取得するまでと未登録の名前は undefined。 */
  modeOf: (name: string) => ChatMode | undefined;
  /** 担当の記憶と状態を開く。会話が無いときは何もしない。 */
  inspect: () => void;
  updatesHistory: (event: string) => boolean;
  busy: () => boolean;
  playing?: () => boolean;
  error: () => string;
  cancel: () => void;
  /** 自動保存の未保存分を書き込む。無ければ undefined。 */
  flush: () => Promise<unknown> | undefined;
  menu: () => JSX.Element;
  scene: () => JSX.Element;
  panel: () => JSX.Element;
  action: () => JSX.Element;
  status: () => JSX.Element;
  message: (row: ChatMessage) => JSX.Element;
}

interface ToolModule {
  createTools: (host: ToolContext) => Tools;
}

// The handoff may omit this directory entirely. Do not refer to any of its
// runtime modules or types from a static import in the common workspace.
const load = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise'
  ? undefined : Object.values(import.meta.glob<ToolModule>('./personal/index.tsx'))[0];
export const createTools = load ? (await load()).createTools : undefined;
