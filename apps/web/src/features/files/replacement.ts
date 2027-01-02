export type RenameInput = {path:string; name:string};
export type Replacement = {query:string; value:string; regex:boolean; rows:RenameInput[]};
export type Change = RenameInput & {next:string};

export function planNames({query,value,regex,rows}:Replacement): Change[] {
  const pattern = query.trim();
  if (!pattern) return [];
  const glob = !regex && /[*?]/.test(pattern);
  const special = new Set('.*+?^$()[]{}|\\');
  const escaped = Array.from(pattern,c => glob && c === '*' ? '.*' : glob && c === '?' ? '.' :
    special.has(c) ? '\\' + c : c).join('');
  const match = new RegExp(regex ? pattern : glob ? '^' + escaped + '$' : escaped,'gi');
  const used = new Set(rows.map(item => item.path.toLowerCase()));
  const changes: Change[] = [];
  for (const row of rows) {
    const next = row.name.replace(match,value);
    if (next === row.name) continue;
    const index = row.path.lastIndexOf('/') + 1;
    if (row.name !== row.path.slice(index) || !next || next.length > 255) throw new Error('invalid');
    const key = (row.path.slice(0,index) + next).toLowerCase();
    if (used.has(key)) throw new Error('duplicate');
    used.add(key);
    changes.push({...row,next});
  }
  // The parent must still have its old name when a child is changed.
  return changes.sort((a,b) => b.path.split('/').length-a.path.split('/').length);
}
