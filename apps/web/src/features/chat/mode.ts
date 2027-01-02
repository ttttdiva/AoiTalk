import { persona } from '../../shell/persona';

/**
 * チャットの「エージェント／会話の担当」モード。担当の切替がある構成だけで使う。
 * 最後に使ったモードはログインユーザーごとにこのブラウザへ記憶する（既定はエージェント）。
 */
export type ChatMode = 'agent' | 'character';

export const modeLabels: Record<ChatMode, string> = { agent: 'エージェント', character: persona.noun };
const prefix = 'aoitalk.chat.mode.';

export function storedMode(actor: string): ChatMode {
  if (!actor) return 'agent';
  try { return localStorage.getItem(prefix + actor) === 'character' ? 'character' : 'agent'; }
  catch { return 'agent'; }
}

export function saveMode(actor: string, mode: ChatMode) {
  if (!actor) return;
  try { localStorage.setItem(prefix + actor, mode); } catch { /* Storage disabled. */ }
}
