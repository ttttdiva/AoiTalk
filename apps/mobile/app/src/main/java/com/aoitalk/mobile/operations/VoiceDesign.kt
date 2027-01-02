package com.aoitalk.mobile.operations

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.playVoiceSample
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import kotlin.random.Random

private const val DESIGN_MODEL = "v5-small"
private const val DESIGN_ENGINE = "irodori_tts"

internal data class DesignDraft(
    val voice: String, val style: String, val text: String, val seed: Int?, val count: Int?,
) {
    val valid get() = voice.isNotBlank() && text.isNotBlank() &&
        voice.length <= 1000 && style.length <= 1000 && text.length <= 1000 &&
        seed != null && seed >= 0 && count != null && count in 1..8 &&
        seed.toLong() + count - 1 <= Int.MAX_VALUE

    fun preview(index: Int): JSONObject {
        require(valid && index in 0 until requireNotNull(count))
        return JSONObject().put("text", text).put("voice_caption", voice).put("style_caption", style)
            .put("seed", requireNotNull(seed) + index).put("irodori_model", DESIGN_MODEL)
            .put("reference_asset_ids", JSONArray())
    }
}

internal class DesignTake(val seed: Int, val voice: String, val style: String, val wav: ByteArray)

internal fun designVoiceBody(character: JSONObject, voice: String, style: String, seed: Int): JSONObject {
    require(voice.isNotBlank() && voice.length <= 1000 && style.length <= 1000 && seed >= 0)
    val parameters = JSONObject(character.optJSONObject("voice_parameters")?.toString() ?: "{}")
        .put("irodori_model", DESIGN_MODEL).put("voice_caption", voice)
        .put("style_caption", style).put("seed", seed).put("no_ref", true)
    return JSONObject().put("voice_engine", DESIGN_ENGINE).put("voice_parameters", parameters)
}

internal class DesignSession(private val client: MobileClient, val id: String) {
    private val session = VoiceSession(client, id)
    private val grant = client.permissionRevision.value
    private val character = "/api/characters/manage/" + segment(id)
    private val preview = "$character/voice-assets/preview"

    private suspend fun checkAccess() {
        currentCoroutineContext().ensureActive()
        if (!client.online.value || client.permissionRevision.value != grant ||
            client.scope != session.scope || client.userId != session.actor) throw RequestError(403)
    }

    suspend fun verify(): JSONObject {
        checkAccess()
        val character = session.verify()
        checkAccess()
        return character
    }

    suspend fun generate(draft: DesignDraft, progress: (Int) -> Unit, offer: (DesignTake) -> Unit) {
        require(draft.valid)
        verify()
        repeat(requireNotNull(draft.count)) { index ->
            checkAccess()
            val body = draft.preview(index)
            progress(index + 1)
            val bytes = client.postMediaBytes(preview, body, voicePreviewLimit(preview))
            if (bytes.size <= 12 || bytes.size > voicePreviewLimit(preview) ||
                String(bytes, 0, 4, Charsets.US_ASCII) != "RIFF" ||
                String(bytes, 8, 4, Charsets.US_ASCII) != "WAVE") throw ProtocolError()
            // Also re-check before exposing the result or starting another candidate.
            verify()
            offer(DesignTake(body.getInt("seed"), draft.voice, draft.style, bytes))
        }
    }

    suspend fun save(previous: JSONObject, take: DesignTake): JSONObject {
        val latest = verify()
        if (previous.opt("id") != id || latest.opt("voice_engine") != previous.opt("voice_engine") ||
            latest.optJSONObject("voice_parameters")?.toString() != previous.optJSONObject("voice_parameters")?.toString())
            throw RequestError(409)
        val body = designVoiceBody(latest, take.voice, take.style, take.seed)
        val reply = client.send("PUT", character, body)
        checkAccess()
        val saved = checkedVoiceCharacter(reply, id, session.actor)
        val parameters = saved.optJSONObject("voice_parameters") ?: throw ProtocolError()
        if (saved.opt("voice_engine") != DESIGN_ENGINE || parameters.opt("irodori_model") != DESIGN_MODEL ||
            parameters.opt("voice_caption") != take.voice || parameters.opt("style_caption") != take.style ||
            parameters.optLong("seed", -1) != take.seed.toLong() || parameters.opt("no_ref") != true)
            throw ProtocolError()
        return saved
    }
}

@Composable
internal fun VoiceDesignSettings(client: MobileClient) {
    val online by client.online.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    var accepted by remember(client, client.scope) { mutableLongStateOf(permission) }
    if (!online) {
        Notice("声デザインにはサーバーへの接続が必要です。")
        return
    }
    if (permission != accepted) {
        Notice("権限が更新されました。候補を破棄しました。")
        TextButton({ accepted = permission }) { Text("再確認") }
        return
    }
    key(client, client.scope, accepted) {
        Load(client, accepted, fetch = {
            if (!characterFeatures(client.get("/api/capabilities"), client.userId).voice) throw RequestError(403)
            val response = client.get("/api/characters/manage")
            if (response.offline || client.permissionRevision.value != accepted) throw RequestError(403)
            val data = response.obj()
            if (!data.flag("success")) throw ProtocolError()
            data.rows("characters").map { it.required("id") to it.required("name") }
        }) { options ->
            var id by remember { mutableStateOf("") }
            Column(Modifier.fillMaxSize()) {
                OptionPicker("キャラクター", id, listOf("" to "未選択") + options) { id = it }
                if (id.isNotBlank()) key(id) {
                    val session = remember(client, id) { DesignSession(client, id) }
                    Load(session, fetch = { session.verify() }) { initial -> DesignEditor(session, initial) }
                }
            }
        }
    }
}

@Composable
private fun DesignEditor(session: DesignSession, initial: JSONObject) {
    var current by remember { mutableStateOf(initial) }
    val scope = rememberCoroutineScope()
    val parameters = initial.optJSONObject("voice_parameters")
    var voice by remember { mutableStateOf(parameters?.stringOrNull("voice_caption") ?: "明るく高めで、澄んだアニメ声。") }
    var style by remember { mutableStateOf(parameters?.opt("style_caption") as? String ?: "元気よく、軽快に話す。") }
    var text by remember { mutableStateOf("こんにちは。今日はどんな一日だった？") }
    var seedText by remember { mutableStateOf(parameters?.opt("seed")?.toString()?.toIntOrNull()
        ?.takeIf { it >= 0 }?.toString() ?: "101") }
    var countText by remember { mutableStateOf("4") }
    val draft = DesignDraft(voice, style, text, seedText.toIntOrNull(), countText.toIntOrNull())
    var takes by remember(draft) { mutableStateOf<List<DesignTake>>(emptyList()) }
    var selected by remember(draft) { mutableStateOf<DesignTake?>(null) }
    var active by remember { mutableStateOf<Job?>(null) }
    var status by remember(draft) { mutableStateOf("") }
    var confirm by remember(draft) { mutableStateOf(false) }
    val idle = active == null
    LifecycleResumeEffect(session) {
        onPauseOrDispose {
            active?.cancel()
            if (active != null) status = "操作中断・保存結果未確認"
        }
    }
    fun run(block: suspend () -> Unit) {
        if (active != null) return
        val job = scope.launch(start = CoroutineStart.LAZY) {
            try {
                block()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                status = failureMessage(e)
            } finally { active = null }
        }
        active = job
        job.start()
    }
    Sheet {
        Section("Irodori-TTS v5 Small（RF）")
        Choices {
            OutlinedButton({
                voice = "明るく高めで、透明感のあるアニメ声。"
                style = "元気よく、軽快に話す。"
            }, enabled = idle) { Text("明るい少女") }
            OutlinedButton({
                voice = "高く丸く、少し鼻に響く小動物風の声。"
                style = "語尾を柔らかく伸ばす。"
            }, enabled = idle) { Text("小動物風") }
            OutlinedButton({
                voice = "低めで澄んだ落ち着いた声。"
                style = "淡々と、短い間を置いて話す。"
            }, enabled = idle) { Text("クール") }
        }
        TextFieldLine("声質", voice, { voice = it }, 4, idle)
        TextFieldLine("演技・話し方", style, { style = it }, 3, idle)
        TextFieldLine("試聴台詞", text, { text = it }, 3, idle)
        TextFieldLine("開始Seed", seedText, { seedText = it }, 1, idle)
        TextFieldLine("候補数（1～8）", countText, { countText = it }, 1, idle)
        if (!draft.valid) Notice("声質と台詞は必須です。各欄は1,000文字以内、候補数は1～8、Seedは0～2147483647の範囲です。")
        Choices {
            OutlinedButton({ seedText = Random.nextInt(0, Int.MAX_VALUE - 8).toString() },
                enabled = idle) { Text("ランダムSeed") }
            Button({
                takes = emptyList()
                selected = null
                run {
                    session.generate(draft, { index -> status = "生成中 " + index + "/" + draft.count }) {
                        takes = takes + it
                        selected = it
                    }
                    status = "生成完了"
                }
            }, enabled = idle && draft.valid) { Text("候補を生成") }
            if (!idle) OutlinedButton({
                active?.cancel()
                status = "受信を停止しました。"
            }) { Text("停止") }
        }
        if (status.isNotBlank()) Notice(status)
        Section("候補の比較")
        if (takes.isEmpty()) Notice("候補はまだありません。")
        takes.forEach { take ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RadioButton(selected === take, { selected = take }, enabled = idle)
                Text("Seed " + take.seed, Modifier.weight(1f))
                OutlinedButton({
                    run {
                        session.verify()
                        playVoiceSample(take.wav, session.id)
                    }
                }, enabled = idle) { Text("試聴") }
            }
        }
        Button({ confirm = true }, enabled = idle && selected != null) { Text("声質・演技・Seedを保存") }
    }
    if (confirm) Confirm("声デザインを設定しますか？", "参照音声から選択した声に切り替えますか？",
        "設定", { confirm = false }) {
        val take = selected
        if (take != null) run {
            current = session.save(current, take)
            status = "声デザインを保存しました。"
        }
    }
}
