package com.aoitalk.mobile

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

internal fun guestRestoreAllowed(state: Connection): Boolean =
    !state.restoring && !state.busy && !state.requiresSignIn && !state.resumeAccount &&
        !state.showLogin && !state.checkAccount && state.passwordTarget == null &&
        state.client == null && state.sync == null && !state.portal.waiting &&
        !state.portal.reauthorize && !state.portal.revoking

@Composable
internal fun GuestRecovery(store: MemoryStore, state: Connection) {
    if (!guestRestoreAllowed(state)) return
    var open by remember(store) { mutableStateOf(false) }
    var result by remember(store) { mutableStateOf<String?>(null) }
    OutlinedButton(onClick = { open = true }) { Text("旧版の匿名データを復元") }
    Notice(result)
    if (!open) return
    val action = rememberAction(store)
    var selected by remember { mutableStateOf(emptySet<String>()) }
    var candidates by remember { mutableStateOf<List<GuestCandidate>?>(null) }
    val latest by rememberUpdatedState(state)
    val importer = remember(store) { GuestImport(store) }
    fun scan() {
        action.run {
            selected = emptySet()
            candidates = withContext(Dispatchers.IO) { importer.scan() }
        }
    }
    LaunchedEffect(importer) { scan() }
    androidx.activity.compose.BackHandler { if (!action.busy) open = false }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        ActionStatus(action)
        if (action.message != null && !action.busy) {
            TextButton(onClick = { scan() }) { Text("再確認") }
        }
        if (candidates?.isEmpty() == true) Text("復元対象なし")
        LazyColumn(Modifier.heightIn(max = 340.dp)) {
            items(candidates.orEmpty(), key = { it.key }) { item ->
                Row(Modifier.fillMaxWidth().toggleable(
                    value = item.key in selected, role = Role.Checkbox, enabled = !action.busy,
                    onValueChange = { checked ->
                        selected = if (checked) selected + item.key else selected - item.key
                    },
                ).padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(item.key in selected, onCheckedChange = null)
                    Spacer(Modifier.width(8.dp))
                    Column(Modifier.weight(1f)) {
                        Text(if (item.task) "タスク" else "チャット原稿", style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.primary)
                        Text(item.label, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
    }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
        TextButton(onClick = { open = false }, enabled = !action.busy) { Text("閉じる") }
        Button(onClick = {
            val chosen = candidates.orEmpty().filter { it.key in selected }
            action.run {
                val count = importer.restore(chosen) { guestRestoreAllowed(latest) }
                result = count.toString() + "件を端末に復元しました。"
                open = false
            }
        }, enabled = !action.busy && selected.isNotEmpty()) { Text("復元（" + selected.size + "）") }
    }
}
