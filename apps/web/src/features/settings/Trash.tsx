import { createSignal, Show } from 'solid-js';
import { api, json, message, type ScreenProps } from '../../platform';
import { dateTime } from '../../shell/Read';
import { Chunks, Empty, Row, Source } from './Section';
import css from './page.module.css';

export interface TrashView {
  entries: { id: string; at: string; paths: string[]; title: string | null; chat_id: string | null; bytes: number }[];
  places: string[];
}

export function size(bytes: number): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let unit = 0;
  while (bytes >= 1024 && unit < units.length - 1) { bytes /= 1024; unit += 1; }
  return (unit && bytes < 10 ? bytes.toFixed(1) : Math.round(bytes)) + units[unit]!;
}
export const total = (view: TrashView) => view.entries.reduce((sum, entry) => sum + entry.bytes, 0);
const name = (path: string) => path.split(/[\\/]/).at(-1) ?? path;

/** 担当が消した物の一覧。戻すか、完全に消すかを選ぶ。 */
export default function Trash(props: { screen: ScreenProps }) {
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [emptying, setEmptying] = createSignal(false);
  async function change(path: string, body: object | undefined, patch: (next: TrashView) => void, refresh: () => void) {
    setBusy(true);
    setError('');
    try {
      patch(await api<TrashView>(path, body ? json('POST', body) : { method: 'POST' }));
    } catch (reason) {
      setError(message(reason));
      refresh();
    }
    setEmptying(false);
    setBusy(false);
  }
  const off = () => busy() || !props.screen.online;
  return (
    <Source<TrashView> path="/api/aoidots/trash" rows={4}>{(view, refresh, patch) => (
      <Show when={view.entries.length} fallback={<Empty title="ゴミ箱は空です" />}>
        <Show when={error()}><p role="alert">{error()}</p></Show>
        <div class={css.rows}>
          <Row label={`${view.entries.length}件　${size(total(view))}`}>
            <span>{view.places.join('、')}</span>
            <Show when={emptying()} fallback={<button type="button" class="outline" disabled={off()} onClick={() => setEmptying(true)}>空にする</button>}>
              <button type="button" class="outline" disabled={busy()} onClick={() => setEmptying(false)}>やめる</button>
              <button type="button" class="outline" data-tone="danger" disabled={off()}
                onClick={() => void change('/api/aoidots/trash/erase', { ids: view.entries.map(entry => entry.id) }, patch, refresh)}>完全に消す</button>
            </Show>
          </Row>
          <Chunks items={view.entries} height={60}>{entry => (
            <Row label={name(entry.paths[0]!) + (entry.paths.length > 1 ? ` ほか${entry.paths.length - 1}件` : '')}>
              <span>{[dateTime(entry.at), size(entry.bytes), entry.title].filter(Boolean).join('　')}</span>
              <button type="button" class="outline" disabled={off()} onClick={() => void change(`/api/aoidots/trash/${entry.id}/restore`, undefined, patch, refresh)}>戻す</button>
              <small title={entry.paths.join('\n')}>{entry.paths[0]}</small>
            </Row>
          )}</Chunks>
        </div>
      </Show>
    )}</Source>
  );
}
