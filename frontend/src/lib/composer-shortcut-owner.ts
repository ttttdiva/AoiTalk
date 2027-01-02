/**
 * Which mounted ChatComposer owns the window-level composer shortcuts.
 *
 * Several composers can be mounted at once (the main chat and the AoiDots
 * panel, which stays mounted with `inert` while closed). Only the visible
 * one may react: a scope counts as a candidate when it is registered,
 * connected, not inside an inert / aria-hidden ancestor and has layout
 * boxes. The candidate containing the focused element wins (a picker
 * Popover is a portal, so focus inside it is attributed to the composer
 * that opened it through `data-composer-scope-owner`); otherwise the
 * highest-priority candidate wins (AoiDots = 2 over chat = 1).
 */

type Scope = { id: number; root: HTMLElement; priority: number };

const scopes = new Set<Scope>();
let nextId = 1;

export function registerComposerScope(root: HTMLElement, priority: number): () => void {
  const scope: Scope = { id: nextId++, root, priority };
  root.dataset.composerScopeOwner = String(scope.id);
  scopes.add(scope);
  return () => {
    scopes.delete(scope);
    if (root.dataset.composerScopeOwner === String(scope.id)) {
      delete root.dataset.composerScopeOwner;
    }
  };
}

function isCandidate(scope: Scope): boolean {
  const root = scope.root;
  if (!root.isConnected) return false;
  if (root.closest("[inert]")) return false;
  if (root.closest('[aria-hidden="true"]')) return false;
  return true;
}

export function isComposerShortcutOwner(root: HTMLElement | null): boolean {
  if (!root) return false;
  let candidates = [...scopes].filter(isCandidate);
  // A composer with no layout boxes is hidden (display: none / collapsed).
  // Only apply that filter when at least one candidate does have boxes:
  // in no-layout environments (jsdom) every element reports zero boxes.
  const laidOut = candidates.filter(
    (scope) => typeof scope.root.getClientRects === "function" && scope.root.getClientRects().length > 0,
  );
  if (laidOut.length > 0) candidates = laidOut;
  const mine = candidates.find((scope) => scope.root === root);
  if (!mine) return false;
  const active = typeof document !== "undefined" ? document.activeElement : null;
  if (active instanceof HTMLElement) {
    // Focus inside this composer (or inside a portal it owns) wins outright.
    const ownerElement = active.closest<HTMLElement>("[data-composer-scope-owner]");
    const focusedScope =
      candidates.find((scope) => scope.root.contains(active)) ??
      (ownerElement ? candidates.find((scope) => String(scope.id) === ownerElement.dataset.composerScopeOwner) : undefined);
    if (focusedScope) return focusedScope === mine;
  }
  const best = candidates.reduce((top, scope) => (scope.priority > top.priority ? scope : top), candidates[0]);
  return best === mine;
}
