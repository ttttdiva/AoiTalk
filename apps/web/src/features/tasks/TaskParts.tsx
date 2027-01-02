import { createEffect, createSignal, For, Show } from 'solid-js';
import type { JSX } from '@solidjs/web';
import { Icon, type IconName } from '../../Icon';
import css from './TaskDetail.module.css';

export type AttachmentRecord = {
  id: string;
  task_id: string;
  display_name: string;
  size_bytes: number;
  created_at: string;
};

export function SectionHeader(props: {
  icon: IconName;
  title: string;
  count?: string | number | undefined;
  extra?: JSX.Element;
  right?: JSX.Element;
}) {
  return <div class={css.sectionHeader}>
    <span class={css.sectionIcon} data-icon={props.icon}><Icon name={props.icon}/></span>
    <h3 class={css.sectionTitle}>{props.title}</h3>
    <Show when={props.count !== undefined && props.count !== '' && props.count !== 0}>
      <span class={css.sectionCount}>{props.count}</span>
    </Show>
    <Show when={props.extra}>{props.extra}</Show>
    <Show when={props.right}><span class={css.sectionSpacer}/>{props.right}</Show>
  </div>;
}

export function AddRow(props: {
  label: string;
  title?: string;
  text?: string;
  disabled?: boolean;
  onClick: (event: MouseEvent & { currentTarget: HTMLButtonElement }) => void;
  ref?: (el: HTMLButtonElement) => void;
}) {
  return <button ref={props.ref} type="button" class={css.addRow}
    aria-label={props.label} title={props.title ?? props.label}
    disabled={props.disabled} onClick={event => props.onClick(event)}>
    <span class={css.addRowIcon} aria-hidden="true"><Icon name="add"/></span>
    <Show when={props.text}><span>{props.text}</span></Show>
  </button>;
}

export function IconButton(props: {
  icon: IconName;
  label: string;
  title?: string | undefined;
  danger?: boolean | undefined;
  class?: string | undefined;
  disabled?: boolean | undefined;
  keyshortcuts?: string | undefined;
  onClick: (event: MouseEvent & { currentTarget: HTMLButtonElement }) => void;
  ref?: ((el: HTMLButtonElement) => void) | undefined;
}) {
  return <button ref={props.ref} type="button"
    class={[css.iconBtn, props.danger && css.iconBtnDanger, props.class]}
    aria-label={props.label} title={props.title ?? props.label}
    aria-keyshortcuts={props.keyshortcuts}
    disabled={props.disabled} onClick={event => props.onClick(event)}>
    <Icon name={props.icon}/>
  </button>;
}

export function Avatar(props: { name: string }) {
  const initial = () => {
    const trimmed = props.name.trim();
    return trimmed ? Array.from(trimmed)[0]!.toUpperCase() : '?';
  };
  return <span class={css.avatar} aria-hidden="true">{initial()}</span>;
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`;
  const mb = kb / 1024;
  return `${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB`;
}

const IMAGE_EXT = /\.(png|jpe?g|gif|webp|avif|svg|bmp|ico)$/i;

export function isImageFile(name: string, mime?: string): boolean {
  if (mime && mime.startsWith('image/')) return true;
  return IMAGE_EXT.test(name);
}

export function fileExtLabel(name: string): string {
  const idx = name.lastIndexOf('.');
  if (idx <= 0 || idx === name.length - 1) return 'FILE';
  const ext = name.slice(idx + 1).replace(/[^a-zA-Z0-9]/g, '').toUpperCase();
  return ext ? ext.slice(0, 5) : 'FILE';
}

export function splitFilename(name: string): { stem: string; ext: string } {
  const idx = name.lastIndexOf('.');
  if (idx <= 0 || idx === name.length - 1) return { stem: name, ext: '' };
  const ext = name.slice(idx);
  if (ext.length > 12 || /\s/.test(ext)) return { stem: name, ext: '' };
  return { stem: name.slice(0, idx), ext };
}

export type AttachmentTileItem = {
  key: string;
  name: string;
  sizeBytes: number;
  href?: string | undefined;
  previewSrc?: string | undefined;
  file?: File | undefined;
  isImage: boolean;
  metaTitle?: string | undefined;
};

function AttachmentTile(props: {
  item: AttachmentTileItem;
  canRemove: boolean;
  busy?: boolean | undefined;
  onRemove?: (() => void) | undefined;
}) {
  const [broken, setBroken] = createSignal(false);
  const [objectUrl, setObjectUrl] = createSignal('');

  createEffect(() => props.item.file, file => {
    if (!file || !props.item.isImage || typeof URL.createObjectURL !== 'function') {
      setObjectUrl('');
      return;
    }
    const url = URL.createObjectURL(file);
    setObjectUrl(url);
    return () => URL.revokeObjectURL(url);
  });

  const src = () => props.item.previewSrc || objectUrl();
  const showImage = () => props.item.isImage && !!src() && !broken();
  const fullTitle = () => {
    const meta = props.item.metaTitle;
    if (!meta) return props.item.name;
    return meta.includes(props.item.name) ? meta : `${props.item.name}（${meta}）`;
  };
  const parts = () => splitFilename(props.item.name);

  const visual = () => (
    <div class={css.attachThumb}>
      <Show when={showImage()} fallback={
        <div class={css.attachFileVisual}>
          <Icon name={props.item.isImage ? 'image' : 'file'}/>
          <span class={css.attachExt}>{fileExtLabel(props.item.name)}</span>
        </div>
      }>
        <img src={src()} alt={props.item.name} loading="lazy" onError={() => setBroken(true)}/>
      </Show>
    </div>
  );

  const info = () => (
    <div class={css.attachInfo}>
      <span class={css.attachName} title={fullTitle()}>
        <span class={css.attachStem} data-filename-stem>{parts().stem}</span>
        <Show when={parts().ext}>
          <span class={css.attachFileExt} data-filename-ext>{parts().ext}</span>
        </Show>
      </span>
      <span class={css.attachSize}>{formatBytes(props.item.sizeBytes)}</span>
    </div>
  );

  return <div class={css.attachTile}>
    <Show when={props.item.href} fallback={
      <div class={css.attachLink}>{visual()}{info()}</div>
    }>
      <a class={css.attachLink} href={props.item.href} download={props.item.name}
        aria-label={props.item.name} title={fullTitle()}>
        {visual()}{info()}
      </a>
    </Show>
    <Show when={props.canRemove && props.onRemove}>
      <button type="button" class={[css.iconBtn, css.iconBtnDanger, css.attachRemove]}
        disabled={props.busy}
        aria-label={props.item.name + ' の添付を削除'}
        title={props.item.name + ' を削除'}
        onClick={event => { event.preventDefault(); event.stopPropagation(); props.onRemove?.(); }}>
        <Icon name="remove"/>
      </button>
    </Show>
  </div>;
}

export function AttachmentGrid(props: {
  items: AttachmentTileItem[];
  canAdd: boolean;
  canRemove: boolean;
  busy?: boolean | undefined;
  onAdd: () => void;
  onRemove?: ((key: string) => void) | undefined;
}) {
  const empty = () => props.items.length === 0;
  return <Show when={!empty()} fallback={
    <Show when={props.canAdd} fallback={<p class={css.emptyHint}>なし</p>}>
      <div class={css.attachGrid}>
        <button type="button" class={[css.attachAddTile, css.attachAddEmpty]}
          disabled={props.busy} aria-label="ファイルを添付" title="ファイルを添付（ドロップ可）"
          onClick={() => props.onAdd()}>
          <Icon name="paperclip"/>
          <Icon name="add"/>
          <Show when={props.busy}><span>処理中…</span></Show>
        </button>
      </div>
    </Show>
  }>
    <div class={css.attachGrid}>
      <For each={props.items}>{item =>
        <AttachmentTile item={item} canRemove={props.canRemove} busy={props.busy}
          onRemove={props.onRemove ? () => props.onRemove!(item.key) : undefined}/>
      }</For>
      <Show when={props.canAdd}>
        <button type="button" class={css.attachAddTile}
          disabled={props.busy} aria-label="ファイルを添付" title="ファイルを添付（ドロップ可）"
          onClick={() => props.onAdd()}>
          <Icon name="paperclip"/>
          <Icon name="add"/>
          <Show when={props.busy}><span>処理中…</span></Show>
        </button>
      </Show>
    </div>
  </Show>;
}
