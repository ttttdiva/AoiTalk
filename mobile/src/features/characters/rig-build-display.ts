/**
 * Labels for a model version in the character animation list.
 *
 * Pure (no imports) so that screens and tests can use it without the API client.
 * Internal format names ("legacy-unavailable", "aoirig") never reach the screen.
 */
export const LEGACY_BUILD_LABEL = '旧形式・再生不可';
export const MODEL_UNAVAILABLE_LABEL = '再生不可';

type DisplayBuild = {
  display_name?: string | null;
  revision: number;
  model_format?: string | null;
  status: string;
};

const UUID_LIKE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Only See-through Rig packages play; missing, aoirig and legacy formats do not. */
export const isPlayableFormat = (build: { model_format?: string | null }) => build.model_format === 'seethrough-rig';

/** A package exported from a bare project carries the project id as its name; that is not a label. */
export function buildName(build: Pick<DisplayBuild, 'display_name'>): string {
  const name = (build.display_name ?? '').trim();
  return name && !UUID_LIKE.test(name) ? name : '';
}

/** Row title: the package name with its version, or just the version for unnamed builds. */
export function buildTitle(build: Pick<DisplayBuild, 'display_name' | 'revision'>): string {
  const name = buildName(build);
  return name ? `${name} · v${build.revision}` : `版${build.revision}`;
}

/**
 * Second line of a row. `source` is the build's origin label, `statusLabel` its
 * status label. An old-format build is not previewable, so "check the look" never
 * applies to it, a build whose files are gone is simply not playable, and a model
 * that is already in use (`active`) has nothing left to check: its ready label is
 * dropped (the row title already says "使用中").
 */
export function buildStateText(build: DisplayBuild, source: string, statusLabel: string, filesLost = false, active = false): string {
  if (!isPlayableFormat(build)) return build.status === 'ready' ? LEGACY_BUILD_LABEL : `${LEGACY_BUILD_LABEL} · ${statusLabel}`;
  if (filesLost) return `${source} · ${MODEL_UNAVAILABLE_LABEL}`;
  if (active && build.status === 'ready') return source;
  return `${source} · ${statusLabel}`;
}
