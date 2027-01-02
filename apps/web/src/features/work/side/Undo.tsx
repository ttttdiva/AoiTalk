import { createSignal, Show } from 'solid-js';
import { message, type ScreenProps } from '../../../platform';
import type { Made } from '../api';

export function Undo(props:{item:Made;screen:ScreenProps}) {
  const [result,setResult]=createSignal<Made>();
  const [busy,setBusy]=createSignal(false);
  const [error,setError]=createSignal('');
  const item=()=>result()??props.item;
  const undone=()=>item().undo_state==='undone';
  let pending=false;
  async function turn() {
    const work=props.screen.work;
    if (!work || pending) return;
    pending=true;
    setBusy(true);
    setError('');
    try {
      const id=item().id;
      setResult({...await (undone()?work.api.redo(id):work.api.undo(id))});
      await work.reload();
    } catch(reason) {setError(message(reason));}
    finally {pending=false;setBusy(false);}
  }
  return <>
    <Show when={item().can_undo || undone() || busy()}>
      <button disabled={!props.screen.online || busy() || item().undo_state==='undoing'} onClick={turn}>
        {busy()?'反映中…':undone()?'やり直す':'元に戻す'}
      </button>
    </Show>
    <Show when={error() || item().undo_error}>{reason=><span role="alert">{reason()}</span>}</Show>
  </>;
}
