import { PanelSplit } from '../../shell/PanelSplit';
import style from './chat.module.css';

/** Separator on the left edge of the conversation detail rail (context / memory). */
export function RailHandle() {
  return <PanelSplit class={style.railHandle} storageKey="aoitalk:context-rail-width" label="会話の詳細欄の幅"
    variable="--panel-width" edge="start" min={240} max={800} initial={300}
    reserve={available => Math.min(360, available / 2)} />;
}
