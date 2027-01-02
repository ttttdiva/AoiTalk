import { SingleDateField } from '../../DateField';
import { showModal } from '../../shell/layers';
import { createSignal, untrack, onSettled, Show } from 'solid-js';
import { api, ApiError, message, type ScreenProps } from '../../platform';
import { idPart } from './api';
import s from './docs.module.css';

function participants(input:string) {
  const text = input.trim();
  if (!text) return [];
  if (text.startsWith('[')) {
    try {
      const names:unknown = JSON.parse(text);
      if (Array.isArray(names) && names.every(item => typeof item === 'string'))
        return names.map(name => name.trim()).filter(Boolean);
    } catch { /* Plain text also accepts lines and commas. */ }
  }
  return text.split(/[\n,]/).map(name => name.trim()).filter(Boolean);
}

export function meetingFiles(files:FileList | undefined) {
  return Array.from(files ?? []).filter(file => /\.(md|txt)$/i.test(file.name.trim()));
}

export function MeetingImport(props:{screen:ScreenProps;initial:File|null;close:()=>void | boolean;done:(id:string,duplicate:boolean)=>void}) {
  let dialog!:HTMLDialogElement;
  const [file,setFile] = createSignal(() => props.initial);
  const [error,setError] = createSignal('');
  const [busy,setBusy] = createSignal(false);
  const controller = new AbortController();
  let changed = false;
  let sending = false;
  function allowClose() {
    if (sending || (changed && !window.confirm('議事録の取り込みを中止しますか？'))) return false;
    return true;
  }
  const routed = () => props.screen.route.section==='meeting';
  function close() {
    if (!routed() && !allowClose()) return false;
    return props.close() !== false;
  }
  onSettled(() => {
    showModal(dialog);
    const release = props.screen.registerGuard(untrack(routed) ? allowClose : close);
    const warn = (event:BeforeUnloadEvent) => {if (changed || sending) event.preventDefault();};
    window.addEventListener('beforeunload',warn);
    return () => {
      release();
      controller.abort();
      window.removeEventListener('beforeunload',warn);
      dialog.close();
    };
  });
  function choose(files: FileList | undefined) {
    if (sending) return;
    const accepted = meetingFiles(files);
    setFile(accepted.length === 1 ? accepted[0]! : null);
    setError(accepted.length === 1 ? '' : 'UTF-8の.mdまたは.txtを1ファイルずつ選択してください。');
  }
  async function submit(form:HTMLFormElement) {
    const source = file();
    if (!source || sending || !props.screen.online) return;
    if (!source.size) {setError('空のファイルは取り込めません。'); return;}
    const data = new FormData(form);
    const people = participants(String(data.get('participants') || ''));
    if (people.length > 100 || people.some(name => Array.from(name).length > 160)) {
      setError('参加者は100人まで、1人160文字以内で入力してください。');
      return;
    }
    const body = new FormData();
    body.set('file',source,source.name);
    body.set('role',data.get('role') === 'memo' ? 'memo' : 'minutes');
    const title = String(data.get('title') || '').trim();
    if (title) body.set('title',title);
    const date = String(data.get('date') || '');
    if (date) body.set('meeting_date',date);
    if (people.length) body.set('participants',JSON.stringify(people));
    setError('');
    sending = true;
    setBusy(true);
    try {
      const result = await api<{action:string;node_id:string;node?:{id:string}}>('/api/docs/meeting-import',
        {method:'POST',body,signal:controller.signal});
      if (!result?.node_id || !['create','duplicate_skip'].includes(result.action) ||
          (result.node && result.node.id !== result.node_id))
        throw new ApiError(502,'取り込み先を確認できません。');
      const id = idPart(result.node_id);
      if (controller.signal.aborted) return;
      changed = false;
      sending = false;
      props.done(id,result.action === 'duplicate_skip');
    } catch (reason) {
      if (!controller.signal.aborted) setError(message(reason));
    } finally { sending = false; if (!controller.signal.aborted) setBusy(false); }
  }
  return <dialog class={s.dialog} ref={dialog} aria-label="議事録の取り込み"
    onCancel={event => {event.preventDefault();close();}}
    onDragOver={event => {event.stopPropagation();event.preventDefault();}}
    onDrop={event => {event.stopPropagation();event.preventDefault();choose(event.dataTransfer?.files);}}>
    <header class={s.dialogHeader}>
      <h2>議事録の取り込み</h2>
      <button disabled={busy()} onClick={() => close()}>閉じる</button>
    </header>
    <form class={s.form} onInput={() => {changed=true;}} onSubmit={event => {event.preventDefault();void submit(event.currentTarget);}}>
      <fieldset class={s.inputs} disabled={busy()}>
        <label>議事録ファイル
          <input type="file" accept=".md,.txt" onChange={event => choose(event.currentTarget.files ?? undefined)}/>
        </label>
        <Show when={file()}>{selected => <small>{selected().name}</small>}</Show>
        <label>種類<select name="role"><option value="minutes">議事録</option><option value="memo">議事メモ</option></select></label>
        <label>タイトル（任意）<input name="title" maxlength={240}/></label>
        <label>会議日（任意）<SingleDateField label="会議日（任意）" name="date" disabled={busy()} /></label>
        <label>参加者（任意）<textarea name="participants" rows={3}/></label>
      </fieldset>
      <Show when={error()}><p role="alert">{error()}</p></Show>
      <button class="primary" disabled={busy() || !file() || !props.screen.online}>{busy() ? '取り込み中…' : '取り込む'}</button>
    </form>
  </dialog>;
}
