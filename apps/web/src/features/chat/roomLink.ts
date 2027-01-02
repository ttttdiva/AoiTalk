export type { RoomTurn } from '../../shell/persona';

const normalized = (name: string) => name.normalize('NFKC').replace(/[\s_-]+/gu, '').toLowerCase();

/** The room has one model: 鳴花ヒメ (the same names the companion voice looks for). */
export const isResident = (...names: (string | undefined)[]) =>
  names.some(name => !!name && ['meikahime', '鳴花ヒメ'].includes(normalized(name)));

/** The room was left to look at a character's memory and state: going back to that
 * conversation returns to the room. Read once, by the next chat screen. */
let left: string | undefined;
export const leaveRoom = (session: string) => { left = session; };
export function returnsToRoom(session: string | undefined) {
  const mine = !!left && left === session;
  left = undefined;
  return mine;
}
