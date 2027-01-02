const EVENT = "free-team-settings-open";
let pending = false;

/** Ask the language model section to open the Free Team dialog, even if it mounts later. */
export function requestFreeTeamDialog(): void {
  pending = true;
  window.dispatchEvent(new Event(EVENT));
}

/** Runs `open` for a pending request now and for every later one. */
export function onFreeTeamDialogRequest(open: () => void): () => void {
  const run = () => { if (pending) { pending = false; open(); } };
  run();
  window.addEventListener(EVENT, run);
  return () => window.removeEventListener(EVENT, run);
}
