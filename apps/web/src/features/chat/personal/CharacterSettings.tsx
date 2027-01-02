import type { ScreenProps } from '../../../platform';
import { Row, Source } from '../../settings/Section';

/** 設定画面の「キャラクター」欄。登録口は shell/persona.tsx の loadSettings。 */
export default function CharacterSettings(props: { screen: ScreenProps }) {
  return <Row label="会話キャラクター">
    <Source<{characters:unknown[]}> path="/api/characters/manage">{data=><span>{data.characters.length}件</span>}</Source>
    <button onClick={()=>props.screen.navigate('characters')}>キャラクター管理を開く</button>
  </Row>;
}
