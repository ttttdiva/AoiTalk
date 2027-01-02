import { createDragReorder } from '../operations/DragReorder';
import { createEffect, createMemo, createSignal, For, onCleanup, Show } from 'solid-js';
import { api, ApiError, json, sessionSignal, type ScreenProps } from '../../platform';
import { createDraft, deleteDraft, DraftNotice } from '../../shell/draft';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import { action, createQuery } from '../operations/async';
import { ActionState, ReadState } from '../operations/shared';
import { readVoice, sample, unavailable, verifyCharacter, voicePath, type VoiceCharacter } from '../personal-integrations/DramaVoice';
import { part } from './api';
import css from './characters.module.css';
import style from './Irodori.module.css';
import { IrodoriText } from './IrodoriText';

const models = [
  ['v4.1-small', 'v4.1 Small'], ['v5-small', 'v5 Small'], ['v5-small-pdd', 'v5 Small PDD（高速）'], ['v5-small-mf', 'v5 Small MF（高速）'],
  ['v4-large', 'v4 Large'], ['v4.1-anime', 'v4.1 Anime'], ['v3-voice-design', 'v3 VoiceDesign'],
] as const;
type Parameters = Record<string, unknown>;
interface Asset { id: string; display_name: string; duration_seconds: number; size_bytes?: number }
interface Listing { success: boolean; assets: Asset[]; total_duration_seconds: number; max_duration_seconds: number }
interface Devices { available: boolean; devices: Array<{ id: string; name: string; label?: string }>; reason_message?: string }
interface Capture { capture_id: string; status: string; duration_seconds?: number; error?: string }
interface Recording { success: boolean; capture: Capture; asset?: Asset }
const engine = 'irodori_tts';

export function previewParameters(params: Parameters, text: string) {
  const model = models.find(([id]) => params.irodori_model === id)?.[0];
  const v5 = !!model?.startsWith('v5-small');
  const voice = model === 'v5-small' ? String(params.voice_caption ?? '').trim() : '';
  return { text: text.trim(), caption: String(params.caption ?? '').trim(),
    ...(model && {irodori_model: model}),
    ...(v5 && { voice_caption: voice, style_caption: String(params.style_caption ?? params.caption ?? '').trim() }),
    ...(voice && {reference_asset_ids: []}),
  };
}

export function voiceSettings(original: VoiceCharacter, latest: VoiceCharacter, edits: Parameters) {
  if (latest.id !== original.id || latest.voice_engine !== original.voice_engine ||
      Object.keys(edits).some(key => original.voice_parameters?.[key] !== latest.voice_parameters?.[key])) {
    throw new ApiError(409, '音声設定が別の画面で変更されました。一度戻って開き直してください。');
  }
  // Upload, capture and sorting update the server's reference metadata immediately.
  return { voice_engine: engine, voice_parameters: { ...latest.voice_parameters, ...edits } };
}

export function Irodori(props: { page: ScreenProps; id: string }) {
  const actor = () => props.page.capabilities?.profile === 'personal' &&
    props.page.capabilities.features.tts_output === true ? props.page.user?.id : undefined;
  return <div class={css.fields}>
    <div class={css.line}>
      <button class="outline" onClick={() => props.page.navigate('characters',props.id)}>プロフィールへ</button>
      <h2>Irodori-TTS</h2>
    </div>
    <Show when={actor()} keyed fallback={<p role="alert">このアカウントでは音声を設定できません。</p>}>
      {user => <Editor page={props.page} user={user} id={props.id} />}
    </Show>
  </div>;
}

function Editor(props: { page: ScreenProps; id:string; user:string }) {
  const character = createQuery<VoiceCharacter>(() => props.id, (id, signal) => readVoice(id,props.user,signal));
  const base = () => voicePath(props.id) + '/voice-assets';
  const assets = createQuery<Listing>(() => character.data() ? base() : undefined);
  const devices = createQuery<Devices>(() => character.data() ? base() + '/devices' : undefined);
  const [device, setDevice] = createSignal('');
  const [capture,setCapture] = createSignal<Capture>();
  const draftKey = () => 'characters:irodori:' + props.id;
  const editsDraft = createDraft<Parameters>({
    key: draftKey,
    actor: () => props.user,
    initial: () => ({}),
    isEmpty: v => Object.keys(v).length === 0,
  });
  const edits = () => editsDraft.value();
  const [text,setText] = createSignal('こんにちは、これはIrodori-TTSの試聴です。');
  const [audio,setAudio] = createSignal<{url:string; name:string}>();
  const [drop,setDrop] = createSignal(false);
  const state = action();
  const lifetime = new AbortController();
  const signal = lifetime.signal;
  let disposed = false;
  const parameters = createMemo(() => ({...character.data()?.voice_parameters,...edits()}));
  const model = () => models.find(([id]) => id === parameters().irodori_model)?.[0] ?? models[0][0];
  const v5 = () => model().startsWith('v5-small');
  const voice = () => model() === 'v5-small' && !!String(parameters().voice_caption ?? '').trim();
  const dirty = () => editsDraft.dirty();
  const busy = () => state.busy() || !!capture();
  const locked = () => !props.page.online || busy();
  const full = () => !assets.data() || assets.data()!.total_duration_seconds >= assets.data()!.max_duration_seconds;
  let player: HTMLAudioElement | undefined;
  let currentUrl = '';
  let previewTask: AbortController | undefined;
  function stopPlayback() {
    if (currentUrl) {
      player?.pause();
      URL.revokeObjectURL(currentUrl);
      currentUrl = '';
      setAudio(undefined);
    }
  }
  onCleanup(() => {
    disposed = true;
    lifetime.abort();
    if (currentUrl) URL.revokeObjectURL(currentUrl);
  });
  function edit(key:string, value:unknown) {
    state.clear();
    editsDraft.set(prev => ({...prev,[key]:value}));
  }
  function save() {
    const original = character.data();
    if (!original || locked()) return;
    const savedActor = props.user;
    const savedKey = draftKey();
    const savedId = props.id;
    const changes = {...edits()};
    if ('irodori_model' in changes || 'voice_caption' in changes) changes.no_ref = voice();
    if (v5() && model() !== 'v5-small') changes.voice_caption = '';
    async function submit() {
      const latest = await readVoice(savedId, savedActor, sessionSignal());
      const body = voiceSettings(original!,latest,changes);
      const result = verifyCharacter(await api(voicePath(savedId), json('PUT',body)),savedId,savedActor);
      if (result.voice_engine !== engine || Object.keys(changes).some(key => result.voice_parameters?.[key] !== changes[key])) throw unavailable();
      deleteDraft('session', savedActor, savedKey);
      return result;
    }
    void state.run(submit, result => {
      character.replace(result); editsDraft.clear(); state.setNotice('Irodori の音声設定を保存しました。');
    });
  }
  const [previewing,setPreviewing] = createSignal(false);
  function play(asset?:Asset) {
    if (locked() || (!asset && !text().trim())) return;
    stopPlayback();
    const controller = new AbortController();
    previewTask = controller;
    const path = base() + (asset ? '/' + part(asset.id) + '/content' : '/preview');
    const init = asset ? {} : json('POST',previewParameters(parameters(),text()));
    setPreviewing(!asset);
    void state.run(() => sample(path,init,AbortSignal.any([signal,controller.signal])), blob => {
      currentUrl = URL.createObjectURL(blob);
      setAudio({url:currentUrl, name:asset?.display_name ?? '試聴結果'});
    }).finally(() => { if (!signal.aborted) setPreviewing(false); });
  }
  async function modify(path:string,init:RequestInit) {
    const result = await api<{success:boolean}>(path,init);
    if (!result.success) throw unavailable();
  }
  function upload(files: File[]) {
    if (!files.length || locked() || full()) return;
    const uploadBase = base();
    async function send() {
      const failed: string[] = [];
      for (const file of files) {
        sessionSignal().throwIfAborted();
        if (!/\.(wav|wave|ogg|flac)$/iu.test(file.name)) {failed.push(file.name); continue;}
        const form = new FormData();
        form.set('file',file);
        try { await modify(uploadBase,{method:'POST',body:form}); }
        catch (e) {
          if (e instanceof ApiError && (e.status === 401 || e.status === 403)) throw e;
          failed.push(file.name);
        }
      }
      if (!disposed) await assets.reload();
      if (failed.length) throw new ApiError(422,'追加できなかった音声　' + failed.join('、'));
    }
    void state.run(send, () => state.setNotice('参照音声を追加しました。'));
  }
  const reorder = createDragReorder({ count: () => assets.data()?.assets.length ?? 0, disabled: () => locked() || assets.busy(), move: (from,to) => { const asset = assets.data()?.assets[from]; if (asset) updateAsset(asset,to-from); } });
  function updateAsset(asset:Asset, direction:number) {
    if (locked() || assets.busy() || !assets.data()) return;
    const ids = assets.data()!.assets.map(item => item.id);
    const index = ids.indexOf(asset.id);
    if (index < 0 || index+direction < 0 || index+direction >= ids.length) return;
    if (!direction && !window.confirm('「' + asset.display_name + '」を削除しますか？ この操作は取り消せません。')) return;
    stopPlayback();
    ids.splice(index,1);
    ids.splice(index+direction,0,asset.id);
    const url = base() + (direction ? '/order' : '/' + part(asset.id));
    void state.run(() => modify(url,direction ? json('PATCH',{asset_ids:ids}) : {method:'DELETE'}), () => {
      void assets.reload();
      state.setNotice(direction ? '参照音声の順序を変更しました。' : '参照音声を削除しました。');
    });
  }
  function accept(result:Recording) {
    if (!result.success || !result.capture?.capture_id) {state.setError('録音状態を確認できません。');return;}
    const row = result.capture;
    if (row.status === 'recording' || row.status === 'stopping') {setCapture(row);return;}
    setCapture(undefined);
    if (row.status === 'ready' && result.asset) {
      void assets.reload();
      state.setNotice('録音を参照音声に追加しました。');
    } else state.setError(row.error || '録音結果を確認できませんでした。');
  }
  function record() {
    if (locked() || full() || !devices.data()?.devices.length || devices.data()?.available === false) return;
    stopPlayback();
    const init = json('POST',device() ? {device_id:device()} : {});
    const path = base() + '/capture/start';
    void state.run(() => api<Recording>(path,{...init,signal}),accept);
  }
  const capturePath = (id:string) => base() + '/capture/' + part(id);
  function stop() {
    const id = capture()?.capture_id;
    if (!id || state.busy()) return;
    const path = capturePath(id) + '/stop';
    void state.run(() => api<Recording>(path,{method:'POST',signal}),accept);
  }
  createEffect(() => capture()?.capture_id, id => {
    if (!id) return;
    const controller = new AbortController();
    let checking = false;
    const timer = window.setInterval(async () => {
      if (checking || state.busy()) return;
      checking = true;
      try {
        const data = await api<Recording>(capturePath(id),{signal:controller.signal});
        if (capture()?.capture_id === id && !state.busy()) accept(data);
      } catch(e) {
        if (controller.signal.aborted) return;
        if (e instanceof ApiError && [403,404].includes(e.status)) setCapture(undefined);
        state.setError('録音状態を取得できません。停止して録音結果を確認してください。');
      } finally { checking = false; }
    },1000);
    return () => { window.clearInterval(timer); controller.abort(); };
  });
  return <>
    <ReadState busy={character.busy()} error={character.error()} retry={character.reload} />
    <Show when={character.data()}>{row => <>
      <h3>{row().name} の音声</h3>
      <DraftNotice resumed={editsDraft.resumed()} disabled={locked()} onDiscard={() => { editsDraft.discard(); state.clear(); }} />
      <fieldset class={css.fields} disabled={locked()}>
        <label>Irodori-TTSモデル
          <select value={model()} onChange={e => edit('irodori_model',e.currentTarget.value)}>
            <For each={models}>{([id,label]) => <option value={id}>{label}</option>}</For>
          </select>
        </label>
        <Show when={model() === 'v5-small'}>
          <label>声質（Voice Caption）<textarea maxlength={1000} rows={2} value={String(parameters().voice_caption ?? '')}
            onInput={e => edit('voice_caption',e.currentTarget.value)} /></label>
        </Show>
        <label>{v5() ? '演技・話し方（Style Caption）' : '読み上げ方（caption）'}
          <textarea rows={2} maxlength={1000} value={String((v5() ? parameters().style_caption : undefined) ?? parameters().caption ?? '')}
            onInput={e => edit(v5() ? 'style_caption' : 'caption',e.currentTarget.value)} />
        </label>
        <Show when={v5()}>
          <Show when={model() === 'v5-small'}><div class={css.pairs}>
            <For each={[['cfg_scale_style','Style CFG'],['cfg_scale_tag','Tag CFG']] as const}>{([key,label]) =>
              <label>{label}<input type="number" min={0} max={12} step={0.1} value={String(parameters()[key] ?? 5)}
                onChange={e => edit(key,Math.max(0,Math.min(12,Number(e.currentTarget.value))))} /></label>}
            </For>
          </div></Show>
          <label class={css.check}><input type="checkbox" checked={parameters().v5_auto_tags === true}
            onChange={e => edit('v5_auto_tags',e.currentTarget.checked)} />会話の読み上げにLLMが演技タグを自動付与する</label>
          <Show when={parameters().v5_auto_tags === true}>
            <div class={css.pairs}>
              <label>OpenAI互換API URL<input value={String(parameters().v5_tag_llm_url ?? 'http://127.0.0.1:8080/v1')}
                onInput={e => edit('v5_tag_llm_url',e.currentTarget.value)} /></label>
              <label>LLMモデルID<input value={String(parameters().v5_tag_llm_model ?? '')}
                onInput={e => edit('v5_tag_llm_model',e.currentTarget.value)} /></label>
            </div>
          </Show>
        </Show>
        <button class="primary" disabled={!dirty() && row().voice_engine === engine} onClick={save}>Irodori を使う設定で保存</button>
      </fieldset>
      <ActionState state={state} />
      <div class={css.line}>
        <h3>参照音声</h3>
        <RefreshOnReturn blocked={locked() || assets.busy()} run={assets.reload} />
      </div>
      <ReadState busy={assets.busy()} error={assets.error()} retry={assets.reload} />
      <Show when={assets.data()}>{list => <>
        <div class={style.total}><progress max={list().max_duration_seconds} value={list().total_duration_seconds} />
          {list().total_duration_seconds.toFixed(1)} / {list().max_duration_seconds} 秒</div>
        <div class={style.upload} data-over={drop() ? 'true':'false'} onDragOver={e => {e.preventDefault();setDrop(true);}}
          onDragLeave={() => setDrop(false)} onDrop={e => {e.preventDefault();setDrop(false);upload(Array.from(e.dataTransfer?.files ?? []));}}>
          <label>参照音声ファイル（WAV・OGG・FLAC）
            <input type="file" multiple accept=".wav,.wave,.ogg,.flac" disabled={locked() || full()}
              onKeyDown={event => { if (event.repeat && event.key === 'Enter') event.preventDefault(); }}
              onChange={e => {upload(Array.from(e.currentTarget.files ?? []));e.currentTarget.value='';}} />
          </label>
        </div>
        <For each={list().assets}>{(item,index) =>
          <div class={style.asset} {...reorder.row(index)}>
            <div><strong>{item.display_name}</strong><small>{item.duration_seconds.toFixed(1)} 秒 {item.size_bytes ? ' · ' + Math.ceil(item.size_bytes/1024) + ' KB' : ''}</small></div>
            <button disabled={locked()} onClick={() => play(item)}>再生</button>
            <button disabled={locked()} onClick={() => updateAsset(item,0)}>削除</button>
          </div>}
        </For>
      </>}</Show>
      <div class={css.line}>
        <h3>PCスピーカー録音</h3>
        <RefreshOnReturn blocked={locked() || devices.busy()} run={() => {void devices.reload();}} />
      </div>
      <ReadState busy={devices.busy()} error={devices.error()} retry={devices.reload} />
      <Show when={devices.data()}>{data =>
        <Show when={data().available !== false && data().devices.length} fallback={<p class="muted">{data().reason_message || '録音できる出力機器がありません。'}</p>}>
          <div class={css.line}>
            <label>録音する出力機器<select disabled={locked()} value={device()} onChange={e => setDevice(e.currentTarget.value)}>
              <option value="">既定の出力機器</option>
              <For each={data().devices}>{d => <option value={d.id}>{d.label || d.name}</option>}</For>
            </select></label>
            <Show when={capture()} fallback={<button class="outline" disabled={locked() || full()} onClick={record}>録音開始</button>}>
              {live => <>
                <span role="status">録音中　{Math.floor(live().duration_seconds ?? 0)} 秒</span>
                <button class="outline" disabled={state.busy()} onClick={stop}>録音停止</button>
              </>}
            </Show>
          </div>
        </Show>}
      </Show>
      <Show when={v5()} fallback={
        <label>試聴テキスト<textarea rows={2} value={text()} onInput={e => setText(e.currentTarget.value)} /></label>
      }>
        <IrodoriText value={text()} change={setText}/>
      </Show>
      <div class={css.line}>
        <button class="outline" disabled={locked() || !text().trim()} onClick={() => play()}>{previewing() ? '試聴音声を生成中…' : '試聴音声を生成'}</button>
        <Show when={previewing()}><button onClick={() => previewTask?.abort()}>試聴の待機を中止</button></Show>
        <Show when={audio()}>{item =>
          <><audio ref={player} aria-label={item().name} controls autoplay src={item().url} />
            <button onClick={stopPlayback}>再生を終了</button></>}
        </Show>
      </div>
    </>}</Show>
  </>;
}
