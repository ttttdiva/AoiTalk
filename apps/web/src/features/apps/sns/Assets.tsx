import { RefreshOnReturn } from '../../../shell/RefreshOnReturn';
import { createMemo, createSignal, For, onSettled, Show } from 'solid-js';

import { api, apiUrl, ApiError, request, type ScreenProps } from '../../../platform';
import { action, createGuard, createQuery, operationKey } from '../../operations/async';
import { command, media, mediaItem } from '../opportunities/business';
import { date, segment, type Schema } from '../../operations/domain';
import { belongs, digest, scopedContent, type Content, type Scope } from './media';
import { ActionState, ReadState } from '../../operations/shared';
import css from './sns.module.css';

export type Asset = Schema['MediaAssetResponse'];
type Candidate = Schema['MediaAssetSourceResponse'];
export interface Binding { screen: ScreenProps; scope:Scope; content:Content }

export function validAsset(value: Asset, scope: Scope) {
  return value.persona_id === scope.person && belongs(value,scope) && !!value.asset_revision_id &&
    !!value.generation_output_id && digest(value.sha256) && digest(value.revision_hash) &&
    Number.isSafeInteger(value.size_bytes) && value.size_bytes > 0 &&
    /^(?:image\/(?:png|jpeg|webp|gif)|video\/(?:mp4|webm|quicktime))$/u.test(value.mime_type);
}

export function preview(value: Asset) {
  return apiUrl(mediaItem('assets',value.generation_output_id) + '/preview?expected_sha256=' + segment(value.sha256));
}

export function createAssets(scope: () => Scope) {
  return createQuery<Asset[]>(() => media + '/assets?persona_id=' + segment(scope().person) + '&limit=100');
}

async function sha(file: File) {
  const bytes = await file.arrayBuffer();
  const hash = await crypto.subtle.digest('SHA-256',bytes);
  return [...new Uint8Array(hash)].map(n => n.toString(16).padStart(2,'0')).join('');
}

export function Assets(props: Binding) {
  const entries = createAssets(() => props.scope);
  const [open,setOpen] = createSignal(false);
  const [file,setFile] = createSignal<File>();
  const [selected,setSelected] = createSignal('');
  const [partial,setPartial] = createSignal(false);
  const [verified,setVerified] = createSignal('');
  const changes = action();
  const send = command();
  const key = operationKey();
  createGuard(() => props.screen, () => !!file() || !!selected(), changes.busy);
  let choice!: HTMLInputElement;
  const controller = new AbortController();
  onSettled(() => () => controller.abort());
  const visible = createMemo(() => entries.data()?.filter(asset => validAsset(asset,props.scope) &&
    (!asset.content_item_id || asset.content_item_id === props.content.id)));
  const caps = createQuery<Schema['MediaAssetCapabilitiesResponse']>(() => media + '/assets/capabilities');
  const sources = createQuery<Candidate[]>(() => open() ? media + '/asset-sources?persona_id=' + segment(props.scope.person) : undefined,
    async (url,signal) => {
      const response = await request(url,{signal});
      const values = await response.json();
      signal.throwIfAborted();
      if (!Array.isArray(values)) throw new ApiError(502,'素材一覧を確認できません。');
      setPartial(response.headers.get('x-media-asset-sources-partial') === 'true');
      return values;
    });
  const selectedSource = createMemo(() => sources.data()?.find(item =>
    item.source_kind + ':' + item.source_id === selected()));
  const disabled = () => !props.screen.online || changes.busy() || !scopedContent(props.content,props.scope);
  function saved(asset:Asset) {
    if (!validAsset(asset,props.scope) || asset.content_item_id !== props.content.id) {
      throw new ApiError(409,'保存した素材の所有者・企画・版を照合できません。');
    }
    key.clear();
    setSelected('');setFile(undefined);if (choice) choice.value = '';
    changes.setNotice('保存先と素材の内容を照合しました。');
    void entries.reload();
  }
  function upload() {
    const data = caps.data();
    const initialFile = file();
    if (!data || !initialFile || disabled()) return;
    const limit = initialFile.type.startsWith('video/') ? data.video_max_bytes : data.image_max_bytes;
    if (data.upload_transport !== 'binary_stream' || !data.supported_mime_types.includes(initialFile.type) ||
        !Number.isSafeInteger(limit) || limit <= 0 || !initialFile.size || initialFile.size > limit) {
      changes.setError('対応する形式と上限を確認してください。');
      return;
    }
    const params = new URLSearchParams({ persona_id:props.scope.person, content_item_id:props.content.id,
      expected_content_item_hash:props.content.content_hash });
    async function submit(blob:File) {
      const hash = await sha(blob);
      controller.signal.throwIfAborted();
      const asset = await api<Asset>(media + '/assets/upload?' + params, {
        method:'POST',headers:{'X-Asset-SHA256':hash, 'Idempotency-Key':key.claim([params.toString(),hash]),'Content-Type':blob.type},
        body:blob,signal:controller.signal,
      });
      if (asset.sha256 !== hash || asset.size_bytes !== blob.size) throw new ApiError(409,'素材が一致しません。');
      return asset;
    }
    void changes.run(() => submit(initialFile),saved);
  }
  function register() {
    const item = selectedSource();
    if (disabled() || !item || !digest(item.sha256)) return;
    const body: Schema['MediaAssetRegisterRequest'] = {
      persona_id:props.scope.person, content_item_id:props.content.id, expected_content_item_hash:props.content.content_hash,
      source_kind:item.source_kind, source_id:item.source_id, expected_sha256:item.sha256,
    };
    function registered(row:Asset) {
      if (row.sha256 !== body.expected_sha256) throw new ApiError(409,'登録素材の内容が一致しません。');
      saved(row);
    }
    void changes.run(() => send<Asset>(media+'/assets/register','POST',body),registered);
  }
  return <>
    <div class={css.line}><h3>登録素材</h3><RefreshOnReturn blocked={entries.busy()} run={entries.reload}/></div>
    <ReadState busy={entries.busy()} error={entries.error()} retry={entries.reload} />
    <For each={visible()}>{row => <div class={css.lineItem}>
      <div class={css.line}>
        <strong>{row.mime_type} · {row.size_bytes.toLocaleString()} B</strong>
        <button class={css.link} onClick={() => setVerified(v => v === row.generation_output_id ? '' : row.generation_output_id)}>
          {verified()===row.generation_output_id?'閉じる':'プレビュー'}
        </button>
      </div>
      <p class={css.meta}>{row.source_kind} · {date(row.created_at)} · {row.generation_output_id}</p>
      <Show when={verified()===row.generation_output_id}>
        <Show when={row.mime_type.startsWith('image/')} fallback={
          <video controls preload="metadata" src={preview(row)} style={{width:'100%','max-height':'46dvh'}} />
        }>
          <img src={preview(row)} loading="lazy" alt="選択した登録素材" style={{'max-width':'100%','max-height':'46dvh'}} />
        </Show>
        <p class={css.meta}>SHA-256　{row.sha256}</p>
      </Show>
    </div>}</For>
    <ReadState busy={caps.busy()} error={caps.error()} retry={caps.reload} />
    <Show when={caps.data()}>{data =>
      <div class={css.lineItem}>
        <label class={css.field}>端末の素材
          <input ref={choice} name="asset" type="file" disabled={disabled()} accept={data().supported_mime_types.join(',')}
            onChange={e => setFile(e.currentTarget.files?.[0])} />
        </label>
        <p class={css.meta}>画像 {Math.floor(data().image_max_bytes/1048576)} MB、動画 {Math.floor(data().video_max_bytes/1048576)} MBまで</p>
        <button class="outline" disabled={!file() || disabled()} onClick={upload}>選択した素材を登録</button>
      </div>}
    </Show>
    <ActionState state={changes} />
    <button class="outline" onClick={() => setOpen(value => !value)}>{open()?'登録候補を閉じる':'既存の制作物から選択'}</button>
    <Show when={open()}>
      <ReadState busy={sources.busy()} error={sources.error()} retry={sources.reload} />
      <Show when={partial()}><p class={css.meta}>一部の候補を取得できませんでした。</p></Show>
      <For each={sources.data()}>{row =>
        <label class={css.check}>
          <input type="radio" name="source" checked={selectedSource()===row} disabled={disabled() || !digest(row.sha256)}
            onChange={() => setSelected(row.source_kind + ':' + row.source_id)} />
          <span>{row.source_kind} · {row.mime_type} · {row.size_bytes?.toLocaleString()} B
            <span class={css.meta}>{row.source_id}</span></span>
        </label>}
      </For>
      <button class="outline" disabled={!selectedSource() || disabled()} onClick={register}>選択した制作物を登録</button>
    </Show>
  </>;
}
