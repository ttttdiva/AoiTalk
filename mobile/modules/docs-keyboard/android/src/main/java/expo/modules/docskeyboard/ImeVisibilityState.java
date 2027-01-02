package expo.modules.docskeyboard;

import java.util.HashSet;
import java.util.Set;

/** Separates target insets from actual IME animation frames. UI-thread only. */
public final class ImeVisibilityState {
  private final Set<Integer> prepared = new HashSet<>();
  private final Set<Integer> animations = new HashSet<>();
  private final Set<Integer> closedBoundary = new HashSet<>();
  private final Set<Integer> seenVisible = new HashSet<>();
  private Boolean published;

  public void prepare(int animation) { prepared.add(animation); }

  public void start(int animation) {
    prepared.remove(animation);
    animations.add(animation);
  }

  public boolean isPrepared(int animation) { return prepared.contains(animation); }

  public boolean isTracked(int animation) {
    return prepared.contains(animation) || animations.contains(animation);
  }

  /** Called after a draw traversal, never before the platform's onStart. */
  public boolean cancelPrepared(int animation) { return prepared.remove(animation); }

  public Boolean progress(int[] runningAnimations, boolean visible, int bottom) {
    // A canceled animation may have no onEnd on Android R. The next actual
    // progress frame supersedes its prepared/running bookkeeping.
    animations.clear();
    for (int animation : runningAnimations) {
      prepared.remove(animation);
      animations.add(animation);
    }
    seenVisible.retainAll(animations);
    closedBoundary.clear();
    // An opening animation's initial zero is not a completed close.
    if (visible || bottom > 0) seenVisible.addAll(animations);
    else closedBoundary.addAll(seenVisible);
    return publish(visible || bottom > 0);
  }

  public void end(int animation) {
    prepared.remove(animation);
    animations.remove(animation);
    closedBoundary.remove(animation);
    seenVisible.remove(animation);
  }

  public Boolean applied(boolean visible, int bottom) {
    // Actual hidden progress completed a close even if its onEnd was lost.
    // Only a FRESH apply may retire those IDs; polling root target insets while
    // a gesture is running must not override the last actual animation frame.
    animations.removeAll(closedBoundary);
    seenVisible.removeAll(closedBoundary);
    closedBoundary.clear();
    return settled(visible, bottom);
  }

  public Boolean settled(boolean visible, int bottom) {
    if (!prepared.isEmpty() || !animations.isEmpty()) return null;
    return publish(visible || bottom > 0);
  }

  public void detach() {
    animations.clear();
    prepared.clear();
    closedBoundary.clear();
    seenVisible.clear();
    published = null;
  }

  private Boolean publish(boolean visible) {
    if (published != null && published == visible) return null;
    published = visible;
    return visible;
  }
}
