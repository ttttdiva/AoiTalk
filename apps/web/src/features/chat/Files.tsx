import { createMemo, createSignal, For, onCleanup, Show } from 'solid-js';
import { Icon } from '../../Icon';
import { apiUrl } from '../../platform';
import { AttachmentPreview, ComposerDialog } from './ComposerActions';
import { segment, type Attachment } from './conversation';
import { Glyph } from './MessageBody';
import css from './files.module.css';

export const isPicture = (name: string, type?: string | null) =>
  type ? /^image\/(png|jpe?g|gif|webp|avif|bmp)$/i.test(type) : /\.(png|jpe?g|gif|webp|avif|bmp)$/i.test(name);

function Draft(props: { file: File; open: () => void; remove: () => void; disabled: boolean }) {
  const picture = createMemo(() => isPicture(props.file.name, props.file.type) ? URL.createObjectURL(props.file) : '');
  onCleanup(() => { if (picture()) URL.revokeObjectURL(picture()); });
  return <li title={props.file.name}>
    <button type="button" class={css.tile} aria-label={props.file.name + ' をプレビュー'} onClick={() => props.open()}>
      <Show when={picture()} fallback={<><Glyph icon="clip" /><span>{props.file.name}</span></>}>{src => <img alt="" src={src()} />}</Show>
    </button>
    <button type="button" class={css.off} title="添付を外す" aria-label={props.file.name + ' の添付を外す'}
      disabled={props.disabled} onClick={() => props.remove()}><Icon name="close" /></button>
  </li>;
}

/** 送る前の添付。画像は名前でなく絵で見せる。 */
export function DraftFiles(props: { files: File[]; remove: (file: File) => void; disabled: boolean; closed?: () => void }) {
  const [open, setOpen] = createSignal<File>();
  return <Show when={props.files.length}>
    <ul class={css.files} aria-label="添付">
      <For each={props.files}>{file => <Draft file={file} disabled={props.disabled}
        open={() => setOpen(() => file)} remove={() => props.remove(file)} />}</For>
    </ul>
    <Show when={open()} keyed>{file => <AttachmentPreview file={file} close={() => { setOpen(undefined); props.closed?.(); }} />}</Show>
  </Show>;
}

function Sent(props: { item: Attachment; url: string; loaded?: (() => void) | undefined }) {
  const [open, setOpen] = createSignal(false);
  const [broken, setBroken] = createSignal(false);
  const name = () => <><Glyph icon="clip" /><span>{props.item.name}</span>
    <Show when={props.item.size}>{size => <small>{Math.ceil(size() / 1024)} KB</small>}</Show></>;
  return <li title={props.item.name}>
    <Show when={props.url && !broken()} fallback={<span class={css.tile}>{name()}</span>}>
      <Show when={isPicture(props.item.name, props.item.mime_type)}
        fallback={<a class={css.tile} href={props.url} target="_blank" rel="noopener">{name()}</a>}>
        <button type="button" class={css.picture} aria-label={props.item.name + ' を拡大'} onClick={() => setOpen(true)}>
          <img alt={props.item.name} src={props.url + '?size=640'} loading="lazy"
            onLoad={() => props.loaded?.()} onError={() => setBroken(true)} />
        </button>
      </Show>
    </Show>
    <Show when={open()}><ComposerDialog title={props.item.name} close={() => setOpen(false)}>
      <img alt={props.item.name} src={props.url} /></ComposerDialog></Show>
  </li>;
}

/** 送った後と受け取った添付。会話を読める人は、相手が送ったファイルも同じように見る。 */
export function SentFiles(props: {
  items: Attachment[] | undefined; session?: string | undefined; message?: string | null | undefined; loaded?: () => void;
}) {
  const url = (index: number) => props.session && props.message && props.items?.[index]?.path
    ? apiUrl(`/api/conversations/${segment(props.session)}/messages/${segment(props.message)}/attachments/${index}`) : '';
  return <Show when={props.items?.length}>
    <ul class={css.files}>
      <For each={props.items} keyed={item => item.path || item.name}>{(item, index) =>
        <Sent item={item()} url={url(index())} loaded={props.loaded} />}</For>
    </ul>
  </Show>;
}
