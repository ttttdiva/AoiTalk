/** 送信前の比較画面で使う、候補の文章の読み書き。
 *
 * 候補はサーバーが作った JSON 文字列。文章の欄だけを差し替え、触っていない
 * 部分はバイト単位でそのまま残す。
 */

export type Redaction = { placeholder: string; original: string; category: string; restorable: boolean };
export type Edits = { added: { placeholder: string; value: string }[]; restored: string[] };
export type Leaf = { path: string; key: string; value: string; start: number; end: number };

const ALIAS_SPLIT = /(\[(?:AOI|WF)_[A-Z0-9_]+\])/;
const STRING = /"(?:[^"\\]|\\.)*"/y;
const SCALAR = /[^,\]}\s]+/y;

/** 利用者が読む文章ではなく、送信の指定に使う欄の名前。 */
const WIRE_KEYS = new Set([
  'role', 'type', 'model', 'id', 'name', 'format', 'effort', 'reasoning_effort', 'tool_choice',
  'provider', 'truncation', 'verbosity', 'strict', 'mime_type', 'encoding_format', 'service_tier',
]);

export const isWireKey = (key: string) => WIRE_KEYS.has(key);

/** JSON の文章の欄を順に返す。JSON の object/array でなければ全体で1欄。 */
export function leaves(text: string): Leaf[] {
  let structured = false;
  try {
    const parsed: unknown = JSON.parse(text);
    structured = !!parsed && typeof parsed === 'object';
  } catch { /* 文章そのもの */ }
  if (!structured) return [{ path: '', key: '', value: text, start: 0, end: text.length }];
  const found: Leaf[] = [];
  let at = 0;
  const space = () => { while (' \t\r\n'.includes(text[at] ?? '.')) at++; };
  const match = (pattern: RegExp) => {
    pattern.lastIndex = at;
    const result = pattern.exec(text);
    at = result ? pattern.lastIndex : text.length;
    return result?.[0] ?? '""';
  };
  const value = (path: string, key: string) => {
    space();
    const head = text[at];
    if (head === '"') {
      const start = at;
      const raw = match(STRING);
      found.push({ path, key, value: JSON.parse(raw) as string, start, end: at });
    } else if (head === '{' || head === '[') {
      const list = head === '[';
      at++;
      space();
      if (text[at] === (list ? ']' : '}')) { at++; return; }
      for (let index = 0; at < text.length; index++) {
        let name = String(index);
        if (!list) {
          space();
          name = JSON.parse(match(STRING)) as string;
          space();
          at++;
        }
        value(path ? path + '.' + name : name, list ? key : name);
        space();
        if (text[at++] !== ',') return;
      }
    } else match(SCALAR);
  };
  value('', '');
  return found;
}

const plain = (rows: Leaf[], text: string) => rows.length === 1 && rows[0]!.start === 0 && rows[0]!.end === text.length && rows[0]!.path === '';

/** 各欄に ``apply`` を掛ける。変わった欄だけを書き直す。 */
export function rewrite(text: string, apply: (value: string, index: number) => string) {
  const rows = leaves(text);
  if (plain(rows, text)) return apply(text, 0);
  let result = text;
  for (let index = rows.length - 1; index >= 0; index--) {
    const row = rows[index]!;
    const next = apply(row.value, index);
    if (next !== row.value) result = result.slice(0, row.start) + JSON.stringify(next) + result.slice(row.end);
  }
  return result;
}

/** 伏せ字の中は書き換えずに置き換える。 */
export function replaceOutside(text: string, from: string, to: string) {
  if (!from) return text;
  return text.split(ALIAS_SPLIT).map((part, index) => index % 2 ? part : part.split(from).join(to)).join('');
}

export type Added = { placeholder: string; value: string; form: string };
export type State = { draft: string; added: Added[]; restored: string[] };

export function restore(state: State, row: Redaction): State {
  const added = state.added.find(item => item.placeholder === row.placeholder);
  if (added) {
    return {
      draft: rewrite(state.draft, value => value.split(added.placeholder).join(added.form)),
      added: state.added.filter(item => item !== added),
      restored: state.restored,
    };
  }
  if (!row.restorable) return state;
  return {
    draft: rewrite(state.draft, value => value.split(row.placeholder).join(row.original)),
    added: state.added,
    restored: [...state.restored.filter(item => item !== row.placeholder), row.placeholder],
  };
}

export function maskAgain(state: State, row: Redaction): State {
  return {
    draft: rewrite(state.draft, value => replaceOutside(value, row.original, row.placeholder)),
    added: state.added,
    restored: state.restored.filter(item => item !== row.placeholder),
  };
}

/** 利用者が選んだ語を追加で伏せる。できない時は理由を返す。 */
export function addMask(
  state: State, value: string, original: string, rows: Redaction[], start: number,
): State | string {
  const word = value.trim();
  if (!word) return '伏せる語を入力してください。';
  if (word.length > 512) return '伏せる語が長すぎます。';
  if (word.includes('[AOI_')) return '伏せ字そのものは指定できません。';
  if (!leaves(original).some(row => row.value.includes(word))) return '原文にない語は伏せられません。';
  const existing = rows.find(row => row.original === word);
  const used = [...rows.map(row => row.placeholder), ...state.added.map(row => row.placeholder)]
    .map(alias => /^\[AOI_MANUAL_(\d+)\]$/.exec(alias)?.[1])
    .reduce((next, found) => found ? Math.max(next, Number(found) + 1) : next, start);
  const alias = existing?.placeholder ?? `[AOI_MANUAL_${used}]`;
  // 語の一部が既に伏せ字になっている場合は、その形で探して丸ごと伏せ直す。
  const form = [...rows]
    .filter(row => row.original !== word && word.includes(row.original) && !state.restored.includes(row.placeholder))
    .sort((a, b) => b.original.length - a.original.length)
    .reduce((current, row) => replaceOutside(current, row.original, row.placeholder), word);
  let count = 0;
  const draft = rewrite(state.draft, text => {
    let next = text;
    if (form !== word && next.includes(form)) next = next.split(form).join(alias);
    next = replaceOutside(next, word, alias);
    if (next !== text) count++;
    return next;
  });
  if (!count) return '送信する内容にその語は残っていません（すでに伏せられています）。';
  return {
    draft,
    added: existing || state.added.some(item => item.placeholder === alias)
      ? state.added : [...state.added, { placeholder: alias, value: word, form }],
    restored: state.restored.filter(item => item !== alias),
  };
}

export function editsOf(state: State): Edits | undefined {
  if (!state.added.length && !state.restored.length) return undefined;
  return {
    added: state.added.map(({ placeholder, value }) => ({ placeholder, value })),
    restored: state.restored,
  };
}

export type Segment = { text: string; marked: boolean };

/** 原文の中で伏せる語を目立たせるための分割。 */
export function highlight(text: string, words: string[]): Segment[] {
  const ordered = words.filter(Boolean).sort((a, b) => b.length - a.length);
  let segments: Segment[] = [{ text, marked: false }];
  for (const word of ordered) {
    segments = segments.flatMap(segment => segment.marked ? [segment] :
      segment.text.split(word).flatMap((part, index) => [
        ...index ? [{ text: word, marked: true }] : [],
        ...part ? [{ text: part, marked: false }] : [],
      ]));
  }
  return segments;
}

const CATEGORY_LABELS: Record<string, string> = {
  PERSON: '人名', ORGANIZATION: '組織名', PROJECT: '案件名', HOST: 'ホスト・アドレス', CREDENTIAL: '認証情報',
  CONTACT: '連絡先', IDENTIFIER: '番号', AMOUNT: '金額', SECRET: '秘密情報', JWT: '認証トークン',
  AWS_ACCESS_KEY: 'アクセスキー', EMAIL: 'メール', IP: 'IPアドレス', IPV4: 'IPアドレス', IPV6: 'IPアドレス',
  URL: 'URL', PATH: 'ファイルパス', TERM: '登録語', MANUAL: '手動で追加', OTHER: 'その他',
  INTERNAL_HOST: '社内ホスト', INTERNAL_URL: '社内URL', CONFIDENTIAL_TERM: '登録語',
};

export const categoryLabel = (category: string) => CATEGORY_LABELS[category.toUpperCase()] ?? category;

/** 欄の見出し。会話の形なら役割で呼ぶ。 */
export function fieldLabel(leaf: Leaf, all: Leaf[]) {
  if (!leaf.path) return '本文';
  const item = /^(?:messages|input)\.(\d+)\./.exec(leaf.path);
  if (item) {
    const role = all.find(row => row.path === leaf.path.split('.').slice(0, 2).join('.') + '.role')?.value;
    const name = role === 'system' || role === 'developer' ? '指示' : role === 'assistant' ? '過去の回答' : '依頼';
    return `${name}（${Number(item[1]) + 1}件目）`;
  }
  if (leaf.key === 'instructions' || leaf.key === 'system') return '指示';
  if (leaf.key === 'input' || leaf.key === 'prompt') return '依頼';
  return leaf.path;
}
