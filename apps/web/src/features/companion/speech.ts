import type { Gesture, Mood } from './dialogue';

export type FaceExpression =
  | 'normal'
  | 'soft'
  | 'smile'
  | 'sparkle'
  | 'surprise'
  | 'shy'
  | 'pout'
  | 'smirk'
  | 'think'
  | 'sad';

export interface SentenceActing {
  expression: FaceExpression;
  mood: Mood;
  motion?: string;
  gesture?: Gesture;
  strength: number;
}

const MOOD_FACE: Record<Mood, FaceExpression> = {
  neutral: 'normal',
  happy: 'soft',
  shy: 'shy',
  surprised: 'surprise',
  sad: 'sad',
  annoyed: 'pout',
};

/**
 * Splits a character reply into speakable sentences while keeping punctuation
 * attached to each sentence so TTS intonation and captions stay natural.
 */
export function splitSentences(text: string): string[] {
  const cleaned = text.replace(/\r\n/g, '\n').trim();
  if (!cleaned) return [];
  const raw = cleaned.match(/[^。！？!?\n]+(?:[。！？!?]+|\n|$)/gu) ?? [cleaned];
  const out: string[] = [];
  for (const part of raw) {
    const trimmed = part.trim();
    if (!trimmed) continue;
    // Merge standalone punctuation into the previous sentence.
    if (/^[。！？!?]+$/u.test(trimmed) && out.length > 0) {
      out[out.length - 1] += trimmed;
    } else {
      out.push(trimmed);
    }
  }
  return out;
}

/**
 * The sentences of an answer that is still being written. The last one waits until
 * its end is certain; an open stage direction holds back everything after it.
 */
export function finishedSentences(written: string, spoken: (text: string) => string, settled = false): string[] {
  const stars = [...written.replace(/\*\*/gu, '')].filter(ch => ch === '*').length;
  const open = stars % 2 ? written.lastIndexOf('*') : written.length;
  const shown = written.slice(0, open), words = spoken(shown);
  // Only a stage direction so far: her words are still to come.
  if (!shown.replace(/\*[^*\n]+\*/gu, '').trim() || words.includes('*') || written.includes('```')) return [];
  const list = splitSentences(words);
  const ends = /[。！？!?]$/u;
  if (!ends.test(words) || !settled && ends.test(written.trimEnd())) list.pop();
  return list;
}

/**
 * Picks a per-sentence expression and optional motion from simple keyword rules
 * without issuing any extra model call.
 */
export function expressionFor(text: string, fallbackMood: Mood = 'neutral'): SentenceActing {
  const s = text.normalize('NFKC');
  if (/えっ[!！]{0,2}[?？]|びっくり|まさか|ほんと[!！]{0,2}[?？]|驚/u.test(s)) {
    return { expression: 'surprise', mood: 'surprised', motion: 'surprise', strength: 0.85 };
  }
  if (/わーい|やった|すご[いー]|きらきら|最高|だいすき|大好き/u.test(s)) {
    return { expression: 'sparkle', mood: 'happy', motion: 'joy', strength: 0.9 };
  }
  if (/えへへ|へへ|うれしい|嬉しい|ありがと|たのし|楽し|にこ/u.test(s)) {
    return { expression: 'smile', mood: 'happy', strength: 0.78 };
  }
  if (/ごめん|すみません|しょんぼり|悲し|さみし|寂し|つらい|しんどい|うまくいか/u.test(s)) {
    return { expression: 'sad', mood: 'sad', strength: 0.72 };
  }
  if (/むー|むすっ|やだー|やだ|もうっ|ぷんすか|怒|だめだ|ダメだ/u.test(s)) {
    return { expression: 'pout', mood: 'annoyed', motion: 'shake', strength: 0.72 };
  }
  if (/うーん|うーむ|どうしよ|考え|迷う|かなあ|なんだろう/u.test(s)) {
    return { expression: 'think', mood: 'neutral', strength: 0.6 };
  }
  if (/ふふーん|ふふん|にやり|えっへん|どや|まかせて/u.test(s)) {
    return { expression: 'smirk', mood: 'happy', strength: 0.68 };
  }
  if (/照れ|てれる|はずかし|恥ずかし|赤く|ぷにっ/u.test(s)) {
    return { expression: 'shy', mood: 'shy', strength: 0.75 };
  }
  if (/またね|バイバイ|ばいばい|おやすみ|おはよ|おかえり|こんにちは|こんばんは|やっほ/u.test(s)) {
    return { expression: 'smile', mood: 'happy', motion: 'wave', gesture: 'wave', strength: 0.7 };
  }
  if (/^(?:うん|はい|了解|わかった|いいよ|さんせい|そうだよ)/u.test(s) || /うん[、。!！]|いいよ[、。!！]/u.test(s)) {
    return { expression: 'soft', mood: 'happy', motion: 'nod', gesture: 'nod', strength: 0.6 };
  }
  return {
    expression: MOOD_FACE[fallbackMood] ?? 'normal',
    mood: fallbackMood,
    strength: fallbackMood === 'happy' ? 0.65 : 0.55,
  };
}
