import { createMemo, createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';
import { Icon } from '../../Icon';
import { api, apiUrl, json, message, type ScreenProps } from '../../platform';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { Read } from '../../shell/Read';
import { stableId } from '../chat/conversation';
import { type Character, imageUrl, manage, part } from './api';
import { IMAGE_GEN_KEYS, ImageGenSection } from './ImageGen';
import { RevisionEditor, RigPanel } from './Rig';
import { Adoption, SharedProfiles } from './Shared';
import { CharacterState } from './State';
import { Irodori } from './Irodori';
import { LorebookScreen } from './Lorebooks';
import css from './characters.module.css';

const fields = {
  description: '説明', personality_summary: '性格', example_messages: '会話例',
  first_message: '最初の発言', scenario: 'シナリオ', system_prompt: 'システムプロンプト',
};
const sharedFields = ['description', 'personality_summary', 'example_messages'];
const voices = { voice_engine: '音声エンジン', voice_name: '音声名', voice_id: '音声ID', speaker_id: '話者ID' };
type Tab = 'profile' | 'adoption' | 'rig';

/** A registered image URL that hides itself after a failed load, so the text layout remains. */
function createImage(url: () => string | undefined) {
  const [failed, setFailed] = createSignal<string>();
  return {
    src: () => { const next = imageUrl(url()); return next && next !== failed() ? next : undefined; },
    broken: () => { setFailed(imageUrl(url())); },
  };
}

function Card(props: { page: ScreenProps; original: Character; refresh: () => void; saved: (id?: string) => void }) {
  const [base, setBase] = createSignal(() => props.original);
  const existing = createMemo(() => !!props.original.id);
  const draftKey = () => existing() ? 'characters:card:' + props.original.id : 'characters:card:new';
  const editDraft = createDraft<{ fields: Partial<Character>; alias: string }>({
    key: draftKey,
    actor: () => props.page.user?.id,
    initial: () => ({ fields: {}, alias: '' }),
    isEmpty: v => !v.alias.trim() && Object.keys(v.fields).length === 0,
  });
  const draft = createMemo<Character>(() => ({ ...base(), ...editDraft.value().fields }));
  const alias = () => editDraft.value().alias;
  const setAlias = (value: string) => editDraft.set(prev => ({ ...prev, alias: value }));
  const [tab, setTab] = createSignal<Tab>(() => props.page.route.sub === 'avatar' &&
    props.page.capabilities?.profile === 'personal' && props.original.id ? 'rig' : 'profile');
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal('');
  const [notice, setNotice] = createSignal('');
  const aliases = () => draft().recognition_aliases ?? [];
  function addAlias() {
    const name = alias().trim();
    if (!name || busy()) return;
    const currentAliases = aliases();
    editDraft.set(prev => ({
      alias: '',
      fields: currentAliases.includes(name) ? prev.fields : { ...prev.fields, recognition_aliases: [...currentAliases, name] },
    }));
    setNotice('');
  }
  const face = createImage(() => props.original.avatar_url);
  const portrait = createImage(() => props.original.portrait_url);
  const linked = createMemo(() => !!props.original.shared_character_id);
  const dirty = createMemo(() => !!alias().trim() || JSON.stringify(draft()) !== JSON.stringify(base()));
  const locked = createMemo(() => busy() || !props.page.online);
  let disposed = false;
  let writing = false;
  let chatId: string | undefined;
  let rigGuard: (() => boolean) | undefined;
  onSettled(() => () => { disposed = true; });

  function patch(values: Partial<Character>) {
    const currentBase = base();
    editDraft.set(prev => {
      const nextFields: Partial<Character> = { ...prev.fields, ...values };
      for (const k of Object.keys(values) as (keyof Character)[]) {
        if (JSON.stringify(nextFields[k]) === JSON.stringify(currentBase[k])) delete nextFields[k];
      }
      return { ...prev, fields: nextFields };
    });
    setNotice('');
  }

  function syncPersistedImageGen(updated: Character) {
    const synced: Partial<Character> = {};
    for (const key of IMAGE_GEN_KEYS) {
      if (updated[key] !== undefined) {
        (synced as Record<string, unknown>)[key] = updated[key];
      }
    }
    setBase(prev => ({ ...prev, ...synced }));
    editDraft.set(prev => {
      const nextFields: Partial<Character> = { ...prev.fields };
      for (const key of IMAGE_GEN_KEYS) {
        if (updated[key] !== undefined) delete nextFields[key];
      }
      return { ...prev, fields: nextFields };
    });
  }

  async function apply(intent: 'save' | 'toggle' | 'delete' | 'chat') {
    if (writing || locked()) return;
    if (intent === 'delete' && !window.confirm(`「${props.original.name}」を削除しますか？ この操作は取り消せません。`)) return;
    const id = props.original.id;
    const savedActor = props.page.user?.id;
    const savedKey = draftKey();
    const slug = props.original.slug;
    const url = id ? `${manage}/${part(id)}` : manage;
    const currentDraft = draft();
    const currentBase = base();
    const pendingAlias = alias().trim();
    const isLinked = linked();
    writing = true;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      if (intent === 'chat') {
        chatId ??= stableId();
        const reply = await api<{ session: { id: string } }>(`/api/conversations/client/${chatId}`,
          json('PUT', { character_name: slug, initial_greeting: false }));
        if (disposed) return;
        setBusy(false);
        onSettled(() => { if (!disposed) props.page.navigate('chat', reply.session.id); });
      } else if (intent === 'delete') {
        await api(url, { method: 'DELETE' });
        deleteDraft('session', savedActor, savedKey);
        if (disposed) return;
        editDraft.clear();
        setBusy(false);
        onSettled(() => { if (!disposed) props.saved(); });
      } else {
        const values: Record<string, unknown> = {};
        for (const key of [
          'name', 'slug', 'character_type', 'recognition_aliases',
          ...Object.keys(fields), ...Object.keys(voices), ...IMAGE_GEN_KEYS,
        ] as (keyof Character)[]) {
          if (isLinked && sharedFields.includes(key)) continue;
          if (currentDraft[key] !== undefined && (!id || currentDraft[key] !== currentBase[key])) values[key] = currentDraft[key];
        }
        const currentAliases = currentDraft.recognition_aliases ?? [];
        if (pendingAlias && !currentAliases.includes(pendingAlias)) values.recognition_aliases = [...currentAliases, pendingAlias];
        const op = intent === 'toggle';
        const result = await api<{ character: Character }>(url + (op ? '/toggle' : ''),
          op ? { method: 'POST' } : json(id ? 'PUT' : 'POST', values));
        deleteDraft('session', savedActor, savedKey);
        if (disposed) return;
        setBusy(false);
        editDraft.clear();
        setNotice('保存しました。');
        onSettled(() => { if (!disposed) props.saved(result.character.id); });
      }
    } catch (reason) {
      if (!disposed) setError(message(reason));
    } finally {
      writing = false;
      if (!disposed) setBusy(false);
    }
  }

  function changeTab(next: Tab) {
    if (next !== tab() && rigGuard && !rigGuard()) return;
    setError('');
    setTab(next);
  }

  return <div class={css.fields}>
    <div class={css.line}>
      <Show when={existing() && face.src()}>
        <img class={css.face} src={face.src()} alt="" decoding="async" onError={face.broken} />
      </Show>
      <h2>{existing() ? props.original.name : '新しいキャラクター'}</h2>
      <Show when={existing() && props.original.is_enabled}>
        <button class="outline" disabled={locked() || dirty()} onClick={() => void apply('chat')}>
          <Icon name="conversations" />会話を開始
        </button>
      </Show>
    </div>
    <Show when={existing()}>
      <div class={css.tabs}>
        <button aria-pressed={tab() === 'profile' ? 'true' : 'false'} onClick={() => changeTab('profile')}>会話設定</button>
        <button aria-pressed={tab() === 'adoption' ? 'true' : 'false'} onClick={() => changeTab('adoption')}>共有版の適用</button>
        <Show when={props.page.capabilities?.profile === 'personal'}>
          <button aria-pressed={tab() === 'rig' ? 'true' : 'false'} onClick={() => changeTab('rig')}>アバター</button>
        </Show>
      </div>
    </Show>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={notice()}><p role="status">{notice()}</p></Show>
    <Switch>
      <Match when={tab() === 'adoption'}>
        <Adoption page={props.page} character={props.original} reload={() => props.saved(props.original.id)} />
      </Match>
      <Match when={tab() === 'rig'}>
        <RigPanel actor={props.page.user?.id ?? ''} id={props.original.id} slug={props.original.slug}
          online={props.page.online} voice={props.page.capabilities?.features.tts_output === true}
          registerGuard={props.page.registerGuard} protect={guard => { rigGuard = guard; }} edit={build => props.page.navigate('characters', props.original.id, 'rig:' + build)} />
      </Match>
      <Match when={tab() === 'profile'}>
        <div class={existing() && portrait.src() ? `${css.profile} ${css.withPortrait}` : css.profile}>
        <Show when={existing() && portrait.src()}>
          <figure class={css.portrait}>
            <img src={portrait.src()} alt={`${props.original.name}の全身画像`} decoding="async" onError={portrait.broken} />
          </figure>
        </Show>
        <form class={css.fields} onSubmit={e => { e.preventDefault(); void apply('save'); }}>
          <DraftNotice resumed={editDraft.resumed()} disabled={busy()} onDiscard={() => { editDraft.discard(); setError(''); }} />
          <fieldset disabled={busy()} class={css.fields}>
            <legend>基本設定</legend>
            <div class={css.line}>
              <label>名前<input required maxlength="100" value={draft().name} onInput={e => patch({ name: e.currentTarget.value })} /></label>
              <label>識別名<input required maxlength="100" pattern="[a-z][a-z0-9_]{2,99}" value={draft().slug}
                readonly={existing()} onInput={e => patch({ slug: e.currentTarget.value })} /></label>
            </div>
            <div class={css.line}>
              <label>認識用の別名<input value={alias()} autocomplete="off"
                onInput={e=>setAlias(e.currentTarget.value)} onKeyDown={e=>{
                  if(e.key !== 'Enter' || e.isComposing || e.keyCode===229) return;
                  e.preventDefault();
                  if(!e.repeat) addAlias();
                }}/></label>
              <button type="button" class="outline" disabled={!alias().trim()} onClick={addAlias}>別名を追加</button>
              <For each={aliases()}>{(name,i)=>
                <button type="button" aria-label={name+' を別名から外す'}
                  onClick={()=>patch({recognition_aliases:aliases().filter((_,n)=>n!==i())})}>{name} ×</button>}
              </For>
            </div>
            <label>用途<select value={draft().character_type} onChange={e => patch({
              character_type: e.currentTarget.value === 'roleplay' ? 'roleplay' : 'assistant',
            })}><option value="assistant">アシスタント</option><option value="roleplay">ロールプレイ</option></select></label>
            <Show when={linked()}>
              <p class="muted">共有版を使用中</p>
            </Show>
            <For each={Object.keys(fields) as (keyof typeof fields)[]}>{key =>
              <label>{fields[key]}
                <textarea rows={key === 'system_prompt' ? 5 : 3} readonly={linked() && sharedFields.includes(key)}
                  value={draft()[key] ?? ''} onInput={e => patch({ [key]: e.currentTarget.value })} />
              </label>
            }</For>
            <ImageGenSection
              character={base()}
              online={props.page.online}
              disabled={busy()}
              onDraftChange={patch}
              onPersisted={syncPersistedImageGen}
            />
            <Show when={props.page.capabilities?.features.tts_output}>
              <details><summary>音声設定</summary>
              <Show when={existing() && props.page.capabilities?.profile === 'personal'}>
                <button type="button" class="outline" onClick={() => props.page.navigate('characters', props.original.id, 'irodori')}>
                  Irodori の音声を調整
                </button>
                <button type="button" class="outline" onClick={() => props.page.navigate('settings', 'drama', props.original.id)}>
                  Drama3 の音声を調整
                </button>
              </Show>
                <div class={css.pairs}>
                  <For each={Object.keys(voices) as (keyof typeof voices)[]}>{key =>
                    <label>{voices[key]}<input value={draft()[key] ?? ''} onInput={e => patch({ [key]: e.currentTarget.value })} /></label>
                  }</For>
                </div>
              </details>
            </Show>
          </fieldset>
          <div class={css.line}>
            <button class="primary" type="submit" disabled={locked() || !dirty()}>{busy() ? '保存中…' : '保存'}</button>
            <button type="button" disabled={!dirty() || busy()} onClick={() => { editDraft.discard(); setError(''); }}>元に戻す</button>
            <Show when={existing()}>
              <button type="button" class="outline" disabled={locked() || dirty()} onClick={() => void apply('toggle')}>
                {props.original.is_enabled ? '無効にする' : '有効にする'}
              </button>
              <a href={apiUrl(`${manage}/${part(props.original.id)}/export-png`)} download>カードを書き出す</a>
              <button type="button" class={css.danger} disabled={locked() || dirty()} onClick={() => void apply('delete')}>削除</button>
            </Show>
          </div>
        </form>
        </div>
      </Match>
    </Switch>
  </div>;
}

function Manager(props: { page: ScreenProps }) {
  const [revision, setRevision] = createSignal(0);
  const [search, setSearch] = createSignal('');
  const [error, setError] = createSignal('');
  const [busy, setBusy] = createSignal(false);
  const [notice, setNotice] = createSignal('');
  const controller = new AbortController();
  let file!: HTMLInputElement;
  const id = createMemo(() => props.page.route.id);
  const path = createMemo(() => id() ? `${manage}/${part(id()!)}` : '');
  onSettled(() => () => controller.abort());
  function saved(next?: string) {
    setRevision(n => n + 1);
    props.page.navigate('characters', next);
    setNotice(next ? 'キャラクターを保存しました。' : 'キャラクターを削除しました。');
  }
  async function upload(item: File) {
    if (busy()) return;
    setBusy(true);
    setError('');
    try {
      const form = new FormData();
      form.append('file', item);
      const init = item.name.toLowerCase().endsWith('.json') ? json('POST', JSON.parse(await item.text())) : { method: 'POST', body: form };
      const result = await api<{ character: Character }>(manage + '/import', { ...init, signal: controller.signal });
      saved(result.character.id);
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof SyntaxError ? 'JSON形式のカードを選択してください。' : message(reason));
    } finally { if (!controller.signal.aborted) setBusy(false); }
  }
  return <div class={css.grid}>
    <section class={css.rail}>
      <div class={css.line}>
        <button class="outline" onClick={() => props.page.navigate('characters', 'new')}><Icon name="add" />新規作成</button>
        <button disabled={!props.page.online || busy()} onClick={() => file.click()}>カードを取込</button>
        <input ref={el => { file = el; }} hidden type="file" accept=".png,.json" aria-label="キャラクターカード"
          onChange={e => { const selected = e.currentTarget.files?.[0]; if (selected) void upload(selected); e.currentTarget.value = ''; }} />
      </div>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <input type="search" name="character-query" aria-label="キャラクターを検索" placeholder="名前・識別名で検索…"
        value={search()} onInput={e => setSearch(e.currentTarget.value)} />
      <div class={css.list}>
        <Read<{ characters: Character[] }> path={manage} reload={revision()}>{data =>
          <For each={data.characters.filter(item => (item.name + ' ' + item.slug).toLowerCase().includes(search().toLowerCase().trim()))}
            fallback={<p>該当するキャラクターはありません。</p>}>{item => {
            const icon = createImage(() => item.avatar_url);
            return <button class={icon.src() ? `${css.item} ${css.withIcon}` : css.item} aria-current={item.id === id() ? 'page' : undefined}
              onClick={() => props.page.navigate('characters', item.id)}>
              <Show when={icon.src()}>
                <img class={css.icon} src={icon.src()} alt="" loading="lazy" decoding="async" onError={icon.broken} />
              </Show>
              <span class={css.label}>
                <strong>{item.name}</strong>
                <small>{item.character_type === 'roleplay' ? 'ロールプレイ' : 'アシスタント'}{item.is_enabled ? '' : '　無効'}{item.shared_character_id ? '　共有版' : ''}</small>
              </span>
            </button>;
          }}</For>
        }</Read>
      </div>
    </section>
    <section class={css.content}>
      <Show when={notice()}><p role="status">{notice()}</p></Show>
      <Switch fallback={<p class="muted">キャラクター未選択</p>}>
        <Match when={id() === 'new'}>
          <Card page={props.page} original={{ id: '', name: '', slug: '', character_type: 'roleplay', is_enabled: true }}
            refresh={() => setRevision(n => n + 1)} saved={saved} />
        </Match>
        <Match when={id()}>
          <Read<{ character: Character }> path={path()} reload={revision()}>{(result, refresh) =>
            <Card page={props.page} original={result.character} refresh={refresh} saved={saved} />
          }</Read>
        </Match>
      </Switch>
    </section>
  </div>;
}

export default function Screen(props: ScreenProps) {
  return <section class={css.page}>
    <div class={css.heading}>
      <button class="icon" aria-label="設定へ" title="設定へ" onClick={() => props.navigate('settings')}><Icon name="back" /></button>
      <h1>キャラクター</h1>
      <div class={css.tabs}>
        <button aria-pressed={!['shared', 'lorebooks'].includes(props.route.id ?? '') ? 'true' : 'false'} onClick={() => props.navigate('characters')}>会話</button>
        <button aria-pressed={props.route.id === 'shared' ? 'true' : 'false'} onClick={() => props.navigate('characters', 'shared')}>共有プロフィール</button>
        <Show when={props.capabilities?.profile === 'personal'}>
          <button aria-pressed={props.route.id === 'lorebooks' ? 'true' : 'false'} onClick={() => props.navigate('characters', 'lorebooks')}>LoreBook</button>
        </Show>
      </div>
    </div>
    <Switch fallback={<Manager page={props} />}>
      <Match when={props.route.id === 'shared'}><SharedProfiles page={props} /></Match>
      <Match when={props.route.id === 'lorebooks'}><LorebookScreen page={props} /></Match>
      <Match when={props.route.sub === 'irodori' && props.route.id} keyed>{id =>
        <div class={css.content}><Irodori page={props} id={id} /></div>}
      </Match>
      <Match when={props.route.id && props.route.sub?.startsWith('rig:')}>
        <RevisionEditor id={props.route.id!} build={props.route.sub!.slice(4)} back={() => props.navigate('characters', props.route.id)} />
      </Match>
      <Match when={props.route.id && props.route.sub && props.route.sub !== 'avatar'}>
        <div class={css.content}><CharacterState page={props} character={props.route.id!} session={props.route.sub!} /></div>
      </Match>
    </Switch>
  </section>;
}
