import { ApiError } from '../../platform';
import type { Made, WorkApi } from './api';

export async function* madePages(api:WorkApi, signal:AbortSignal, kind?:Made['kind']) {
  let before:string|undefined;
  while (!signal.aborted) {
    const {made,more} = await api.made({limit:200,...(kind && {kind}),...(before && {before})});
    if (signal.aborted) return;
    const next = made.at(-1)?.id;
    if (more && (!next || next === before)) throw new ApiError(502,'作った物の続きを読み込めませんでした。');
    yield made;
    if (!more) return;
    before = next;
  }
}
