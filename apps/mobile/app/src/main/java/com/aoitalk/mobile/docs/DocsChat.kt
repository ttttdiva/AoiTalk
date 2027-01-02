package com.aoitalk.mobile.docs

import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.awaitLongPressOrCancellation
import androidx.compose.foundation.layout.Box
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.key.*
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import com.aoitalk.mobile.AskAbout
import com.aoitalk.mobile.LocalWorkLinks
import com.aoitalk.mobile.workRef

@Composable
internal fun DocTarget(node: Node, content: @Composable () -> Unit) {
    if (LocalWorkLinks.current.store == null) {
        content()
        return
    }
    var menu by remember(node.id) { mutableStateOf(false) }
    var asking by remember(node.id) { mutableStateOf(false) }
    Box(Modifier.semantics {
        customActions = listOf(CustomAccessibilityAction("直す/聞く") { asking = true; true })
    }.onPreviewKeyEvent {
        if (it.type == KeyEventType.KeyDown && it.isShiftPressed && it.key == Key.F10) {
            menu = true
            true
        } else false
    }.pointerInput(node.id) {
        awaitEachGesture {
            val down = awaitFirstDown(false, PointerEventPass.Initial)
            val held = awaitLongPressOrCancellation(down.id)
            if (held != null) {
                held.consume()
                menu = true
            }
        }
    }) {
        content()
        DropdownMenu(menu, { menu = false }) {
            DropdownMenuItem(text = { Text("直す/聞く") }, onClick = { menu = false; asking = true })
        }
    }
    if (asking) AskAbout(workRef("doc", node.id, node.label(), node.content ?: node.description),
        node.project) { asking = false }
}
