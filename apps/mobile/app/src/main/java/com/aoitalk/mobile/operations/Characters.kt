package com.aoitalk.mobile.operations

import android.graphics.BitmapFactory
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.character.CharacterMemoryScreen
import com.aoitalk.mobile.chat.CharacterRigScreen
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

private const val PROFILES = "/api/shared-characters"
private const val CHARACTERS = "/api/characters/manage"
private val profileLabels = linkedMapOf(
    "management_name" to "管理名", "name" to "会話中の名前", "description" to "説明",
    "personality_summary" to "性格", "tone" to "口調", "example_messages" to "会話例", "appearance" to "外見",
)
private val diffLabels = profileLabels + mapOf(
    "aliases" to "別名", "kind" to "種別", "base_shared_id" to "一般版", "representative_asset" to "代表画像",
)

internal fun ownerPayload(result: JsonReply, expected: String, context: Boolean = false): JSONObject {
    if (expected.isBlank() || result.offline || result.sharedOwnerId != expected) throw RequestError(403)
    val data = result.obj()
    if (context && (data.required("owner_user_id") != expected || data.required("canonical_owner") != "41"))
        throw RequestError(403)
    return data
}

private suspend fun MobileClient.ownerGet(path: String, query: Map<String, String> = emptyMap()): JSONObject =
    ownerPayload(get(PROFILES + path, query), userId)

private suspend fun MobileClient.ownerPost(path: String, body: JSONObject): JSONObject {
    if (!online.value) throw ProtocolError()
    return ownerPayload(send("POST", PROFILES + path, body), userId)
}

internal fun profilePayload(
    original: JSONObject?, id: String, values: Map<String, String>, aliases: String,
    kind: String, baseId: String?, revision: Int, operation: String,
): JSONObject {
    require(kind in setOf("general", "u1") && id.isNotBlank() && revision >= 0 && operation.isNotBlank())
    require(original == null || (original.required("shared_id") == id && original.required("owner") == "41"))
    val names = aliases.lines().map(String::trim).filter(String::isNotBlank)
    require(names.size <= 20 && names.all { it.length <= 100 })
    val profile = JSONObject()
        .put("shared_id", id).put("kind", kind).put("owner", "41")
        .put("base_shared_id", baseId?.takeIf { kind == "u1" && it.isNotBlank() } ?: JSONObject.NULL)
        .put("representative_asset", original?.opt("representative_asset") ?: JSONObject.NULL)
        .put("aliases", JSONArray(names))
    for (field in profileLabels.keys) {
        val text = values[field].orEmpty()
        val maximum = when (field) {
            "name", "management_name" -> 100
            "tone", "personality_summary" -> 1000
            "appearance" -> 2000
            else -> 4000
        }
        if (field in setOf("name", "management_name")) require(text.isNotBlank())
        require(text.length <= maximum)
        profile.put(field, text)
    }
    return JSONObject().put("profile", profile).put("expected_revision", revision).put("operation_key", operation)
}

private suspend fun catalog(client: MobileClient): List<JSONObject> {
    ownerPayload(client.get(PROFILES + "/context"), client.userId, context = true)
    return client.ownerGet("/profiles", mapOf("include_withdrawn" to "true")).getJSONArray("shared_characters")
        .objects().onEach { it.required("shared_id"); it.required("management_name") }
}

private suspend fun revision(client: MobileClient, sharedId: String, id: String): JSONObject {
    val data = client.ownerGet("/revisions/" + segment(id)).getJSONObject("revision")
    val profile = data.getJSONObject("profile")
    if (data.required("revision_id") != id || data.required("shared_id") != sharedId ||
        profile.required("shared_id") != sharedId || profile.required("owner") != "41" ||
        data.getInt("revision") < 1) throw ProtocolError()
    return data
}

private suspend fun head(client: MobileClient, summary: JSONObject): JSONObject {
    val shared = summary.required("shared_id")
    val withdrawn = summary.opt("withdrawn") == true
    val id = if (withdrawn) summary.required("head_revision_id") else {
        val result = client.ownerGet("/profiles/" + segment(shared))
        if (result.required("shared_id") != shared) throw ProtocolError()
        result.required("head_revision_id")
    }
    val result = revision(client, shared, id)
    val current = client.ownerPost("/check-update", JSONObject().put("shared_id", shared)
        .put("adopted_revision", result.getInt("revision")))
    if (current.required("shared_id") != shared || current.flag("has_update") ||
        current.flag("withdrawn") != withdrawn) throw RequestError(409)
    return result
}

/** Owner-scoped character image (face icon / full-body portrait) from the manage API. */
@Composable
private fun CharacterImage(client: MobileClient, url: String?, description: String, modifier: Modifier) {
    var bitmap by remember(client, url) { mutableStateOf<ImageBitmap?>(null) }
    if (url != null && url.startsWith("/api/characters/")) LaunchedEffect(client, url) {
        val epoch = client.permissionRevision.value
        try {
            val bytes = client.mediaBytes(url, 8 * 1024 * 1024)
            val decoded = withContext(Dispatchers.Default) {
                val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
                var sample = 1
                while (maxOf(bounds.outHeight, bounds.outWidth) / sample > 1024) sample *= 2
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size,
                    BitmapFactory.Options().apply { inSampleSize = sample })?.asImageBitmap()
            }
            if (client.permissionRevision.value == epoch) bitmap = decoded
        } catch (cancel: CancellationException) { throw cancel }
        catch (_: Exception) { /* Missing image keeps the text-only layout. */ }
    }
    bitmap?.let { Image(it, description, modifier, contentScale = ContentScale.Crop) }
}

private enum class CharacterTool { Voice, Rig, Memory }

@Composable
internal fun SharedCharacters(client: MobileClient, close: () -> Unit, initialCharacter: String? = null) {
    var characterTab by remember(client, initialCharacter) { mutableStateOf(initialCharacter != null) }
    var profile by remember(client) { mutableStateOf<JSONObject?>(null) }
    var character by remember(client, initialCharacter) { mutableStateOf(initialCharacter) }
    var creating by remember { mutableStateOf(false) }
    val online by client.online.collectAsStateWithLifecycle()
    val action = rememberAction(client)
    var search by remember { mutableStateOf("") }
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    var tool by remember(client, character, permission, online) {
        mutableStateOf<Pair<CharacterTool, JSONObject>?>(null)
    }
    tool?.let { (kind, item) ->
        val id = item.required("id")
        fun done() { tool = null; action.refresh() }
        key(client, id, kind) {
            when (kind) {
                CharacterTool.Voice -> VoicePanel(client, id, ::done)
                CharacterTool.Rig -> CharacterRigScreen(client, id, item.required("slug"), ::done)
                CharacterTool.Memory -> CharacterMemoryScreen(client, null, id, close = ::done)
            }
        }
        return
    }
    fun up() {
        if (initialCharacter != null || (profile == null && !creating && character == null)) close()
        else { profile = null; character = null; creating = false; action.refresh() }
    }
    BackHandler { up() }
    Column(Modifier.fillMaxSize()) {
        PageTitle(if (characterTab) "会話キャラクター" else "共有プロフィール", ::up) { action.refresh() }
        if (!online) Notice("オフライン")
        Load(client, permission, online, action.revision, fetch = { catalog(client) }) { profiles ->
            if (creating) {
                ProfileForm(client, null, profiles, ::up)
            } else if (profile != null) {
                val summary = requireNotNull(profile)
                Load(client, summary, action.revision, fetch = { head(client, summary) }) { latest ->
                    ProfileView(client, latest, summary.opt("withdrawn") == true, profiles, ::up)
                }
            } else if (character != null) {
                CharacterDetail(client, requireNotNull(character), profiles, ::up) { target, detail ->
                    tool = target to detail
                }
            } else {
                Choices {
                    FilterChip(!characterTab, { characterTab = false; search = "" }, { Text("共有") })
                    FilterChip(characterTab, { characterTab = true; search = "" }, { Text("会話") })
                    if (!characterTab) TextButton({ creating = true }, enabled = online) { Text("＋ 新規") }
                }
                TextFieldLine("名前を検索", search, { search = it })
                if (characterTab) Load(client, online, action.revision, fetch = {
                    val result = client.get(CHARACTERS).obj()
                    if (!result.flag("success")) throw ProtocolError()
                    result.rows("characters").onEach { it.required("id") }
                }) { all ->
                    val rows = all.filter { it.label("name").contains(search, true) }
                    LazyColumn(Modifier.fillMaxSize()) {
                        if (rows.isEmpty()) item { Notice("該当するキャラクターはありません。") }
                        items(rows) { row ->
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                CharacterImage(client, row.stringOrNull("avatar_url"),
                                    row.label("name") + "のアイコン",
                                    Modifier.size(48.dp).clip(RoundedCornerShape(8.dp)))
                                Box(Modifier.weight(1f).padding(start = 12.dp)) {
                                    ItemRow(row.label("name"), row.label("description"),
                                        if (row.stringOrNull("shared_character_id") == null) "未連携" else "共有プロフィールを適用中") {
                                        character = row.required("id")
                                    }
                                }
                            }
                        }
                    }
                } else {
                    val rows = profiles.filter {
                        it.label("management_name").contains(search, true) || it.label("name").contains(search, true)
                    }
                    LazyColumn(Modifier.fillMaxSize()) {
                        if (rows.isEmpty()) item { Notice("該当する共有プロフィールはありません。") }
                        items(rows) { row ->
                            val kind = if (row.opt("withdrawn") == true) "撤回済み"
                                else if (row.opt("kind") == "u1") "独自版" else "一般版"
                            ItemRow(row.label("management_name"), row.label("name"),
                                kind + "  ·  第" + row.optInt("revision") + "版") { profile = row }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ProfileView(
    client: MobileClient, current: JSONObject, withdrawn: Boolean,
    profiles: List<JSONObject>, close: () -> Unit,
) {
    val id = current.required("shared_id")
    val profile = current.getJSONObject("profile")
    var selecting by remember { mutableStateOf(current.stringOrNull("previous_revision_id")) }
    var withdraw by remember { mutableStateOf(false) }
    var editing by remember { mutableStateOf(false) }
    val action = rememberAction(client, id)
    if (editing) {
        BackHandler { editing = false }
        ProfileForm(client, current, profiles, close)
        return
    }
    Sheet {
        Section(profile.label("management_name") + "  ·  第" + current.optInt("revision") + "版")
        Text(stamp(current.stringOrNull("created_at")))
        if (withdrawn) Notice("撤回済み")
        else Choices {
            Button({ editing = true }, enabled = !action.busy) { Text("新しい版を作成") }
            OutlinedButton({ withdraw = true }, enabled = !action.busy) { Text("撤回") }
        }
        ActionStatus(action)
        diffLabels.forEach { (key, name) ->
            val text = display(profile.opt(key))
            if (text.isNotBlank() && text != "[]") ItemRow(name, text)
        }
        selecting?.let { previousId ->
            Section("以前の版と比較")
            Load(client, id, previousId, fetch = { revision(client, id, previousId) }) { past ->
                Text("第" + past.getInt("revision") + "版  ·  " + stamp(past.stringOrNull("created_at")))
                val left = past.getJSONObject("profile")
                val changed = diffLabels.filterKeys { display(left.opt(it)) != display(profile.opt(it)) }
                if (changed.isEmpty()) Text("内容の差はありません。")
                changed.forEach { (key, name) ->
                    Text(name, style = MaterialTheme.typography.titleSmall)
                    Text("旧　" + display(left.opt(key)))
                    Text("現　" + display(profile.opt(key)))
                }
                Choices {
                    past.stringOrNull("previous_revision_id")?.let { next ->
                        TextButton({ selecting = next }) { Text("さらに前の版") }
                    }
                    if (previousId != current.stringOrNull("previous_revision_id"))
                        TextButton({ selecting = current.stringOrNull("previous_revision_id") }) { Text("直前の版") }
                }
            }
        }
    }
    if (withdraw) Confirm("共有を撤回", "適用中の会話キャラクターには現在の版が残ります。", "撤回", { withdraw = false }) {
        action.run {
            val result = client.ownerPost("/profiles/" + segment(id) + "/withdraw", JSONObject())
            if (!result.flag("withdrawn") || result.required("shared_id") != id) throw ProtocolError()
            close()
        }
    }
}

@Composable
private fun ProfileForm(client: MobileClient, revision: JSONObject?, profiles: List<JSONObject>, close: () -> Unit) {
    val original = revision?.getJSONObject("profile")
    val id = remember { original?.required("shared_id") ?: UUID.randomUUID().toString() }
    val values = remember { mutableStateMapOf<String, String>().apply {
        profileLabels.keys.forEach { put(it, original?.optString(it).orEmpty()) }
    } }
    var aliases by remember { mutableStateOf(original?.strings("aliases")?.joinToString("\n").orEmpty()) }
    var kind by remember { mutableStateOf(original?.label("kind") ?: "general") }
    var base by remember { mutableStateOf(original?.label("base_shared_id").orEmpty()) }
    val action = rememberAction(client, id)
    val changeKey = remember(values.toMap(), aliases, kind, base) { UUID.randomUUID().toString() }
    Sheet {
        Section(if (original == null) "新しいプロフィール" else "新しい版を登録")
        OptionPicker("種別", kind, listOf("general" to "一般版", "u1" to "独自版")) { kind = it }
        if (kind == "u1") {
            val choices = profiles.filter { it.opt("kind") == "general" && it.opt("withdrawn") != true && it.opt("shared_id") != id }
            OptionPicker("参照する一般版", base, listOf("" to "なし") +
                choices.map { it.label("shared_id") to it.label("management_name") }) { base = it }
        }
        profileLabels.forEach { (name, title) ->
            TextFieldLine(title, values[name].orEmpty(), { values[name] = it },
                if (name in setOf("name", "management_name")) 1 else 3, !action.busy)
        }
        TextFieldLine("別名（1行に1件、最大20件）", aliases, { aliases = it }, 2, !action.busy)
        val request = runCatching {
            profilePayload(original, id, values, aliases, kind, base, revision?.getInt("revision") ?: 0, changeKey)
        }.getOrNull()
        if (request == null) Notice("管理名・会話中の名前は各100文字以内で入力し、各項目の長さを確認してください。")
        ActionStatus(action)
        Button({
            if (request != null) action.run {
                val saved = client.ownerPost("/profiles", request).getJSONObject("revision")
                if (saved.required("shared_id") != id || saved.getInt("revision") <= (revision?.getInt("revision") ?: 0))
                    throw ProtocolError()
                close()
            }
        }, enabled = request != null && !action.busy) { Text("保存") }
    }
}

private data class CharacterCommand(val method: String, val path: String, val body: JSONObject?, val label: String)

@Composable
private fun CharacterDetail(
    client: MobileClient, id: String, profiles: List<JSONObject>, close: () -> Unit,
    open: (CharacterTool, JSONObject) -> Unit,
) {
    val path = CHARACTERS + "/" + segment(id)
    val action = rememberAction(client, id)
    var command by remember { mutableStateOf<CharacterCommand?>(null) }
    Load(client, id, action.revision, fetch = {
        val data = client.get(path).obj()
        if (!data.flag("success")) throw ProtocolError()
        data.getJSONObject("character").also { if (it.required("id") != id) throw ProtocolError() }
    }) { character ->
        val linked = character.stringOrNull("shared_character_id") != null
        val managed = character.optJSONObject("shared_link")?.opt("managed_by_other_user") == true
        val options = profiles.filter { it.opt("withdrawn") != true && it.stringOrNull("head_revision_id") != null }
        var target by remember { mutableStateOf("") }
        val candidate = options.firstOrNull { it.label("shared_id") == target }
        val requestKey = remember(character) { UUID.randomUUID().toString() }
        Sheet {
            Section(character.label("name"))
            CharacterImage(client, character.stringOrNull("portrait_url"),
                character.label("name") + "の全身画像",
                Modifier.fillMaxWidth().heightIn(max = 420.dp).clip(RoundedCornerShape(12.dp)))
            ActionStatus(action)
            if (!managed) {
                Load(client, id, fetch = { characterFeatures(client.get("/api/capabilities"), client.userId) }) { features ->
                    Choices {
                        if (features.voice) OutlinedButton({ open(CharacterTool.Voice, character) },
                            enabled = !action.busy) { Text("音声設定・試聴") }
                        if (features.personal && character.stringOrNull("slug") != null)
                            OutlinedButton({ open(CharacterTool.Rig, character) }, enabled = !action.busy) { Text("アバター") }
                        OutlinedButton({ open(CharacterTool.Memory, character) }, enabled = !action.busy) { Text("主観記憶") }
                    }
                }
            }
            val current = character.optJSONObject("shared_profile_snapshot")?.optJSONObject("profile") ?: character
            profileLabels.filterKeys { it !in setOf("name", "management_name") }.forEach { (key, title) ->
                current.stringOrNull(key)?.let { value ->
                    Text(title, style = MaterialTheme.typography.titleSmall)
                    Text(value)
                }
            }
            if (managed) {
                Notice("他の所有者のプロフィール（適用版）")
                return@Sheet
            }
            if (linked) {
                Section("適用中の共有プロフィール")
                Load(client, id, action.revision, fetch = {
                    val response = client.get(path + "/shared-link/check-update").obj()
                    if (!response.flag("success")) throw ProtocolError()
                    response.getJSONObject("shared_link")
                }) { status ->
                    Text("第" + status.optInt("revision") + "版")
                    if (status.opt("withdrawn") == true) Notice("撤回済み")
                    else if (status.opt("has_update") == true) {
                        val differences = status.optJSONObject("differences")
                        differences?.keys()?.forEach { field ->
                            val diff = differences.getJSONObject(field)
                            Text(diffLabels[field] ?: field, style = MaterialTheme.typography.titleSmall)
                            Text("旧　" + display(diff.opt("current")))
                            Text("新　" + display(diff.opt("head")))
                        }
                        status.stringOrNull("head_revision_id")?.let {
                            Button({ command = CharacterCommand("POST", path + "/shared-link/apply",
                                JSONObject().put("revision_id", it), "第" + status.optInt("head_revision") + "版を適用") },
                                enabled = !action.busy) { Text("この版を適用") }
                        }
                    }
                }
                OutlinedButton({ command = CharacterCommand("DELETE", path + "/shared-link", null, "リンクを解除") },
                    enabled = !action.busy) { Text("リンク解除") }
            } else {
                OutlinedButton({
                    command = CharacterCommand("POST", path + "/shared-profile",
                        JSONObject().put("operation_key", requestKey).put("kind", "general")
                            .put("management_name", character.label("name")).put("name", character.label("name")),
                        "会話キャラクターから共有プロフィールを作成")
                }, enabled = !action.busy) { Text("共有プロフィールとして登録") }
            }
            if (options.isNotEmpty()) {
                Section("共有プロフィールを適用")
                OptionPicker("リンク先", target, listOf("" to "未選択") +
                    options.map { it.label("shared_id") to (it.label("management_name") + "  ·  第" + it.optInt("revision") + "版") }) { target = it }
                if (candidate != null) Button({
                    command = CharacterCommand("POST", path + "/shared-link",
                        JSONObject().put("revision_id", candidate.required("head_revision_id")),
                        candidate.label("management_name") + " の第" + candidate.optInt("revision") + "版を適用")
                }, enabled = !action.busy) { Text("リンクして適用") }
            }
        }
        command?.let { change ->
            Confirm(change.label, character.label("name") + " の設定に反映します。", "実行", { command = null }) {
                action.run {
                    if (!client.online.value) throw ProtocolError()
                    val result = client.send(change.method, change.path, change.body).obj()
                    if (!result.flag("success")) throw ProtocolError()
                    if (change.path.endsWith("/shared-profile")) close() else action.refresh("変更しました。")
                }
            }
        }
    }
}
