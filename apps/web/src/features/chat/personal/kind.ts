/** エージェントはアシスタント用、キャラクターはロールプレイ用のキャラクターだけを扱う。 */
import type { ChatMode } from '../mode';

export type CharacterKind = 'assistant' | 'roleplay';

/** 種別のないキャラクターはサーバーの既定（assistant）として扱う。 */
export const kindOf = (row: { character_type?: string | undefined }): CharacterKind =>
  row.character_type === 'roleplay' ? 'roleplay' : 'assistant';
export const modeKind = (mode: ChatMode): CharacterKind => mode === 'character' ? 'roleplay' : 'assistant';
export const modeOfKind = (kind: CharacterKind): ChatMode => kind === 'roleplay' ? 'character' : 'agent';

export function forMode<T extends { character_type?: string | undefined }>(rows: T[], mode: ChatMode): T[] {
  const kind = modeKind(mode);
  return rows.filter(row => kindOf(row) === kind);
}

/**
 * 会話の character_name からキャラクターを引く。サーバーの一覧の絞り込みと同じく、
 * slug の一致を優先し、slug が見つからない場合だけ表示名で照合する。
 */
export function findCharacter<T extends { slug: string; name: string }>(rows: T[], key: string): T | undefined {
  if (!key) return undefined;
  return rows.find(row => row.slug === key) ?? rows.find(row => row.name === key);
}
