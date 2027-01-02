"use client";

import type { ExecutorBadge, ExecutorState, ExecutorStateKey } from "./agent-map-model";

/** The shape carries the state on its own so colour is never the only signal. */
export function StateIcon({ state }: { state: ExecutorStateKey }) {
  switch (state) {
    case "off": return <svg viewBox="0 0 10 10" aria-hidden="true"><circle cx="5" cy="5" r="3.6" fill="none" stroke="currentColor" strokeWidth="1.4" /></svg>;
    case "notcfg": return <svg viewBox="0 0 10 10" aria-hidden="true"><circle cx="5" cy="5" r="3.6" fill="none" stroke="currentColor" strokeWidth="1.4" strokeDasharray="2 1.6" /></svg>;
    case "unknown": return <svg viewBox="0 0 10 10" aria-hidden="true"><circle cx="5" cy="5" r="3.6" fill="none" stroke="currentColor" strokeWidth="1.2" /><circle cx="5" cy="5" r="1.2" fill="currentColor" /></svg>;
    case "exhausted": return <svg viewBox="0 0 10 10" aria-hidden="true"><circle cx="5" cy="5" r="3.8" fill="none" stroke="currentColor" strokeWidth="1.2" /><path d="M5 1.2A3.8 3.8 0 0 1 5 8.8Z" fill="currentColor" /></svg>;
    case "signin": return <svg viewBox="0 0 10 10" aria-hidden="true"><path d="M5 1L9.3 8.8H0.7Z" fill="currentColor" /></svg>;
    case "down": return <svg viewBox="0 0 10 10" aria-hidden="true"><rect x="1" y="1" width="8" height="8" rx="1.5" fill="currentColor" /><path d="M3.2 3.2L6.8 6.8M6.8 3.2L3.2 6.8" stroke="var(--map-node)" strokeWidth="1.3" /></svg>;
    case "checking": return <svg viewBox="0 0 10 10" aria-hidden="true" className="am-spin"><path d="M5 1.2A3.8 3.8 0 1 1 1.2 5" fill="none" stroke="currentColor" strokeWidth="1.4" /></svg>;
    default: return <svg viewBox="0 0 10 10" aria-hidden="true"><circle cx="5" cy="5" r="4" fill="currentColor" /></svg>;
  }
}

/** Pill with shape + short word. `bare` keeps only the coloured shape (word stays for screen readers). */
export function StatePill({ state, bare = false, word }: { state: { key: ExecutorStateKey; tone: ExecutorState["tone"] | "active"; word: string }; bare?: boolean; word?: string }) {
  return <span className={`st ${state.tone}${bare ? " bare" : ""}`} title={word ?? state.word}>
    <StateIcon state={state.key} />
    <span className={bare ? "sr-only" : undefined}>{word ?? state.word}</span>
  </span>;
}

export function BadgeChip({ badge }: { badge: Pick<ExecutorBadge, "tone" | "word"> }) {
  return <span className={`badge ${badge.tone}`}>{badge.word}</span>;
}

/** Weekly use: solid when measured, striped when estimated, dashed empty when unknown. */
export function Gauge({ percent, estimated, width, label }: { percent: number | null | undefined; estimated?: boolean; width?: number; label?: string }) {
  if (percent == null) return <span className="gauge unknown" role="img" aria-label={label ?? "残量は未取得"} style={width ? { width } : undefined} />;
  const value = Math.round(percent);
  return <span className={`gauge${estimated ? " est" : ""}${value >= 100 ? " full" : ""}`} role="img" aria-label={label ?? `今週 残 ${Math.max(0, 100 - value)}%（${estimated ? "見積り" : "実測"}）`} style={width ? { width } : undefined}>
    <i style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
  </span>;
}
