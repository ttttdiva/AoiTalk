import { createMemo, createSignal } from 'solid-js';

export function remainingLabel(seconds: number) {
  if (seconds < 60) return `残り約 ${Math.max(1, Math.ceil(seconds))} 秒`;
  if (seconds < 3600) return `残り約 ${Math.ceil(seconds / 60)} 分`;
  return `残り約 ${(seconds / 3600).toFixed(1)} 時間`;
}

// Speed is measured from bytes the transfer actually confirmed (chunk
// replies and upload progress for uploads, received body bytes for
// downloads), never simulated.
export function createSpeedMeter(transferred: () => number, running: () => boolean) {
  const [speed, setSpeed] = createSignal(0);
  const [history, setHistory] = createSignal<number[]>([]);
  let samples: { at: number; bytes: number }[] = [];
  const sparkPoints = createMemo(() => {
    const values = history();
    if (values.length < 2) return '0,24 96,24';
    const peak = Math.max(...values, 1);
    return values.map((value, index) =>
      `${(index / (values.length - 1) * 96).toFixed(1)},${(25 - value / peak * 22).toFixed(1)}`).join(' ');
  });

  function reset() {
    samples = [{ at: performance.now(), bytes: transferred() }];
    setSpeed(0);
    setHistory([]);
  }

  function tick() {
    if (!running()) return;
    const now = performance.now();
    samples.push({ at: now, bytes: transferred() });
    while (samples.length > 2 && now - samples[0]!.at > 6000) samples.shift();
    const first = samples[0]!;
    const elapsed = (now - first.at) / 1000;
    if (elapsed < 0.4) return;
    const measured = Math.max(0, (transferred() - first.bytes) / elapsed);
    setSpeed(previous => previous ? previous * 0.55 + measured * 0.45 : measured);
    setHistory(previous => [...previous.slice(-47), measured]);
  }

  return { speed, sparkPoints, reset, tick };
}
