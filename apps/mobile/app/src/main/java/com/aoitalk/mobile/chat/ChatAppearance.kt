package com.aoitalk.mobile.chat

import android.animation.ValueAnimator
import android.database.ContentObserver
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import org.json.JSONObject

internal data class ChatAppearance(val wave: Boolean = true, val avatar: Boolean = false, val intent: Boolean = false) {
    fun json() = JSONObject().put("wave", wave).put("avatar", avatar).put("intent", intent)

    companion object {
        const val KEY = "chat.appearance.v1"
        fun read(data: JSONObject?) = ChatAppearance(
            wave = data?.opt("wave") != false, avatar = data?.opt("avatar") == true,
            intent = data?.opt("intent") == true,
        )
    }
}

internal data class UserAppearance(val nameColor: String? = null, val nameFont: String? = null) {
    fun json() = JSONObject()
        .put("name_color", nameColor ?: JSONObject.NULL)
        .put("name_font", nameFont ?: JSONObject.NULL)

    companion object {
        const val KEY = "chat.user_appearance.v1"
        fun read(data: JSONObject?) = UserAppearance(
            nameColor = data?.stringOrNull("name_color"),
            nameFont = data?.stringOrNull("name_font"),
        )
    }
}

internal data class DisplayState(
    val settings: ChatAppearance? = null,
    val userAppearance: UserAppearance = UserAppearance(),
    val busy: Boolean = false,
    val error: String? = null,
)

internal fun nameFontFamily(font: String?): FontFamily = when (font) {
    "mincho" -> FontFamily.Serif
    "hand" -> FontFamily.Cursive
    "mono" -> FontFamily.Monospace
    else -> FontFamily.SansSerif
}

internal fun parseHexColor(hex: String?): Color? {
    if (hex == null || !Regex("^#[0-9a-fA-F]{6}$").matches(hex)) return null
    return try {
        Color(android.graphics.Color.parseColor(hex))
    } catch (_: Exception) {
        null
    }
}

/** Owned by ChatSync. A viewer never sees another server's cached model or opt-in. */
internal class ChatAppearanceStore(val client: MobileClient, private val scope: CoroutineScope) {
    val rig = RigApi(client)
    private val current = MutableStateFlow(DisplayState(busy = true))
    val state = current.asStateFlow()
    var generation by mutableIntStateOf(0)
        private set

    init { scope.launch { refresh() } }

    suspend fun refresh() {
        val appearance = ChatAppearance.read(client.readLocal(ChatAppearance.KEY))
        val cached = UserAppearance.read(client.readLocal(UserAppearance.KEY))
        current.value = DisplayState(appearance, cached)
    }

    suspend fun refreshUserAppearance() {
        try {
            val server = client.get("/api/users/me/settings").obj()
            val remote = UserAppearance.read(server)
            client.writeLocal(UserAppearance.KEY, remote.json())
            current.value = current.value.copy(userAppearance = remote, error = null)
        } catch (e: Exception) {
            if (e is CancellationException) throw e
        }
    }

    fun save(value: ChatAppearance) = perform {
        client.writeLocal(ChatAppearance.KEY, value.json())
        DisplayState(value, current.value.userAppearance)
    }

    fun saveUserAppearance(value: UserAppearance) {
        val previous = current.value.userAppearance
        current.value = current.value.copy(userAppearance = value, error = null)
        scope.launch {
            try {
                val payload = value.json()
                val result = client.send("PATCH", "/api/users/me/settings", payload).obj()
                val saved = UserAppearance.read(result)
                client.writeLocal(UserAppearance.KEY, saved.json())
                current.value = current.value.copy(userAppearance = saved, error = null)
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                current.value = current.value.copy(userAppearance = previous, error = "名前の見た目を保存できませんでした。")
            }
        }
    }

    fun changed() { generation++ }

    private fun perform(work: suspend () -> DisplayState) {
        val old = current.value
        if (old.busy) return
        current.value = old.copy(busy = true, error = null)
        scope.launch {
            try { current.value = work() }
            catch (e: Exception) {
                if (e is CancellationException) throw e
                current.value = old.copy(error = "チャットの設定を更新できません。端末の保存状態を確認してください。")
            }
        }
    }
}

internal val LocalAppearance = staticCompositionLocalOf<ChatAppearanceStore> { error("ChatSync is required") }

@Composable
internal fun motionAllowed(): Boolean {
    val resolver = LocalContext.current.contentResolver
    var enabled by remember { mutableStateOf(false) }
    LifecycleResumeEffect(resolver) {
        val observer = object : ContentObserver(Handler(Looper.getMainLooper())) {
            override fun onChange(selfChange: Boolean) {
                enabled = ValueAnimator.areAnimatorsEnabled()
            }
        }
        val registered = runCatching {
            resolver.registerContentObserver(Settings.Global.getUriFor(Settings.Global.ANIMATOR_DURATION_SCALE), false, observer)
        }.isSuccess
        enabled = ValueAnimator.areAnimatorsEnabled()
        onPauseOrDispose {
            enabled = false
            if (registered) resolver.unregisterContentObserver(observer)
        }
    }
    return enabled
}

@Composable
internal fun PreferenceSwitch(
    label: String, checked: Boolean, enabled: Boolean, change: (Boolean) -> Unit,
) {
    Row(Modifier.fillMaxWidth().toggleable(checked, enabled = enabled, role = Role.Switch, onValueChange = change)
        .padding(vertical = 12.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(16.dp)) {
        Text(label, Modifier.weight(1f))
        Switch(checked, onCheckedChange = null, enabled = enabled)
    }
}

private val nameColorChoices: List<Pair<String?, String>> = listOf(
    null to "標準",
    "#dc2626" to "赤",
    "#ea580c" to "橙",
    "#ca8a04" to "黄",
    "#16a34a" to "緑",
    "#0d9488" to "青緑",
    "#2563eb" to "青",
    "#9333ea" to "紫",
    "#db2777" to "桃",
)

private val nameFontChoices: List<Pair<String?, String>> = listOf(
    null to "標準",
    "gothic" to "ゴシック",
    "round" to "丸ゴシック",
    "mincho" to "明朝",
    "hand" to "手書き風",
    "mono" to "等幅",
)

@Composable
fun ChatAppearanceScreen(client: MobileClient, onBack: () -> Unit) {
    val store = LocalAppearance.current
    if (client !== store.client) return
    val state by store.state.collectAsStateWithLifecycle()
    val settings = state.settings
    val userAppearance = state.userAppearance
    val scope = rememberCoroutineScope()
    LaunchedEffect(store) { store.refresh(); store.refreshUserAppearance() }
    BackHandler(onBack = onBack)
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (state.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        Notice(state.error, { scope.launch { store.refresh() } }, "再読み込み")
        if (settings == null) return@Column
        PreferenceSwitch(
            "チャット背景の波紋アニメーション",
            settings.wave, !state.busy,
        ) { store.save(settings.copy(wave = it)) }
        if (settings.wave && !motionAllowed()) Note("端末設定により停止中")
        HorizontalDivider()
        PreferenceSwitch(
            "会話にアバターを表示",
            settings.avatar, !state.busy,
        ) { store.save(settings.copy(avatar = it)) }
        HorizontalDivider()
        PreferenceSwitch(
            "テキスト送信前にサーバーで意図を確認",
            settings.intent, !state.busy,
        ) { store.save(settings.copy(intent = it)) }
        HorizontalDivider()
        Heading("グループチャットの名前表示")
        val colors = MaterialTheme.colorScheme
        Text("文字色", style = MaterialTheme.typography.labelLarge)
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            nameColorChoices.forEach { (hex, label) ->
                val isSelected = userAppearance.nameColor.equals(hex, ignoreCase = true) || (hex == null && userAppearance.nameColor == null)
                val fill = parseHexColor(hex) ?: colors.surfaceVariant
                Box(
                    modifier = Modifier
                        .size(38.dp)
                        .clip(CircleShape)
                        .background(fill)
                        .border(
                            width = if (isSelected) 3.dp else 1.dp,
                            color = if (isSelected) colors.primary else colors.outlineVariant,
                            shape = CircleShape,
                        )
                        .clickable(role = Role.RadioButton) {
                            store.saveUserAppearance(userAppearance.copy(nameColor = hex))
                        }
                        .semantics {
                            contentDescription = label
                            selected = isSelected
                        },
                    contentAlignment = Alignment.Center,
                ) {
                    if (hex == null) {
                        Text("標準", style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
                    }
                }
            }
        }
        Text("フォント", style = MaterialTheme.typography.labelLarge, modifier = Modifier.padding(top = 6.dp))
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            nameFontChoices.forEach { (fontKey, label) ->
                val isSelected = userAppearance.nameFont == fontKey
                Box(
                    modifier = Modifier
                        .height(40.dp)
                        .clip(RoundedCornerShape(8.dp))
                        .background(if (isSelected) colors.primaryContainer else colors.surfaceVariant)
                        .border(
                            width = if (isSelected) 2.dp else 0.dp,
                            color = if (isSelected) colors.primary else Color.Transparent,
                            shape = RoundedCornerShape(8.dp),
                        )
                        .clickable(role = Role.RadioButton) {
                            store.saveUserAppearance(userAppearance.copy(nameFont = fontKey))
                        }
                        .padding(horizontal = 12.dp)
                        .semantics {
                            contentDescription = label
                            selected = isSelected
                        },
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        label,
                        fontFamily = nameFontFamily(fontKey),
                        style = MaterialTheme.typography.bodyMedium,
                        color = if (isSelected) colors.onPrimaryContainer else colors.onSurfaceVariant,
                    )
                }
            }
        }
        Text(
            text = "見本: 表示名",
            modifier = Modifier.padding(top = 4.dp, bottom = 12.dp),
            fontFamily = nameFontFamily(userAppearance.nameFont),
            fontWeight = FontWeight.SemiBold,
            color = parseHexColor(userAppearance.nameColor) ?: colors.onSurface,
            style = MaterialTheme.typography.titleMedium,
        )
    }
}
