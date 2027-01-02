import { createSignal, onSettled, Show, untrack } from 'solid-js';
import { api, json } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { field } from './settingHistory';
import { createAutosave } from './autosave';
import { Row, Source } from './Section';

const names: Record<string, string> = { tinyasr: 'TinyASR', whisper: 'Whisper' };

export default function VoiceInput() {
  return (
    <Source<{ recognition_engine: string; recognition_engines: string[] }> path="/api/mobile-voice/capabilities" rows={1}>
      {(data, _refresh, patchSource) => {
        const [engine, setEngine] = createSignal(data.recognition_engine);
        let mounted = true;
        let latestSaved: { recognition_engine: string; recognition_engines: string[] } | undefined;
        onSettled(() => () => {
          mounted = false;
          if (latestSaved) patchSource(latestSaved);
        });
        const save = createAutosave(async () => {
          const value = engine();
          await api('/api/settings', json('PATCH', {
            key: 'speech_recognition.current_engine', value, persist: true,
          }));
          return { ...data, recognition_engine: value };
        }, {
          key: 'voice-input',
          fingerprint: () => engine(),
          initial: untrack(engine),
          onSaved: result => {
            latestSaved = result;
            if (!mounted) patchSource(result);
          },
        }, field('音声入力の認識', engine, setEngine, value => names[value] ?? value));
        const ready = () => data.recognition_engines.includes(engine());
        const choices = [...new Set([...data.recognition_engines, data.recognition_engine])];
        return (
          <Row label="音声入力の認識" setting="音声入力 認識 マイク TinyASR Whisper" save={save}
            error={ready() ? undefined : 'この認識方法はAoiTalkのPCに入っていません'}>
            <Show when={choices.length > 1} fallback={<strong>{names[engine()] ?? engine()}</strong>}>
              <ComboBox label="音声入力の認識" value={engine()}
                options={choices.map(value => ({ value, label: names[value] ?? value }))}
                change={next => { setEngine(next); save.change(true); }} />
            </Show>
          </Row>
        );
      }}
    </Source>
  );
}
