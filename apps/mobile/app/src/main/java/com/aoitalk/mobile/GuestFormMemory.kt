package com.aoitalk.mobile

import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.LocalSaveableStateRegistry
import androidx.compose.runtime.saveable.SaveableStateRegistry

/** An in-memory registry for TaskDateFields' pending text and cursor.
 * The owner is an individual edit in the guest ViewModel, never the Activity Bundle.
 */
internal class GuestFormMemory {
    private var saved: Map<String, List<Any?>>? = null

    @Composable
    fun Content(content: @Composable () -> Unit) {
        val registry = remember(this) { SaveableStateRegistry(saved) { true } }
        CompositionLocalProvider(LocalSaveableStateRegistry provides registry) {
            content()
            // Dispose before the rememberSaveable providers unregister in reverse composition order.
            DisposableEffect(registry) {
                onDispose { saved = registry.performSave() }
            }
        }
    }
}
