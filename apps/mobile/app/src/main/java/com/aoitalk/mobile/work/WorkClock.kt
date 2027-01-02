package com.aoitalk.mobile.work

import androidx.compose.runtime.*
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.aoitalk.mobile.chat.motionAllowed
import com.aoitalk.mobile.chat.timeOf
import java.time.Duration
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import kotlinx.coroutines.delay

internal val LocalWorkNow = compositionLocalOf { ZonedDateTime.now() }
internal val LocalWorkMotion = staticCompositionLocalOf { false }

// One midnight ticker and one system animation observer for the whole visible workspace.
@Composable
internal fun WorkClock(content: @Composable () -> Unit) {
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val now by produceState(ZonedDateTime.now(), lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                value = ZonedDateTime.now()
                delay(Duration.between(value, value.toLocalDate().plusDays(1).atStartOfDay(value.zone)).toMillis().coerceAtLeast(1))
            }
        }
    }
    CompositionLocalProvider(LocalWorkNow provides now, LocalWorkMotion provides motionAllowed(), content = content)
}

private val hourMinute = DateTimeFormatter.ofPattern("H:mm")
private val monthDay = DateTimeFormatter.ofPattern("M/d")
private val fullDay = DateTimeFormatter.ofPattern("yyyy/M/d")

internal fun workStamp(at: ZonedDateTime, now: ZonedDateTime, day: Boolean = false): String {
    val today = now.toLocalDate()
    if (at.toLocalDate() == today.minusDays(1)) return "昨日"
    if (at.toLocalDate() != today) return at.format(if (at.year == now.year) monthDay else fullDay)
    if (day) return "今日"
    return at.format(hourMinute)
}

@Composable
internal fun workTime(value: String?, day: Boolean = false): String {
    val now = LocalWorkNow.current
    val at = remember(value, now.zone) { timeOf(value)?.atZone(now.zone) } ?: return ""
    return workStamp(at, now, day)
}

@Composable
internal fun workDay(value: String?) = workTime(value, day = true)
