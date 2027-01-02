"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { PetMotion, PetPreferences } from "@/lib/pets/codex-pet";
import { ambientReaction, createPetPokes, isPetWorking, PET_IDLE_NAP_MS, PET_PARTICLE_MS, rubReaction, type PetReaction } from "@/lib/pets/pet-interactions";
import { createPetSound } from "@/lib/pets/pet-sound";

export function usePetReactions(activity: PetMotion, baseMotion: PetMotion, preferences: PetPreferences, reduced: boolean, dragging: boolean) {
  const [reaction, setReaction] = useState<(PetReaction & { id: number }) | null>(null);
  const [sleeping, setSleeping] = useState(false);
  const [interaction, setInteraction] = useState(0);
  const sequence = useRef(0);
  const lastActivity = useRef(0);
  const timeout = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const pokes = useRef(createPetPokes());
  const sound = useRef(createPetSound());
  const previousActivity = useRef(activity);
  const activityRef = useRef(activity);

  const emit = useCallback((next: PetReaction, withSound = false) => {
    if (document.hidden) return;
    clearTimeout(timeout.current);
    setReaction({ ...next, id: ++sequence.current });
    if (withSound && preferences.sound) sound.current.play(next.emotion);
    timeout.current = setTimeout(() => setReaction(null), next.emotion === "annoyed" ? 2300 : PET_PARTICLE_MS);
  }, [preferences.sound]);

  const wake = useCallback(() => {
    lastActivity.current = Date.now();
    setSleeping(false);
    setInteraction(n => n + 1);
  }, []);

  useEffect(() => {
    const audio = sound.current;
    return () => { clearTimeout(timeout.current); audio.close(); };
  }, []);
  useEffect(() => { if (!preferences.sound) sound.current.close(); }, [preferences.sound]);

  useEffect(() => {
    activityRef.current = activity;
    if (previousActivity.current === activity) return;
    previousActivity.current = activity;
    lastActivity.current = Date.now();
    // Terminal chat events replace any old interaction, never obscure working poses.
    const timer = setTimeout(() => {
      setSleeping(false);
      setReaction(null);
      if (activity === "waving") emit({ emotion: "success" }, true);
      if (activity === "failed") emit({ emotion: "error" }, true);
    }, 0);
    return () => clearTimeout(timer);
  }, [activity, emit]);

  useEffect(() => {
    if (!preferences.ambient || reduced || baseMotion !== "idle" || dragging) return;
    if (!lastActivity.current) lastActivity.current = Date.now();
    let timer: ReturnType<typeof setTimeout>;
    const schedule = () => {
      if (document.hidden) return;
      const remaining = PET_IDLE_NAP_MS - (Date.now() - lastActivity.current);
      timer = setTimeout(() => {
        if (document.hidden || isPetWorking(activityRef.current)) return;
        if (Date.now() - lastActivity.current >= PET_IDLE_NAP_MS) {
          setSleeping(true);
          return;
        }
        emit(ambientReaction(Math.random()));
        schedule();
      }, Math.max(0, Math.min(remaining, 18_000 + Math.random() * 22_000)));
    };
    const visibility = () => { clearTimeout(timer); if (!document.hidden) schedule(); };
    schedule();
    document.addEventListener("visibilitychange", visibility);
    return () => { clearTimeout(timer); document.removeEventListener("visibilitychange", visibility); };
  }, [preferences.ambient, reduced, baseMotion, dragging, interaction, emit]);

  const click = () => {
    const next = pokes.current(baseMotion, Date.now());
    wake();
    if (!next) return;
    emit(next);
    if (preferences.sound) {
      const audio = sound.current;
      const id = sequence.current;
      void audio.unlock().then(() => { if (id === sequence.current) audio.play(next.emotion); });
    }
  };
  const rub = () => { wake(); emit(rubReaction(baseMotion), true); };
  const idleSleep = sleeping && preferences.ambient && !reduced && baseMotion === "idle" && !dragging;
  const active = dragging ? null : reaction;
  return { reaction: active, sleeping: idleSleep, click, rub, wake,
    motion: !dragging && baseMotion === "idle" ? active?.motion ?? (idleSleep ? "idle" : undefined) : undefined };
}
