export interface Word { text: string; join?: boolean }
export type Speech =
  | { type: 'commit'; words: Word[] }
  | { type: 'partial'; open: Word[]; tail: Word[] }
  | { type: 'eou' };

export function join(words: readonly Word[]): string {
  let text = '';
  for (const word of words) text += word.join || !text ? word.text : ' ' + word.text;
  // A live sentence can end in both the model's own mark and an added period.
  return text.replace(/([。！？])\./gu, '$1');
}

/** What has been said so far, and whether a pause has ended the sentence. */
export function read(events: readonly Speech[]): { text: string; ended: boolean } | undefined {
  const committed = events.flatMap(event => event.type === 'commit' ? event.words : []);
  if (committed.length) return { text: join(committed), ended: true };
  const partial = events.findLast(event => event.type === 'partial');
  return partial?.type === 'partial' ? { text: join([...partial.open, ...partial.tail]), ended: false } : undefined;
}
