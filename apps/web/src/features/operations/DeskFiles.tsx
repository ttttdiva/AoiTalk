/** これより長い文は、入力欄ではなくファイルで渡す。 */
export const MAX_WORDS = 100_000;

export const fileKey = (file: File) => [file.name, file.size, file.lastModified].join('/');

/** 長すぎる貼り付けを、切らずにファイルにする。入る長さなら undefined。 */
export function pasted(input: HTMLTextAreaElement, text: string, files: readonly File[]) {
  if (input.value.length - (input.selectionEnd - input.selectionStart) + text.length <= MAX_WORDS) return undefined;
  const names = new Set(files.map(file => file.name));
  let name = '貼り付けた文章.txt';
  for (let n = 2; names.has(name); n++) name = `貼り付けた文章 ${n}.txt`;
  return new File([text], name, { type: 'text/plain' });
}
