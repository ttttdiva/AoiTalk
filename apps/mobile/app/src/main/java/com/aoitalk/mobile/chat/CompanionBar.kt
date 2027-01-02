package com.aoitalk.mobile.chat

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.character.CharacterMemoryScreen
import kotlinx.coroutines.delay

/** Her room in place of the conversation, with the chat's own choices above it. */
@Composable
internal fun CompanionChat(
    client: MobileClient, chat: Conversations, room: Room, index: ChatIndex, onOpenDrawer: (Boolean) -> Unit,
) {
    val thread = room.thread
    val slug = remember(index.characters) { companionVoiceSlug(index.characters) }
    val online by client.online.collectAsStateWithLifecycle()
    var page by remember(thread.id) { mutableStateOf("") }
    // Without a live socket the answer still has to arrive.
    LaunchedEffect(thread.id, room.state.awaiting, room.socket, online) {
        while (online && room.state.awaiting && !room.socket && !thread.local) {
            delay(5_000)
            chat.refreshRoom()
        }
    }
    Box(Modifier.fillMaxSize()) {
        CompanionRoom(client, slug, chat::closeCompanion, thread.id.takeUnless { thread.local },
            index.characters.singleOrNull { it.slug == slug }?.id, thread.id,
            talking = room.takeIf { opensInRoom(thread, index.characters) && !room.loading },
            chat = chat, visible = page.isEmpty() && !room.loading) { using113 ->
            CompanionBar(client, chat, room, index, slug, onOpenDrawer, using113) { page = it }
        }
        if (page.isNotEmpty()) Surface(Modifier.fillMaxSize()) {
            if (page == "outfit") SceneStatePage(client, thread.id) { page = "" }
            else if (page == "context") ContextPage(client, thread.id, "") { page = "" }
            else CharacterMemoryScreen(client, thread.id, thread.character,
                onMessage = { session, message -> page = ""; chat.open(session, message) }) { page = "" }
        }
    }
}

/**
 * What the chat screen offers above a conversation, kept above her room: the conversation list,
 * the character, the response model, a new conversation, and her memory and state.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun CompanionBar(
    client: MobileClient, chat: Conversations, room: Room, index: ChatIndex, companionSlug: String?,
    onOpenDrawer: (Boolean) -> Unit, using113: Boolean, open: (String) -> Unit,
) {
    val thread = room.thread
    val online by client.online.collectAsStateWithLifecycle()
    val own = !thread.local && thread.ownerId == client.userId && thread.appId == null
    var picking by remember { mutableStateOf(false) }
    fun pick(id: String) {
        if (id == COMPANION_ROOM) return
        chat.chooseCharacter(id)
        // Only she has a room: another character is met in the chat.
        if (id == companionSlug && findCharacter(index.characters, id)?.type == ROLEPLAY) chat.openCompanion()
        else chat.closeCompanion()
    }
    LaunchedEffect(picking) {
        if (picking) chat.archive.loadChoices(force = true) {}
    }
    Surface(color = MaterialTheme.colorScheme.surface) {
        Row(
            Modifier.fillMaxWidth().padding(end = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            IconButton({ onOpenDrawer(false) }, Modifier.semantics { contentDescription = "会話一覧を開く" }) {
                ChatGlyph("menu")
            }
            val choices = remember(index.characters, using113, companionSlug) {
                characterChoices(index.characters).map {
                    if (using113 && it.id == (companionSlug ?: COMPANION_ROOM)) it.copy(label = "character-01") else it
                }
            }
            val speaker = choices.firstOrNull { it.id == thread.character }?.label
                ?: findCharacter(index.characters, thread.character)?.name.orEmpty()
            val model = if (room.direct) "端末から直接" else room.draft.model?.label?.substringAfter(" / ") ?: "モデルを選択"
            Row(
                Modifier.weight(1f),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                ChoiceSelector(
                    speaker.ifBlank { "キャラクターを選択" },
                    "キャラクターを選択。現在は" + speaker.ifBlank { "未選択" },
                    !room.loading && !room.busy,
                    Modifier.widthIn(max = 136.dp),
                    choices = choices,
                    selectedId = thread.character,
                    client = client,
                    showLeadingAvatar = true,
                    panelTitle = "キャラクターを選択",
                    searchPlaceholder = "キャラクターを検索",
                    notice = when (index.catalog) {
                        Catalog.LOADING -> "キャラクターを読み込み中…"
                        Catalog.FAILED -> "キャラクター一覧を取得できません。"
                        else -> null
                    },
                    noticeRetry = if (index.catalog == Catalog.FAILED) ({ chat.archive.loadCharacters(force = true) }) else null,
                    onOpen = { chat.archive.loadCharacters() },
                ) { pick(it) }
                ComposerChip(
                    label = model,
                    action = if (room.direct) "直接接続" else "応答モデルを選択",
                    modifier = Modifier.weight(1f, fill = false),
                    enabled = !room.direct && !room.loading && !room.busy,
                    showCaret = !room.direct,
                ) { picking = true }
            }
            IconButton({ chat.ensureDraft(forceNew = true) },
                Modifier.semantics { contentDescription = "新しい会話" }) { ChatGlyph("plus") }
            Actions(compact = true) { hide ->
                MenuAction("記憶と状態", hide, own && online) { open("memory") }
                MenuAction("衣装と状態", hide, own && online) { open("outfit") }
                MenuAction("文脈の管理", hide, own && online) { open("context") }
            }
        }
    }
    val draft = room.draft
    PickerSheet(
        visible = picking,
        onDismiss = { picking = false },
        sheetHeight = { modelSheetHeightDp(it.value).dp },
    ) {
        ResponseModels(
            values = index.models,
            selected = draft.model,
            close = { picking = false },
            catalog = index.modelsCatalog,
            error = index.modelsError,
            onRetry = { chat.archive.loadChoices(force = true) {} },
            modifier = Modifier.weight(1f),
        ) { choice ->
            val previous = draft.model
            val keep = previous != null && previous.provider == choice.provider && previous.model == choice.model
            val effort = draft.effort?.takeIf { keep && it in choice.efforts } ?: choice.preferred
            chat.selectModel(draft.copy(model = choice, effort = effort))
        }
        val efforts = draft.model?.efforts.orEmpty()
        if (efforts.isNotEmpty()) {
            PickerDivider()
            Column(
                Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Note("推論の強さ")
                FlowRow(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    efforts.forEach { effort ->
                        FilterChip(
                            selected = draft.effort == effort,
                            onClick = { chat.compose(draft.copy(effort = effort)) },
                            label = { Text(effortLabel(effort)) },
                        )
                    }
                }
            }
        }
    }
}
