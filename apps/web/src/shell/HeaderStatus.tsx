import { createEffect, createSignal, For, onSettled, Show } from 'solid-js';
import { Icon } from '../Icon';
import { api, ApiError, json, message, type Capabilities } from '../platform';
import { showDropdown } from './layers';
import './HeaderStatus.css';

type Voice = {ready:boolean; recording:boolean; rms:number};
// The server reports 16-bit PCM RMS. Map -60 dBFS to 0 and full scale to 1.
function voiceLevel(rms:number) {
  return Number.isFinite(rms) && rms>0 ? Math.max(0,Math.min(1,1+Math.log10(rms/32768)/3)) : 0;
}

type Runtime = {
  features: Record<string, boolean>;
  application_features: Record<string, boolean>;
  // edition:personal begin voice
  discord_bot_service?: {state?:string};
  // edition:personal end voice
  status?: string;
  restart_required?: boolean;
};
const endpoint = '/api/runtime/features';
const controls = [
  { label:'ローカルマイク', caption:'マイク', icon:'mic' as const, capability:'voice_input', keys:['local_mic'] },
  { label:'読み上げ（TTS）', caption:'読み上げ', icon:'volume' as const, capability:'tts_output', keys:['tts'] },
  // edition:personal begin voice
  { label:'Discord Bot・VC', caption:'Discord', icon:'headset' as const, capability:'discord_bot', keys:['discord_bot','discord_text','discord_vc_input','discord_vc_output'] },
  // edition:personal end voice
];
const botStates:Record<string,string> = {
  starting:'起動中', running:'稼働中', stopping:'終了中', failed:'起動失敗',
};

export function HeaderStatus(props:{online:boolean; admin:boolean; capabilities:Capabilities; onRestart?:()=>void;
  anchor:HTMLElement; open:boolean; close:()=>void; connection:(up:boolean)=>void}) {
  let panel!:HTMLDialogElement;
  const open = () => props.open;
  const [health,setHealth] = createSignal<'pending'|'up'|'down'>('pending');
  const [runtime,setRuntime] = createSignal<Runtime | null>(null);
  const [busy,setBusy] = createSignal(false);
  const [error,setError] = createSignal('');
  const [notice,setNotice] = createSignal('');
  const [localNotice,setLocalNotice] = createSignal('');
  const [localError,setLocalError] = createSignal('');
  const available = () => props.capabilities.profile === 'personal';
  const label = () => ({pending:'確認中',up:'正常',down:'応答なし・異常'})[health()];
  const enabled = (keys:string[]) => keys.every(key=>runtime()?.features[key] === true);
  const visible = () => controls.filter(row=>props.capabilities.features[row.capability] === true);
  const writable = (row:typeof controls[number]) => {
    const data = runtime();
    return props.admin && health()==='up' && !busy() && data?.application_features?.[row.capability] === true &&
      row.keys.every(key=>typeof data.features[key] === 'boolean');
  };

  const [voice,setVoice] = createSignal<Voice>();
  createEffect(()=>open() && props.online && available() && props.capabilities.features.voice_input &&
    health()==='up' && !busy(), watch=>{
    setVoice(undefined);
    if (!watch) return;
    const controller = new AbortController();
    const {signal} = controller;
    let timer:number | undefined;
    async function sample() {
      if (!document.hidden) {
        const data = await api<Voice>('/api/voice_status',{signal,timeoutMs:3000}).catch(()=>undefined);
        if (signal.aborted) return;
        setVoice(data);
      }
      timer = window.setTimeout(sample,enabled(['local_mic']) ? 1500 : 10000);
    }
    void sample();
    return ()=>{controller.abort();clearTimeout(timer);};
  });

  let revision = 0;
  async function refresh(signal:AbortSignal) {
    const request = revision;
    try {
      const data = await api<Runtime>(endpoint,{signal,timeoutMs:5000});
      if (!signal.aborted && request===revision) {
        setRuntime(data);
        setError('');
      }
    } catch (reason) {
      if (!signal.aborted && request===revision) {
        setRuntime(null);
        setError(message(reason));
      }
    }
  }

  createEffect(()=>[props.online,open()] as const, ([online,expanded])=>{
    if (!online) {setHealth('down');setRuntime(null);return;}
    const controller = new AbortController();
    const {signal} = controller;
    let timer:number | undefined;
    let checking = false;
    async function check() {
      clearTimeout(timer);
      if (document.hidden || signal.aborted || checking) return;
      checking = true;
      const ok = await api<{status:string}>('/api/health',{timeoutMs:4000,signal})
        .then(data=>data?.status==='ok',()=>false);
      if (signal.aborted) return;
      setHealth(ok?'up':'down');
      props.connection(ok);
      if (!ok) setRuntime(null);
      else if (expanded && available() && !busy()) await refresh(signal);
      checking = false;
      if (!signal.aborted) timer = window.setTimeout(check,10000);
    }
    document.addEventListener('visibilitychange',check,{signal});
    void check();
    return ()=>{controller.abort();clearTimeout(timer);};
  });

  async function toggle(row:typeof controls[number]) {
    if (!writable(row)) return;
    const next = !enabled(row.keys);
    const features = Object.fromEntries(row.keys.map(key=>[key,next]));
    // edition:personal begin voice
    // The old Discord shortcut enables speech for VC and preserves local playback.
    if (row.capability==='discord_bot' && runtime()?.application_features.tts_output)
      features.tts = next || runtime()?.features.local_speaker === true;
    // edition:personal end voice
    revision++;
    setBusy(true);
    setNotice('');
    setError('');
    try {
      const body = row.keys.length===1 ? {feature:row.keys[0],enabled:next} : {features};
      const data = await api<Runtime>(endpoint,json('PATCH',body));
      if (data.status!=='updated' || row.keys.some(key=>data.features[key]!==next))
        throw new ApiError(502,'設定の変更を確認できません。');
      setRuntime(data);
      if (data.restart_required) setNotice('再起動待ち');
    } catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }

  async function stopLocal() {
    if (!props.admin || busy() || health()!=='up') return;
    // One click: the stop targets only AoiTalk-owned runtimes, so no extra
    // confirmation dialog is needed.
    setBusy(true);
    setLocalNotice('');
    setLocalError('');
    try {
      const result = await api<{stopped:number;already_stopped:boolean;configured:boolean;configured_model?:string;
        runtimes?:{runtime:string;model:string}[];busy?:{runtime:string;model:string}[]}>(
        '/api/llm/local-runtime/stop',json('POST',{confirm:true}));
      const names = (result.runtimes ?? []).map(row=>row.model).filter(Boolean);
      const busyNames = (result.busy ?? []).map(row=>row.model).filter(Boolean);
      if (busyNames.length) {
        // A generation is still holding the runtime: neither stopped nor absent.
        setLocalError('生成中のため停止できませんでした（' + busyNames.join('、') + '）。生成終了後に再度お試しください。');
        return;
      }
      let text = result.already_stopped
        ? '起動中のローカルLLMはありませんでした。'
        : 'ローカルLLMを停止しました' + (names.length ? '（' + names.join('、') + '）' : '') + '。';
      if (result.configured)
        text += ' メインモデル　' + (result.configured_model || 'ローカル');
      setLocalNotice(text);
    } catch (reason) { setLocalError(message(reason)); }
    finally { setBusy(false); }
  }

  createEffect(open, expanded=>{
    if (!expanded) {setRuntime(null);setError('');setNotice('');setLocalNotice('');setLocalError('');return;}
    const close = showDropdown(panel,props.anchor,'right');
    onSettled(()=>{if(panel.open) panel.focus({preventScroll:true});});
    return close;
  });
  return (
    <dialog ref={panel} class="header-status-panel" aria-label="サーバーの状態"
      onCancel={e=>{e.preventDefault();props.close();}}
      onFocusOut={e=>{if(e.relatedTarget instanceof Node && !panel.contains(e.relatedTarget) && e.relatedTarget!==props.anchor)props.close();}}>
      <div class="server-heading">
        <strong>サーバー</strong>
        <span role="status" data-health={health()}><Icon name={health()==='up'?'check':health()==='down'?'close':'time'}/>{label()}</span>
      </div>
      <Show when={available() && visible().length>0 && health()==='up'}>
        <strong>{props.admin ? '全ユーザー共通の設定' : '全ユーザー共通の設定（閲覧のみ）'}</strong>
        <div class="server-controls">
          <For each={visible()}>{row=>{
            const known = () => row.keys.every(key=>typeof runtime()?.features[key]==='boolean');
            return <button type="button" class="server-control" aria-label={row.label} disabled={!writable(row)}
              aria-pressed={known() ? enabled(row.keys) ? 'true' : 'false' : undefined}
              title={row.label} onClick={()=>void toggle(row)}>
              <Icon name={row.icon}/>
              <span>{row.caption}</span>
              <small>{known() ? enabled(row.keys) ? 'ON' : 'OFF' : '未確認'}</small>
            </button>;
          }}</For>
        </div>
        <Show when={voice()}>{state=>
          <Show when={state().ready || state().recording}>
            <div class="header-voice">
              {state().recording?'録音中':'待機中'}
              <span class="server-level" role="meter" aria-label="マイク入力レベル"
                aria-valuemin="0" aria-valuemax="1" aria-valuenow={voiceLevel(state().rms)}>
                <span style={{width:voiceLevel(state().rms)*100+'%'}}/>
              </span>
            </div>
          </Show>}
        </Show>
        {/* edition:personal begin voice */}
        <Show when={props.capabilities.features.discord_bot && botStates[runtime()?.discord_bot_service?.state ?? '']}>
          {state=><p role="status">Discord Bot・VC　{state()}</p>}
        </Show>
        {/* edition:personal end voice */}
        <Show when={notice()}><p role="status">{notice()}</p></Show>
        <Show when={error()}><p role="alert">{error()}</p></Show>
      </Show>
      <Show when={open() && props.admin}>
        <section class="server-actions" aria-label="サーバー管理">
          <Show when={props.onRestart}>
            <button type="button" class="server-restart" aria-keyshortcuts="Alt+Shift+R"
              onClick={()=>{props.close();props.onRestart?.();}}><Icon name="power"/>サーバーを再起動
              <kbd aria-hidden="true">Alt ⇧ R</kbd>
            </button>
          </Show>
          <button type="button" class="server-stop-local" disabled={!props.online || busy() || health()!=='up'}
            onClick={()=>void stopLocal()}><Icon name="power"/>{busy() ? 'ローカルLLMを停止中…' : 'ローカルLLMを停止'}
          </button>
          <Show when={localNotice()}><p role="status">{localNotice()}</p></Show>
          <Show when={localError()}><p role="alert">{localError()}</p></Show>
        </section>
      </Show>
    </dialog>
  );
}
