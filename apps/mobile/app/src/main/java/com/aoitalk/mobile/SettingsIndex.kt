package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import kotlinx.coroutines.launch
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.text.Normalizer

private val groups = listOf("個人設定", "AI・会話", "通知・連携", "データ・アプリ", "アカウント")

internal enum class SettingPage(val group: Int, val label: String, val keywords: String, val guest: Boolean = false) {
    Profile(0, "プロフィール", "アカウント ログイン ログアウト ユーザー profile account", true),
    Memory(0, "ユーザー情報", "基本情報 履歴 ユーザーメモリ 個人の記憶 訂正 忘却 memory 家計 個人財務 明細 レシート CSV Moneytree マネーフォワード finance"),
    Audio(0, "音声・再生", "音楽 サウンド audio player shuffle repeat ローカル読み上げ TTS chibi オフライン", true),
    Appearance(0, "表示・外観", "チャット 背景 アバター 波紋 テーマ ダーク ライト appearance background animation", true),
    Models(1, "AoiDots", "AIモデル エージェント 担当の選び方 同時 自動化 スキル 提供元 接続 資源 LLM API provider reasoning effort fallback フォールバック クリップ 優先設定", true),
    Web(1, "Web検索・取得", "Scrapling Firecrawl 再ランキング 本文取得 search web_acquisition exa"),
    Usage(1, "AI利用枠", "上限 レート制限 Codex Claude Code Grok Antigravity OpenAI OpenRouter Gemini 無料枠 quota"),
    Instructions(1, "会話カスタム指示", "prompt instruction"),
    Shared(1, "共有キャラクター", "shared character"),
    Character(1, "キャラクター", "既定 character persona", true),
    Notifications(2, "通知・カレンダー", "リマインダー 予定 Google Calendar", true),
    Connection(2, "サーバー / ネットワーク", "Wi-Fi SSID 自宅 LAN DDNS インターネット 接続 API URL server network", true),
    Power(2, "PCサーバーの起動・停止", "電源 自宅 LAN 外部回線 power start stop", true),
    Tools(2, "MCP / エージェント", "agent tool ツール 個人Agent 期限候補 日付", true),
    Remote(2, "外部サーバー接続", "リモート remote server", true),
    Gateway(2, "Gateway の認証と連携", "接続 アクセス"),
    Device(2, "接続・ツール", "Web 検索 声デザイン 音声 用途別モデル モデルの利用枠 サーバー"),
    Storage(3, "写真・動画の保存", "メディア ダウンロード キャッシュ 容量"),
    Sync(3, "同期と端末データ", "Docs再同期 同期の状態 未送信 競合 旧版の記録 移行 request id diagnostics resync"),
    Recovery(3, "旧版の匿名データを復元", "移行 チャット タスク 旧版の記録", true),
    Projects(3, "プロジェクト", "project"),
    Apps(3, "Apps", "アプリ workspace ワークスペース", true),
    Automations(3, "自動化", "automation automations スケジュール 実行条件 履歴"),
    Reports(3, "レポート", "report reports 作業時間 タイムライン"),
    Finance(3, "家計簿", "finance 個人財務 明細 レシート CSV Moneytree マネーフォワード"),
    Memo(3, "一時メモ", "memo メモ 覚え書き"),
    PersonalMemory(3, "記憶", "memory 個人の記憶 確認 訂正"),
    Advanced(3, "詳細設定", "意味検索 埋め込みモデル"),
    Locations(3, "前の場所と今の場所", "AoiDots カンバン タイムライン カード ログ キャラクター 案件探し SNS"),
    About(3, "アプリ情報", "バージョン 更新 version 診断 about APK", true),
    Switch(4, "接続先・アカウントを変更", "ログイン サーバー変更"),
    Logout(4, "全端末からログアウト", "サインアウト logout"),
}

private fun normalized(text: String) = Normalizer.normalize(text, Normalizer.Form.NFKC).trim().lowercase()

@Composable
internal fun SettingsIndex(
    guest: Boolean, recovery: Boolean = false, choose: (SettingPage) -> Unit,
) {
    var query by rememberSaveable { mutableStateOf("") }
    val state = rememberLazyListState()
    val focus = LocalFocusManager.current
    val work = !guest && LocalWorkLinks.current.store != null
    val pages = remember(query, guest, recovery, work) {
        val key = normalized(query)
        SettingPage.entries.filter { item ->
            (if (item == SettingPage.Recovery) guest && recovery else !guest || item.guest) &&
                (work || item != SettingPage.Automations) &&
                normalized(groups[item.group] + " " + item.label + " " + item.keywords).contains(key)
        }
    }
    val scope = rememberCoroutineScope()
    fun search(value: String) {
        query = value
        if (state.firstVisibleItemIndex > 0 || state.firstVisibleItemScrollOffset > 0)
            scope.launch { state.scrollToItem(0) }
    }
    Column(Modifier.fillMaxSize()) {
        OutlinedTextField(
            query, ::search,
            Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 9.dp).semantics { contentDescription = "設定を検索" },
            singleLine = true, shape = CircleShape, placeholder = { Text("設定を検索", fontSize = 14.sp) },
            leadingIcon = { SettingsGlyph("M17 10A7 7 0 1 1 3 10A7 7 0 1 1 17 10M15 15L21 21") },
            trailingIcon = {
                if (query.isNotEmpty()) IconButton({ search("") }, Modifier.semantics { contentDescription = "検索をクリア" }) {
                    Text("×", fontSize = 20.sp)
                }
            },
            colors = OutlinedTextFieldDefaults.colors(
                unfocusedContainerColor = MaterialTheme.colorScheme.surface,
                focusedContainerColor = MaterialTheme.colorScheme.surface,
                unfocusedBorderColor = MaterialTheme.colorScheme.outlineVariant,
            ),
        )
        LazyColumn(state = state, modifier = Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 16.dp)) {
            if (pages.isEmpty()) item { Text("一致する設定はありません。", Modifier.padding(16.dp)) }
            groups.forEachIndexed { group, title ->
                val visible = pages.filter { it.group == group }
                if (visible.isNotEmpty()) {
                    item(key = title) {
                        Text(title, Modifier.fillMaxWidth().semantics { heading() }.padding(start = 12.dp, top = 14.dp, bottom = 2.dp),
                            fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    visible.forEachIndexed { index, page ->
                        item(key = page.name) {
                            Row(Modifier.fillMaxWidth().heightIn(min = 51.dp).clickable(role = Role.Button) {
                                focus.clearFocus()
                                choose(page)
                            }.padding(horizontal = 20.dp, vertical = 9.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                                val tint = if (page == SettingPage.Logout) MaterialTheme.colorScheme.error
                                    else MaterialTheme.colorScheme.primary
                                CompositionLocalProvider(LocalContentColor provides tint) { SettingsGlyph(settingIcon(page)) }
                                Text(page.label, Modifier.weight(1f), fontSize = 15.sp)
                                CompositionLocalProvider(LocalContentColor provides MaterialTheme.colorScheme.onSurfaceVariant) {
                                    SettingsGlyph("M9 6L15 12L9 18")
                                }
                            }
                            if (index != visible.lastIndex) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        }
                    }
                }
            }
        }
    }
}

internal data class LocationChange(val before: String, val now: String, val route: String)

internal fun locationChanges(work: Boolean) = buildList {
    if (work) {
        add(LocationChange("AoiDots › カンバンの一覧", "チャット › カンバン", "board"))
        add(LocationChange("AoiDots › カンバン › 実行中のカード・タイムライン・ログ", "AoiDots › タイムライン", "dots/timeline"))
        // No chat is selected in Settings. Let the owner choose it in the chat list.
        add(LocationChange("カードの詳細（依頼・結果・止める・やり直す）", "仕事のチャット", "work"))
        add(LocationChange("カードの道具の記録", "仕事のチャット › 担当 › 担当がしたこと", "work"))
        add(LocationChange("同時に進める数", "AoiDots › タイムライン › 実行中", "dots/running"))
        add(LocationChange("AoiDots › 確認", "今日 › 返事がいる", "today"))
        add(LocationChange("案件探し・SNS", "Apps", "apps"))
    }
    add(LocationChange("Apps › キャラの部屋", "Apps › キャラクター", "apps/characters"))
    if (work) {
        add(LocationChange("AoiDots › 設定", "AoiDots › 設定", "dots/settings"))
        add(LocationChange("AoiDots › 設定", "設定 › ${SettingPage.Models.label} › 担当", "preferences/models/agents"))
    }
}

@Composable
internal fun LocationGuide(open: (String) -> Unit) {
    val work = LocalWorkLinks.current.store != null
    Sheet {
        for (change in locationChanges(work)) {
            Column(Modifier.fillMaxWidth().heightIn(min = 48.dp)
                .clickable(role = Role.Button, onClickLabel = change.now) { open(change.route) }
                .padding(horizontal = 12.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(change.before, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Text("→ ${change.now}", style = MaterialTheme.typography.titleMedium, color = MaterialTheme.colorScheme.primary)
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        }
    }
}

@Composable
private fun SettingsGlyph(data: String) {
    val path = remember(data) { PathParser().parsePathString(data).toPath() }
    val color = LocalContentColor.current
    Canvas(Modifier.size(22.dp)) {
        scale(size.width / 24f, pivot = Offset.Zero) {
            drawPath(path, color, style = Stroke(2f, cap = StrokeCap.Round, join = StrokeJoin.Round))
        }
    }
}

private fun settingIcon(page: SettingPage) = when (page) {
    SettingPage.Profile -> "M22 12A10 10 0 1 1 2 12A10 10 0 1 1 22 12M15 9A3 3 0 1 1 9 9A3 3 0 1 1 15 9M5 19Q12 12 19 19"
    SettingPage.Audio -> "M13 16V3H19V7H13M13 16A4 4 0 1 1 5 16A4 4 0 1 1 13 16"
    SettingPage.Appearance -> "M12 2A10 10 0 1 0 12 22C16 22 11 15 16 15H18C25 15 22 2 12 2ZM7 10H7.5M10 6H10.5M15 6H15.5M18 10H18.5"
    SettingPage.Models -> "M12 5C9 1 5 3 5 7C1 8 1 15 5 16C5 21 9 23 12 19C15 23 19 21 19 16C23 15 23 8 19 7C19 3 15 1 12 5V19M5 7L8 9M19 7L16 9M5 16L8 14M19 16L16 14"
    SettingPage.Character -> "M17 9A4 4 0 1 1 9 9A4 4 0 1 1 17 9M5 21C5 14 21 14 21 21ZM4 3V9M1 6H7"
    SettingPage.Shared -> "M13 8A4 4 0 1 1 5 8A4 4 0 1 1 13 8M2 20C2 13 16 13 16 20ZM16 5Q22 8 16 11M18 15Q22 16 22 20"
    SettingPage.Memory -> "M4 6C4 1 20 1 20 6C20 11 4 11 4 6V18C4 23 20 23 20 18V6M4 12C4 17 20 17 20 12"
    SettingPage.Notifications -> "M5 10C5 1 19 1 19 10V14L21 17H3L5 14ZM10 21H14M12 2V3"
    SettingPage.Connection, SettingPage.Remote -> "M3 3H12V11H3ZM12 14H21V21H12ZM3 15V18H8M16 6H21V10"
    SettingPage.Power -> "M12 2V12M7 5A9 9 0 1 0 17 5"
    SettingPage.Tools -> "M4 7H20V20H4ZM12 7V3M10 3H14M8 12H9M15 12H16M9 16H15"
    SettingPage.Web -> "M22 12A10 10 0 1 1 2 12A10 10 0 1 1 22 12M2 12H22M12 2Q3 12 12 22Q21 12 12 2"
    SettingPage.Instructions -> "M3 4H21V17H9L3 21ZM7 9H17M7 13H14"
    SettingPage.Usage -> "M4 20V13H7V20ZM11 20V8H14V20ZM18 20V3H21V20Z"
    SettingPage.Storage -> "M3 4H21V20H3ZM3 17L9 11L14 16L17 13L21 17M16 8H17"
    SettingPage.Sync, SettingPage.Recovery -> "M20 9A8 8 0 0 0 6 6L4 9M4 4V9H9M4 15A8 8 0 0 0 18 18L20 15M20 20V15H15"
    SettingPage.Projects -> "M2 5H10L13 8H22V20H2Z"
    SettingPage.Apps, SettingPage.Device -> "M3 3H10V10H3ZM14 3H21V10H14ZM3 14H10V21H3ZM14 14H21V21H14Z"
    SettingPage.Automations -> "M13 2L6 13H12L10 22L18 10H12Z"
    SettingPage.Reports -> "M2 18L8 10L13 14L21 5M16 5H21V10"
    SettingPage.Finance -> "M3 4H20V20H3ZM13 9H22V15H13Z"
    SettingPage.Memo -> "M4 20L5 16L16 5L19 8L8 19Z"
    SettingPage.PersonalMemory -> "M6 3H18V21L12 16L6 21Z"
    SettingPage.Gateway -> "M5 11H19V21H5ZM8 11V7A4 4 0 0 1 16 7V11M12 15V17"
    SettingPage.Logout, SettingPage.Switch -> "M10 3H4V21H10M9 12H22M17 7L22 12L17 17"
    SettingPage.Advanced -> "M4 6H20M4 12H20M4 18H20M8 4V8M16 10V14M11 16V20"
    SettingPage.Locations -> "M3 7H21M16 2L21 7L16 12M21 17H3M8 12L3 17L8 22"
    SettingPage.About -> "M22 12A10 10 0 1 1 2 12A10 10 0 1 1 22 12M12 11V17M12 7V7.5"
}

@Composable
internal fun GuestSettings(state: Connection, model: AppModel) {
    var page by rememberSaveable { mutableStateOf<SettingPage?>(null) }
    val index = rememberSaveableStateHolder()
    val current = page
    if (current == null) {
        index.SaveableStateProvider("guest-index") {
            SettingsIndex(guest = true, recovery = guestRestoreAllowed(state)) { page = it }
        }
        return
    }
    WorkspaceHeaderActions(emptyList(), overrideTitle = current.label, onBack = { page = null })
    BackHandler { page = null }
    Sheet {
        if (CurrentHeader.current == null) ToolRow(current.label, "戻る") { page = null }
        when (current) {
            SettingPage.Audio -> com.aoitalk.mobile.tts.LocalTtsSettingsPanel()
            SettingPage.Appearance -> OptionPicker("テーマ", state.theme, listOf(
                "system" to "端末に合わせる", "light" to "ライト", "dark" to "ダーク"), model::setTheme)
            SettingPage.About -> {
                Text("AoiTalk " + BuildConfig.VERSION_NAME)
                OutlinedButton({ model.checkUpdate() }, enabled = !state.checking) { Text("更新を確認") }
                Notice(state.updateMessage)
                com.aoitalk.mobile.tts.ChibiNoticesButton()
            }
            SettingPage.Recovery -> GuestRecovery(model.store, state)
            else -> {
                if (current == SettingPage.Profile) {
                    Text("この端末のデータ", style = MaterialTheme.typography.titleMedium)
                    if (state.requiresSignIn) Text("本人確認が必要です")
                    GuestRecovery(model.store, state)
                } else Text("ログインが必要です")
                Notice(state.message)
                Button(model::openLogin, enabled = !state.busy) { Text("サーバーに接続してログイン") }
            }
        }
    }
}
