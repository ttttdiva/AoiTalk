import { browse, root } from './api';
import type { Doc } from './model';

/** The Docs page kept for a project, found below the project list. Not every project has one. */
export async function projectPage(project:string, signal:AbortSignal):Promise<string|undefined> {
  async function find(parent:string, wanted:(node:Doc)=>boolean) {
    let cursor:string|null = null;
    do {
      const page = await browse(parent,cursor,signal);
      const node = page.nodes.find(wanted);
      if (node) return node.id;
      cursor = page.next_cursor ?? null;
    } while (cursor);
  }
  const list = await find(root,node=>node.system_key==='project_information_root');
  return list && find(list,node=>node.system_key==='project_information:'+project);
}
