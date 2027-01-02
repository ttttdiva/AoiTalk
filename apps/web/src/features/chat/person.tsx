import { createEffect, createMemo, createSignal, For, Show } from 'solid-js';
import { api } from '../../platform';
import { faceUrl, ProviderLogo, providerBrand } from './RouteIdentity';
import { parseMessageTime, path, type ChatMessage, type Conversation } from './conversation';
import css from './person.module.css';

export const nameFonts = {
  gothic: 'sans-serif', round: '"Hiragino Maru Gothic ProN", "M PLUS Rounded 1c", sans-serif',
  mincho: '"Yu Mincho", "Noto Serif JP", serif', hand: '"Klee One", "Yuji Syuku", cursive',
  mono: 'ui-monospace, Consolas, monospace',
} as const;
export type NameFont = keyof typeof nameFonts;
export interface Person {
  id: string; name: string; avatar_url?: string | null; name_color?: string | null;
  name_font?: NameFont | null;
}
export function resolvePerson(people: readonly Person[], id: string, name: string): Person {
  return people.find(person => person.id === id) ?? {id, name};
}
export function nameStyle(person: Person) {
  return {
    'font-family': person.name_font ? nameFonts[person.name_font] : undefined,
    '--person-color': person.name_color && /^#[0-9a-f]{6}$/i.test(person.name_color) ? person.name_color : undefined,
  };
}
export function PersonName(props: {person: Person}) {
  return <strong class={css.name} style={nameStyle(props.person)}>{props.person.name}</strong>;
}
function hue(id: string) {
  let hash = 2166136261;
  for (const letter of id) hash = Math.imul(hash ^ letter.codePointAt(0)!, 16777619);
  return (hash >>> 0) % 360;
}
export function PersonAvatar(props: {person: Person; provider?: string | undefined}) {
  const [broken, setBroken] = createSignal('');
  const src = createMemo(() => faceUrl(props.person.avatar_url ?? undefined));
  const brand = () => props.provider && providerBrand(props.provider) ? props.provider : undefined;
  return <span class={css.avatar} title={props.person.name} aria-hidden="true"
    style={{'--person-hue': String(hue(props.person.id))}}>
    <Show when={src() && src() !== broken()} fallback={
      <Show when={brand()} fallback={Array.from(props.person.name.trim())[0] || '?'}>
        {id => <ProviderLogo id={id()}/>}
      </Show>}>
      <img src={src()} alt="" loading="lazy" decoding="async" draggable="false" onError={() => setBroken(src() ?? '')}/>
    </Show>
  </span>;
}
export function author(people: readonly Person[], row: ChatMessage, session?: Conversation, actor?: string, characterName?: string): Person {
  if (row.role === 'user') return resolvePerson(people, row.sender_id || actor || 'user', row.sender_display_name || 'あなた');
  const character = row.metadata?.character_name || (row.sender_type === 'character' ? row.sender_id : undefined);
  const id = character || (row.sender_type === 'agent' && row.sender_id) || session?.agent_id || row.metadata?.route?.provider || 'assistant';
  const label = row.sender_display_name || (character && character !== session?.character_name ? character : characterName || character || session?.character_name) || (row.role === 'assistant' ? 'アシスタント' : row.role);
  return (row.role === 'assistant' ? resolvePerson(people, id, label) : {id:row.role,name:label});
}
export function groupedAuthor(previous: ChatMessage | undefined, current: ChatMessage, priorId: string | undefined, id: string) {
  if (!previous || priorId !== id || previous.role !== current.role) return false;
  const a = parseMessageTime(previous.created_at), b = parseMessageTime(current.created_at);
  return !!a && !!b && a.toDateString() === b.toDateString() && b.getTime()-a.getTime() >= 0 && b.getTime()-a.getTime() < 420000;
}
export function validPerson(value: unknown): value is Person {
  if (!value || typeof value !== 'object') return false;
  const p = value as Person;
  return typeof p.id === 'string' && !!p.id && typeof p.name === 'string';
}
export async function readPeople(id: string, signal?: AbortSignal): Promise<Person[]> {
  const result = await api<{people: Person[]}>(path(id)+'/people', signal ? {signal} : undefined);
  return Array.isArray(result.people) ? result.people.filter(validPerson) : [];
}

export function GroupFaces(props: {session: string}) {
  const [people, setPeople] = createSignal<Person[]>([]);
  createEffect(() => props.session, id => {
    const controller = new AbortController();
    setPeople([]);
    if (id) void readPeople(id, controller.signal).then(items => {
      if (!controller.signal.aborted) setPeople(items);
    }).catch(() => {});
    return () => controller.abort();
  });
  return <span class={css.stack} aria-label="参加者">
    <For each={people().slice(0, 3)}>{person => <PersonAvatar person={person}/>}</For>
  </span>;
}

export function PersonNotice(props: {session: string; id: string; name: string}) {
  const [people, setPeople] = createSignal<Person[]>([]);
  createEffect(() => props.session, id => {
    const controller = new AbortController();
    setPeople([]);
    if (id && props.id) void readPeople(id, controller.signal).then(items => {
      if (!controller.signal.aborted) setPeople(items);
    }).catch(() => {});
    return () => controller.abort();
  });
  const person = () => resolvePerson(people(), props.id, props.name);
  return <span class={css.notice}><PersonAvatar person={person()}/><PersonName person={person()}/></span>;
}