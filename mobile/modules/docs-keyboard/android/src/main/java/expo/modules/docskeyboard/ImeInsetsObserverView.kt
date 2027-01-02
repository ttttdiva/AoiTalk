package expo.modules.docskeyboard

import android.content.Context
import android.os.Build
import android.view.View
import android.view.ViewTreeObserver
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsAnimationCompat
import androidx.core.view.WindowInsetsCompat
import expo.modules.kotlin.AppContext
import expo.modules.kotlin.viewevent.EventDispatcher
import expo.modules.kotlin.views.ExpoView

/** Observes only its own view; never replaces the provider/decor insets listeners. */
class ImeInsetsObserverView(context: Context, appContext: AppContext) : ExpoView(context, appContext),
  ViewTreeObserver.OnPreDrawListener {
  val onImeVisibilityChange by EventDispatcher()
  private val state = ImeVisibilityState()
  private val animations = mutableMapOf<WindowInsetsAnimationCompat, Int>()
  private var nextAnimation = 0
  private var sequence = 0L
  private var observer: ViewTreeObserver? = null
  private var observationGeneration = 0
  private var settlePosted: Runnable? = null

  private val callback = object : WindowInsetsAnimationCompat.Callback(
    WindowInsetsAnimationCompat.Callback.DISPATCH_MODE_CONTINUE_ON_SUBTREE) {
    override fun onPrepare(animation: WindowInsetsAnimationCompat) {
      if (active() && animation.typeMask and WindowInsetsCompat.Type.ime() != 0) {
        state.prepare(id(animation))
      }
    }

    override fun onStart(animation: WindowInsetsAnimationCompat,
      bounds: WindowInsetsAnimationCompat.BoundsCompat): WindowInsetsAnimationCompat.BoundsCompat {
      if (active() && animation.typeMask and WindowInsetsCompat.Type.ime() != 0) {
        state.start(id(animation))
      }
      return bounds
    }

    override fun onProgress(insets: WindowInsetsCompat,
      runningAnimations: MutableList<WindowInsetsAnimationCompat>): WindowInsetsCompat {
      if (!active()) return insets
      val running = runningAnimations.filter { it.typeMask and WindowInsetsCompat.Type.ime() != 0 }
      val runningIds = running.map { id(it) }.toIntArray()
      animations.entries.removeAll { !state.isPrepared(it.value) && it.key !in running }
      // isVisible/root insets can already describe the hidden TARGET while the
      // keyboard is still closing. A positive actual bottom keeps avoidance on;
      // visible=true also preserves floating keyboards with a zero bottom inset.
      emit(state.progress(runningIds, insets.isVisible(WindowInsetsCompat.Type.ime()),
        insets.getInsets(WindowInsetsCompat.Type.ime()).bottom))
      return insets
    }

    override fun onEnd(animation: WindowInsetsAnimationCompat) {
      animations.remove(animation)?.let { state.end(it) }
      sampleRootInsets()
    }
  }

  override fun onAttachedToWindow() {
    super.onAttachedToWindow()
    // Before API30 IME insets under adjustNothing are inferred, not authoritative.
    // Keep the existing controller avoidance on those Android versions.
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return
    observationGeneration++
    isFocusable = false
    isClickable = false
    ViewCompat.setWindowInsetsAnimationCallback(this, callback)
    ViewCompat.setOnApplyWindowInsetsListener(this) { _, insets ->
      if (active()) {
        val visible = state.applied(insets.isVisible(WindowInsetsCompat.Type.ime()),
          insets.getInsets(WindowInsetsCompat.Type.ime()).bottom)
        animations.entries.removeAll { !state.isTracked(it.value) }
        emit(visible)
      }
      insets
    }
    observer = viewTreeObserver.also { it.addOnPreDrawListener(this) }
    ViewCompat.requestApplyInsets(this)
  }

  override fun onDetachedFromWindow() {
    resetObservation()
    observer?.takeIf { it.isAlive }?.removeOnPreDrawListener(this)
    observer = null
    ViewCompat.setOnApplyWindowInsetsListener(this, null)
    ViewCompat.setWindowInsetsAnimationCallback(this, null)
    super.onDetachedFromWindow()
  }

  override fun onWindowFocusChanged(hasWindowFocus: Boolean) {
    super.onWindowFocusChanged(hasWindowFocus)
    // These callbacks may run during View construction, before fields/listeners.
    if (observer == null) return
    if (!hasWindowFocus) resetObservation() else ViewCompat.requestApplyInsets(this)
  }

  override fun onWindowVisibilityChanged(visibility: Int) {
    super.onWindowVisibilityChanged(visibility)
    if (observer == null) return
    if (visibility != View.VISIBLE) resetObservation() else ViewCompat.requestApplyInsets(this)
  }

  override fun onPreDraw(): Boolean {
    if (!active()) return true
    sampleRootInsets()
    settlePreparedAfterTraversal()
    return true
  }

  private fun settlePreparedAfterTraversal() {
    if (settlePosted != null) return
    val prepared = animations.filterValues { state.isPrepared(it) }
    if (prepared.isEmpty()) return
    val generation = observationGeneration
    val settle = Runnable {
      settlePosted = null
      if (!active() || generation != observationGeneration) return@Runnable
      // Android R can cancel between prepare and start without onEnd. Posting
      // from pre-draw avoids racing the platform's own pre-draw start listener.
      for ((animation, id) in prepared) {
        if (state.cancelPrepared(id)) animations.remove(animation)
      }
      sampleRootInsets()
    }
    settlePosted = settle
    if (!post(settle)) settlePosted = null
  }

  private fun id(animation: WindowInsetsAnimationCompat) =
    animations.getOrPut(animation) { ++nextAnimation }

  private fun sampleRootInsets() {
    if (!active()) return
    ViewCompat.getRootWindowInsets(this)?.let { sampleSettled(it) }
  }

  private fun sampleSettled(insets: WindowInsetsCompat) {
    emit(state.settled(insets.isVisible(WindowInsetsCompat.Type.ime()),
      insets.getInsets(WindowInsetsCompat.Type.ime()).bottom))
  }

  private fun emit(visible: Boolean?) {
    if (visible == null) return
    onImeVisibilityChange(mapOf("visible" to visible, "sequence" to ++sequence))
  }

  private fun active() = isAttachedToWindow && windowVisibility == View.VISIBLE && hasWindowFocus()

  private fun resetObservation() {
    observationGeneration++
    settlePosted?.let { removeCallbacks(it) }
    settlePosted = null
    animations.clear()
    state.detach()
  }
}
