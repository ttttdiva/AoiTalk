package com.aoitalk.mobile.work

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.chat.Notice
import com.aoitalk.mobile.rememberAction
import com.aoitalk.mobile.safeNotice
import kotlinx.coroutines.CancellationException

private val decoration = Regex("""^\s*(?:[-+*>#]+|\d+[.)])\s*|[*~`]|__""")
private val preface = Regex("""^(担当|終わり方|最後に書いていたこと|受け持ち)\s*[:：　]""")
private val link = Regex("""\[([^]]+)]\([^)]+\)""")
private val sentence = Regex("""[。！？]|[.!?](?=\s|$)""")

internal fun workSummary(text: String): String {
    val lines = text.take(2048).lineSequence().mapNotNull { raw ->
        val line = raw.trim()
        if (line.startsWith('#') || line.startsWith("```")) return@mapNotNull null
        val clean = link.replace(decoration.replace(line, ""), "$1").trim()
        clean.takeUnless { it.isBlank() || preface.containsMatchIn(it) }
    }
    val first = lines.firstOrNull() ?: return ""
    return safeNotice(sentence.find(first)?.let { first.take(it.range.last + 1) } ?: first)
}

@Composable
internal fun PauseNotice(store: WorkStore, canResume: Boolean? = null, resume: (() -> Unit)? = null) {
    val online by store.online.collectAsStateWithLifecycle()
    val action = rememberAction(store)
    var allowed by remember(store, online) { mutableStateOf(false) }
    LaunchedEffect(store, online, canResume) {
        if (online && canResume == null) try {
            allowed = store.api.canResume()
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            // The notice still says why nothing starts; the button returns with the next connection.
        }
    }
    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(horizontal = 12.dp), verticalAlignment = Alignment.CenterVertically) {
        Text("仕事を一時停止中", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
        if (canResume ?: allowed) TextButton(resume ?: { action.run { store.api.updateLimits(paused = false); store.refresh() } }, enabled = online && !action.busy) {
            Text(if (action.busy) "再開中" else "再開")
        }
    }
    Notice(action.message?.let(::safeNotice))
}

@Composable
internal fun FolderField(store: WorkStore, folder: String, change: (String) -> Unit) {
    val online by store.online.collectAsStateWithLifecycle()
    val action = rememberAction(store, online)
    var paths by remember(store) { mutableStateOf(emptyList<String>()) }
    var menu by remember { mutableStateOf(false) }
    LaunchedEffect(action, action.revision) {
        if (online) action.run { paths = store.api.folders() }
    }
    Box {
        OutlinedTextField(folder, change, Modifier.fillMaxWidth(), singleLine = true,
            label = { Text("作業フォルダ") }, trailingIcon = {
                if (paths.isNotEmpty()) TextButton({ menu = true }) { Text("候補") }
            })
        DropdownMenu(menu, { menu = false }) {
            paths.forEach { path ->
                DropdownMenuItem({ Text(path) }, { menu = false; change(path) })
            }
        }
    }
    Notice(action.message?.let(::safeNotice), { action.refresh() })
}
