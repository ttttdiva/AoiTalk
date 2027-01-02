package expo.modules.docskeyboard;

/** A candidate exists only for the tap that started an unfocused row. */
public final class OutlineDoubleTap {
  private final long epoch, generation, seedTime;
  private final float seedX, seedY;
  private long downTime = -1, eventCount;
  private float downX, downY;
  private boolean valid = true;
  public static float rootCoordinate(int viewWindow, float local, int rootWindow, float density) {
    return (viewWindow + local - rootWindow) / density;
  }
  public OutlineDoubleTap(long epoch, long generation, long seedTime, float x, float y) {
    this.epoch = epoch; this.generation = generation; this.seedTime = seedTime; seedX = x; seedY = y;
  }
  private boolean eligible(long now, long e, long g, boolean safe) {
    return valid && safe && e == epoch && g == generation && now >= seedTime && now - seedTime <= 350;
  }
  private static boolean near(float x, float y, float a, float b) {
    return Math.abs(x - a) <= 24 && Math.abs(y - b) <= 24;
  }
  public void down(long now, long time, long e, long g, long count, float x, float y, boolean safe) {
    if (!eligible(now, e, g, safe) || !near(x, y, seedX, seedY)) { valid = false; return; }
    downTime = time; downX = x; downY = y; eventCount = count;
  }
  public void move(long now, long e, long g, float x, float y, boolean safe) {
    if (downTime < 0 || !eligible(now, e, g, safe) || !near(x, y, downX, downY)) valid = false;
  }
  public boolean up(long now, long time, long e, long g, long count, float x, float y, boolean safe) {
    boolean result = eligible(now, e, g, safe) && downTime >= 0 && time >= downTime && time - downTime <= 200
      && near(x, y, downX, downY) && count == eventCount;
    valid = false;
    return result;
  }
}
