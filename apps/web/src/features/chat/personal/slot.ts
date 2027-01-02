/** 個人版のキャラクターが共通の画面へ足すもの。登録口は shell/persona.tsx。 */
import { PetProvider, usePet } from '../../pets';
import { SceneStatePanel as StatePanel } from '../SceneStatePanel';
import { isResident, leaveRoom, returnsToRoom } from '../roomLink';

export { PetProvider, usePet, StatePanel, isResident, leaveRoom, returnsToRoom };
export const noun = 'キャラクター';
export const loadPetSettings = () => import('../../pets/Settings');
export const loadSettings = () => import('./CharacterSettings');
export const settingsTerms = '会話キャラクター';
export const showsModelBadge = (person?: { character_type?: string | undefined; has_model?: boolean | undefined }) =>
  person?.character_type === 'roleplay' && person.has_model === true;

/** Variants share the display name; the plain slug is the one the companion voice and Mobile use. */
export function residentSlug(options: { slug: string; name: string; character_type?: string | undefined }[]) {
  const rows = options.filter(row => row.character_type === 'roleplay');
  return (rows.find(row => isResident(row.slug)) ?? rows.find(row => isResident(row.name)))?.slug;
}
