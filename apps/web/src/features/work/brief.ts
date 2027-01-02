// Only shorten display copies. The original text stays in the thread and in search.
export function brief(value:string | null | undefined) {
  return (value??'')
    .replace(/(?:[a-z]:[\\/]|(?:\.{1,2}\/|\/)?(?:src|apps|tests|scripts|engineering|crates|temp|data)[\\/])[\w./\\-]+/gi,'資料')
    .replace(/[\w.-]+\.(?:[cm]?[jt]sx?|rs|py|md|txt|json|toml|ya?ml|html?|css|vue|png|jpe?g|gif|webp|svg|pdf|csv|xlsx?|docx?|ps1|sh|kt|go|sql|log|zip)\b/gi,'資料')
    .replace(/(?:既存)?コミット\s*[a-f\d]{7,40}/gi,'保存済みの内容')
    .replace(/画像\s*資料/g,'画像').replace(/保存済みの内容\s*の\s*資料/g,'保存済みの資料')
    .replace(/Codex CLI/gi,'Codex').replace(/契約内/g,'定額')
    .replace(/[\s\x60]+/g,' ').replace(/\s+([をにでのがと、。])/g,'$1').trim();
}

export function outcome(...texts:(string | null | undefined)[]) {
  for (const text of texts) {
    const line=brief(text).replace(/^(?:完了しました|受領(?:しました)?)[。！! ]*/,'');
    if (line && line!=='資料') return line;
  }
  return '';
}
