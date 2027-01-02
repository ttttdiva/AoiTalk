import { createMemo, createSignal, For, Show } from 'solid-js';
import { apiUrl } from '../../platform';
import { logoBoxes, logoPaths } from './providerLogoPaths';
import { providerBrand } from './providerBrands';
import aoitalk from './provider-logos/aoitalk.svg';
import sglang from './provider-logos/sglang.png';
import css from './route.module.css';

export { providerBrand };
/**
 * Brands whose logo only exists as a coloured image (it cannot follow the text colour): SGLang's emblem and
 * AoiTalk's own mark, which stands for the AoiTalk routing profile.
 */
const images: Record<string, string> = { sglang, aoitalk };
/** Neutral ring for a provider id the catalogue does not know yet. It carries no brand claim. */
const unknown = ['M12 3a9 9 0 100 18 9 9 0 000-18zm0 2a7 7 0 110 14 7 7 0 010-14z'];

export function ProviderLogo(props: { id: string }) {
  const brand = createMemo(() => providerBrand(props.id));
  const image = createMemo(() => images[brand() ?? '']);
  const paths = createMemo(() => logoPaths[brand() ?? ''] ?? unknown);
  return <Show when={image()} fallback={
    <svg class={css.logo} data-provider-brand={brand() ?? 'unknown'} viewBox={logoBoxes[brand() ?? ''] ?? '0 0 24 24'}
      fill="currentColor" fill-rule="evenodd" aria-hidden="true">
      <For each={paths()}>{d => <path d={d} />}</For>
    </svg>}>
    <img class={css.logo} data-provider-brand={brand()} src={image()} alt="" width="16" height="16" draggable="false" />
  </Show>;
}

/** Characters only expose same-origin API images. Anything else is not loaded. */
export function faceUrl(path: string | undefined): string | undefined {
  if (!path) return undefined;
  try { return apiUrl(path); } catch { return undefined; }
}

export function CharacterFace(props: { name: string; src?: string | undefined }) {
  const [broken, setBroken] = createSignal('');
  const src = createMemo(() => faceUrl(props.src));
  return <Show when={src() && broken() !== src()}
    fallback={<span class={css.faceMissing} aria-hidden="true">{Array.from(props.name.trim())[0] ?? ''}</span>}>
    <img class={css.face} src={src()} alt="" width="24" height="24" loading="lazy" decoding="async" draggable="false"
      onError={() => setBroken(src() ?? '')} />
  </Show>;
}
