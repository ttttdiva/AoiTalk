import type { Activity, LifeHints, Work } from './life';

export type Mood = 'neutral' | 'happy' | 'shy' | 'surprised' | 'sad' | 'annoyed';
export type Gesture = 'none' | 'wave' | 'highfive' | 'touch' | 'point' | 'give' | 'nod' | 'pet';
export type DialogueInput = {
  text: string;
  activity: Activity;
  progress: number;
  works?: readonly Work[];
  turn?: number;
};

export type Reply = {
  text: string;
  mood: Mood;
  gesture?: Gesture;
  activity?: Activity;
  hints?: LifeHints;
};

// The binding owns the authenticated character and branch. The preview below sends nothing.
export type CharacterBinding = (input: DialogueInput, signal: AbortSignal) => Promise<Reply>;

export function createDialogue(binding?: CharacterBinding): CharacterBinding {
  return async (input, signal) => {
    signal.throwIfAborted();
    const result = binding ? await binding(input, signal) : replyTo(input);
    signal.throwIfAborted();
    return result;
  };
}

const doing: Record<Activity, string> = {
  write: 'ノートに思いついた言葉を書いてるよ。',
  draw: '絵を描いてるところ。色の組み合わせに迷うなあ。',
  read: '本を読んでるよ。続きが気になるところ！',
  music: '短い曲を作ってるよ。ここのリズム、もう少し変えたいな。',
  rest: 'ちょっと休憩中。隣、空いてるよ。',
};

const invitations: [RegExp, Activity, string][] = [
  [/(?:絵|イラスト)を?(?:描いて|かいて|描こう|かこう)$/u, 'draw', 'うん、どんな色にしようかな。'],
  [/(?:曲を?(?:作って|つくって|作ろう|つくろう)|作曲(?:して|しよう))$/u, 'music', 'じゃあ、まずリズムから！'],
  [/本を?(?:読んで|よんで|読もう|よもう)$/u, 'read', 'うん、ちょっと本を開こうか。'],
  [/(?:ノートに?|日記を?)(?:書いて|かいて|書こう|かこう)$/u, 'write', 'うん。今日のこと、少し書いておこうかな。'],
  [/(?:休憩しよう|休もう|休んで|のんびりしよう?|ひと休みしよう?)$/u, 'rest', 'さんせーい。ちょっとのんびりしよ。'],
];

/** Local, deliberately limited responses for the provisional character.
 * This is an ephemeral preview. It cannot mutate the character engine. */
export function replyTo(input: DialogueInput): Reply {
  const text = input.text.normalize('NFKC').trim();
  const turn = Math.max(0, Math.trunc(input.turn ?? 0));
  const pick = (...phrases: string[]) => phrases[turn % phrases.length]!;
  if (/静かに|話しかけないで|ひとりにして|黙って|話さなくていい/u.test(text)) {
    return { text: '', mood: 'neutral', gesture: 'nod' };
  }
  if (/ただいま|帰ったよ|帰ってきたよ/u.test(text)) {
    return { text: pick('おかえり！', 'おかえり。おつかれさま。'), mood: 'happy', gesture: 'wave' };
  }
  if (/おやすみ|もう寝る/u.test(text)) {
    return { text: 'おやすみ。またね。', mood: 'neutral', gesture: 'wave' };
  }
  if (/^(?:ヒメ[、! ]*)?(?:おはよ|こんにちは|こんばんは|やっほ|やあ)/u.test(text)) {
    return { text: text.includes('おはよ') ? 'おはよー！' : 'やっほー！', mood: 'happy', gesture: 'wave' };
  }
  if (/何して|何やって|なにして|何をして|どこまで|進み具合|進捗/u.test(text)) {
    const progress = input.activity === 'rest' ? '' : input.progress > .8 ? ' あと少し！'
      : input.progress > .45 ? ' 半分くらい進んだよ。' : '';
    return { text: doing[input.activity] + progress, mood: 'neutral', gesture: 'point' };
  }
  if (/作品|できた[？?]|見せて|聴かせて/u.test(text)) {
    const latest = input.works?.reduce<Work | undefined>((last, work) =>
      !last || last.createdAt < work.createdAt ? work : last, undefined);
    return latest
      ? { text: '最近できたのは「' + latest.title + '」。どうかな？', mood: 'shy', gesture: 'point' }
      : { text: 'まだ完成したものはないよ。' + doing[input.activity], mood: 'neutral' };
  }
  if (/ハイタッチ|手を合わせ|タッチしよ/u.test(text) && !/しない|やめ|いらない|したくない/u.test(text)) {
    return { text: pick('いくよー、せーの！', 'はいっ、ここ！'), mood: 'happy', gesture: 'highfive' };
  }
  const request = text.replace(/(?:ほしい|欲しい|ください|くれる|みて|よ|ね)?[!。?\s〜]*$/u, '');
  for (const [pattern, activity, line] of invitations) {
    if (pattern.test(request)) return { text: line, mood: 'happy', gesture: 'nod', activity };
  }
  if (/疲れ|つかれ|つらい|しんどい|うまくいかな|失敗|悲し|さみし|寂し/u.test(text)) {
    return { text: pick('うん。ここで少し休んでいきなよ。', 'そっか。話したくなったら、聞くよ。'), mood: 'sad', gesture: 'nod' };
  }
  if (/ありがと|かわいい|可愛い|上手|きれい|すてき|素敵|大好き/u.test(text)) {
    return { text: pick('えへへ、ありがと。', 'そう言ってもらえると嬉しいな。'), mood: 'shy' };
  }
  if (/できた|やった|うまくいった|終わった|公開した|合格した/u.test(text)) {
    return { text: pick('やったじゃん！', 'ほんと！？ おめでとう！'), mood: 'happy', gesture: 'highfive' };
  }
  if (/^[ねえぇ]*ヒメ[ー!？?〜～]*$/u.test(text)) return { text: 'ん？', mood: 'surprised' };
  return { text: pick('うん、聞いてるよ。', 'ふむふむ。', 'うんうん、それで？'), mood: 'neutral', gesture: 'nod' };
}
