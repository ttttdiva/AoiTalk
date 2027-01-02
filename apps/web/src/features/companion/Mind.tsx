import { createSignal, For, onSettled, Show } from 'solid-js';
import type { ScreenProps } from '../../platform';
import { Icon } from '../../Icon';
import { Glyph } from './Glyph';
import { Read } from '../../shell/Read';
import { CharacterState } from '../characters/State';
import { saveMode } from '../chat/mode';
import { himeSlug } from './voice';
import css from './mind.module.css';

interface Subject { id:string; slug:string; name:string }
interface Conversation { id:string; title:string; updated_at:string|null; recording:boolean }

/** The room's own character comes first; any other conversation member stays selectable. */
function first(characters:Subject[]) {
  try { const slug = himeSlug(characters); return characters.find(c => c.slug === slug)?.id; }
  catch { return characters[0]?.id; }
}

/** The room's character among all registered ones, or undefined when it is not set up. */
function room(options:{slug:string; name:string}[]) {
  try { return himeSlug(options); } catch { return undefined; }
}

/** Mounted only with at least one character. */
function Members(props:{characters:Subject[]; session:string; page:ScreenProps}) {
  const [chosen, setChosen] = createSignal('');
  const current = () => props.characters.find(c => c.id === chosen())?.id ?? first(props.characters)!;
  return <>
    <Show when={props.characters.length > 1}>
      <label class={css.pick}>キャラクター
        <select value={current()} onChange={e => setChosen(e.currentTarget.value)}>
          <For each={props.characters}>{c => <option value={c.id}>{c.name}</option>}</For>
        </select>
      </label>
    </Show>
    <Show keyed when={current()}>{id =>
      <CharacterState page={props.page} character={id} session={props.session} embedded/>}
    </Show>
  </>;
}

const day = (value:string|null) => value ? new Date(value + (/[Z+]/u.test(value) ? '' : 'Z')).toLocaleDateString('ja-JP') : '';

/** The character's own conversations: the newest recorded one opens without choosing a chat first. */
function Conversations(props:{character:Subject; rows:Conversation[]; page:ScreenProps}) {
  const [chosen, setChosen] = createSignal('');
  const current = () => (props.rows.find(c => c.id === chosen())
    ?? props.rows.find(c => c.recording) ?? props.rows[0]!).id;
  return <>
    <div class={css.pick}>
      <label>会話
        <select value={current()} onChange={e => setChosen(e.currentTarget.value)}>
          <For each={props.rows}>{c => <option value={c.id}>
            {(c.recording ? '記録中・' : '') + (c.title || '無題の会話') + (c.updated_at ? `（${day(c.updated_at)}）` : '')}
          </option>}</For>
        </select>
      </label>
      <button class="outline" onClick={() => props.page.navigate('chat', current())}>会話を開く</button>
    </div>
    <Show keyed when={current()}>{id =>
      <CharacterState page={props.page} character={props.character.id} session={id} embedded/>}
    </Show>
  </>;
}

function ByCharacter(props:{page:ScreenProps}) {
  function talk() {
    const actor = props.page.user?.id;
    if (actor) saveMode(actor, 'character');
    props.page.navigate('chat');
  }
  const missing = () => <div class={css.guide}>
    <p>鳴花ヒメのキャラクターが見つかりません。</p>
  </div>;
  return <Read<{character_options:{slug:string; name:string; character_type?:string}[]}> path="/api/characters">{data =>
    <Show keyed when={room(data.character_options.filter(row => row.character_type === 'roleplay'))} fallback={missing()}>{slug =>
      <Read<{character:Subject; conversations:Conversation[]}> path={'/api/character-state-conversations?character=' + encodeURIComponent(slug)}>{list =>
        <Show when={list.conversations.length} fallback={<div class={css.guide}>
          <p>{list.character.name}との会話はまだありません。</p>
          <button class="outline" onClick={talk}>チャットで会話を始める</button>
        </div>}>
          <Conversations character={list.character} rows={list.conversations} page={props.page}/>
        </Show>}
      </Read>}
    </Show>}
  </Read>;
}

/** 感情・関係・記憶を、部屋を出ずに見る。中身は会話の状態画面そのもの。 */
export default function Mind(props:{page:ScreenProps; session?:string|undefined; close:()=>void}) {
  let root!:HTMLDivElement;
  onSettled(() => root.focus());
  return <div ref={root} class={css.mind} data-room-sheet role="dialog" aria-label="記憶と状態" tabindex={-1}
    onKeyDown={e => {
      if (e.key !== 'Escape' || e.isComposing) return;
      e.stopPropagation();
      props.close();
    }}>
    <header>
      <Glyph name="heart"/>
      <strong>記憶と状態</strong>
      <button aria-label="記憶と状態を閉じる" title="閉じる" onClick={() => props.close()}><Icon name="close"/></button>
    </header>
    <div class={css.body}>
      <Show keyed when={props.session} fallback={<ByCharacter page={props.page}/>}>{session =>
        <Read<{characters:Subject[]}> path={'/api/conversations/' + encodeURIComponent(session) + '/character-engine'}>{data =>
          <Show when={data.characters.length} fallback={<ByCharacter page={props.page}/>}>
            <Members characters={data.characters} session={session} page={props.page}/>
          </Show>}
        </Read>}
      </Show>
    </div>
  </div>;
}
