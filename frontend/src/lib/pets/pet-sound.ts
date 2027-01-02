import type { PetEmotion } from "./pet-interactions";

const tones: Partial<Record<PetEmotion, number[]>> = {
  love: [880, 1175], happy: [1047, 1319], success: [523, 659, 784],
  annoyed: [440, 330], busy: [440], error: [392, 294],
};

/** Audio is created only on an explicit click; background events cannot autoplay. */
export function createPetSound() {
  let context: AudioContext | undefined;
  let lastPlayed = -Infinity;
  return {
    async unlock() {
      try {
        const Audio = window.AudioContext;
        if (!Audio) return;
        context ??= new Audio();
        if (context.state === "suspended") await context.resume();
      } catch { /* Audio is optional. */ }
    },
    play(emotion: PetEmotion) {
      const notes = tones[emotion];
      if (!context || context.state !== "running" || !notes || document.hidden) return;
      const now = context.currentTime;
      if (now - lastPlayed < .22) return;
      lastPlayed = now;
      for (const [i, hz] of notes.entries()) {
        const oscillator = context.createOscillator();
        const gain = context.createGain();
        const start = now + i * .09;
        oscillator.type = "sine";
        oscillator.frequency.value = hz;
        gain.gain.setValueAtTime(.0001, start);
        gain.gain.exponentialRampToValueAtTime(.025, start + .012);
        gain.gain.exponentialRampToValueAtTime(.0001, start + .18);
        oscillator.connect(gain); gain.connect(context.destination);
        oscillator.onended = () => { oscillator.disconnect(); gain.disconnect(); };
        oscillator.start(start); oscillator.stop(start + .19);
      }
    },
    close() {
      const previous = context; context = undefined; lastPlayed = -Infinity;
      if (previous && previous.state !== "closed") void previous.close().catch(() => {});
    },
  };
}
