import type { PetMotion } from "./codex-pet";

export type PetEmotion = "love" | "happy" | "busy" | "annoyed" | "success" | "error" | "sleep" | "curious";
export type PetReaction = { emotion: PetEmotion; motion?: PetMotion };
export const PET_IDLE_NAP_MS = 5 * 60_000;
export const PET_PARTICLE_MS = 1250;
export function isPetWorking(motion: PetMotion) {
  return motion === "running" || motion === "waiting" || motion === "review";
}

/** Normalized coordinates work with every atlas size. No drag or button press is required. */
export function createHeadRub() {
  let previous: { x: number; time: number } | undefined;
  let direction = 0;
  let reversals = 0;
  let distance = 0;
  let lastReaction = -Infinity;
  function reset() { previous = undefined; direction = 0; reversals = 0; distance = 0; }
  return {
    reset,
    move(x: number, y: number, now: number) {
      if (x < .16 || x > .84 || y < .06 || y > .46) { reset(); return false; }
      if (!previous || now - previous.time > 420) { reset(); previous = { x, time: now }; return false; }
      const dx = x - previous.x;
      if (Math.abs(dx) < .045) return false;
      previous = { x, time: now };
      const nextDirection = Math.sign(dx);
      if (direction && direction !== nextDirection) reversals++;
      direction = nextDirection;
      distance += Math.abs(dx);
      if (reversals >= 1 && distance >= .28 && now - lastReaction >= 850) {
        lastReaction = now; reset(); return true;
      }
      return false;
    },
  };
}

/** Clicks have a short rolling annoyance window; gentle rubs never count as pokes. */
export function createPetPokes() {
  let taps: number[] = [];
  let wasWorking = false;
  let annoyedUntil = -Infinity;
  return (motion: PetMotion, now: number): PetReaction | null => {
    const working = isPetWorking(motion);
    if (working !== wasWorking) { taps = []; annoyedUntil = -Infinity; wasWorking = working; }
    if (now < annoyedUntil) return null;
    taps = taps.filter(at => now - at <= (working ? 2400 : 5000));
    taps.push(now);
    if (taps.length >= (working ? 3 : 5)) {
      taps = []; annoyedUntil = now + 2400;
      return working ? { emotion: "annoyed" } : { emotion: "annoyed", motion: "failed" };
    }
    return working ? { emotion: "busy" } : { emotion: "love", motion: "waving" };
  };
}

export function rubReaction(motion: PetMotion): PetReaction {
  return isPetWorking(motion) ? { emotion: "busy" } : { emotion: "happy", motion: "waving" };
}

export function ambientReaction(random: number): PetReaction {
  return random < .5 ? { emotion: "curious", motion: "waving" } : { emotion: "happy", motion: "jumping" };
}
