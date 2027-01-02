/**
 * 会話の担当を足す任意モジュールの登録口。登録が無い構成では固定のアシスタントだけになり、
 * 部屋・ペット・状態の欄は何も表示しない。
 */
import type { Component } from 'solid-js';
import type { JSX } from '@solidjs/web';
import type { Capabilities, ScreenProps } from '../platform';

/** What the conversation beside the room tells the room. The chat owns sending, so history,
 * model and speaker apply to turns said in the room as they do in text. */
export interface RoomTurn {
  /** Conversation these values belong to; empty for a chat that is not sent yet. */
  session: string;
  /** An answer is being written. */
  busy: boolean;
  /** The composer holds unsent text. */
  composing: boolean;
  /** The current thread only accepts a microphone turn while ready for a new message. */
  sendVoice?: ((text: string) => void) | undefined;
  voiceProject?: string | undefined;
  /** The conversation's speaker is the one living in the room, or not known yet. */
  resident: boolean;
  /** Name of the conversation's speaker. */
  name?: string | undefined;
  /** The words of the answer being written, as far as they have come. */
  writing?: string | undefined;
  /** The latest answer finished while this screen was open. */
  reply?: { id: string; text: string; input: string; failed: boolean } | undefined;
}

export interface PersonaModule {
  /** 画面に出す担当の呼び方。 */
  noun: string;
  PetProvider: Component<{ actor: string; capabilities: Capabilities | undefined; online: boolean; children: JSX.Element }>;
  usePet: () => () => { setPhase: (phase: string) => void } | undefined;
  loadPetSettings?: (() => Promise<{ default: Component }>) | undefined;
  /** 設定画面に足す担当の管理欄と、その検索語。 */
  loadSettings?: (() => Promise<{ default: Component<{ screen: ScreenProps }> }>) | undefined;
  settingsTerms?: string | undefined;
  /** 担当の選択欄に、動くモデルを持つ印を出すか。 */
  showsModelBadge: (person?: { character_type?: string | undefined; has_model?: boolean | undefined }) => boolean;
  /** 会話の横の「状態」欄。 */
  StatePanel: Component<{ id: string; online: boolean; revision?: number; messageId?: string }>;
  isResident: (...names: (string | undefined)[]) => boolean;
  leaveRoom: (session: string) => void;
  returnsToRoom: (session: string | undefined) => boolean;
  /** 部屋で始める新しい会話に選ぶ住人。 */
  residentSlug: (options: { slug: string; name: string; character_type?: string | undefined }[]) => string | undefined;
}

const fixed: PersonaModule = {
  noun: '担当',
  PetProvider: props => <>{props.children}</>,
  usePet: () => () => undefined,
  StatePanel: () => undefined,
  isResident: () => false,
  leaveRoom: () => {},
  returnsToRoom: () => false,
  residentSlug: () => undefined,
  showsModelBadge: () => false,
};

const found = import.meta.env.VITE_AOITALK_PROFILE === 'enterprise' ? undefined
  : Object.values(import.meta.glob<PersonaModule>('../features/chat/personal/slot.ts', { eager: true }))[0];

export const persona: PersonaModule & { available: boolean } = { ...fixed, ...found, available: !!found };
