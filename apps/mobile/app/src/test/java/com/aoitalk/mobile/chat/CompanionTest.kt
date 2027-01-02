package com.aoitalk.mobile.chat

import com.aoitalk.mobile.ProtocolError
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class CompanionTest {
    @Test fun only113KeepsTheSameModelAcrossTabs() {
        val model = CompanionTab.Model3d
        val front = CompanionTab.Front
        val life = CompanionTab.Life
        assertEquals(ROOM_PAGE, companionPage(model, model, ROOM_PAGE))
        assertEquals(ROOM_PAGE, companionPage(life, model, ROOM_PAGE))
        assertEquals("front", companionPage(front, front, ROOM_PAGE))
        assertNull(companionPage(life, front, ROOM_PAGE))
        for (other in model3dPages - ROOM_PAGE) {
            assertEquals(other, companionPage(model, model, other))
            assertNull(companionPage(life, model, other))
        }
        val home = CompanionHome().edit("scene", "plain").edit("weather", "snow")
        assertEquals("plain", JSONObject(roomLook(home, false)).getString("scene"))
        assertEquals("home", JSONObject(roomLook(home, true)).getString("scene"))
        assertEquals("snow", JSONObject(roomLook(home, true)).getString("weather"))
        assertEquals("plain", home.state.getString("scene"))
    }

    @Test fun silentIntervalsAndEmptyTranscriptsAreSkippedAcrossTurns() = runBlocking {
        val clips = mutableListOf(null, " ", " 一つ目 ", null, "二つ目")
        val transcribed = mutableListOf<String>()
        suspend fun turn() = nextCompanionPhrase({ clips.removeAt(0) }, { transcribed += it; it })
        assertEquals("一つ目", turn())
        assertEquals("二つ目", turn())
        assertEquals(listOf(" ", " 一つ目 ", "二つ目"), transcribed)
    }

    @Test fun cancellationDropsAnAlreadyCapturedUtterance() = runBlocking {
        val started = CompletableDeferred<Unit>()
        val result = CompletableDeferred<String>()
        val delivered = mutableListOf<String>()
        val job = launch {
            delivered += nextCompanionPhrase({ "wave" }, { started.complete(Unit); result.await() })
        }
        started.await()
        job.cancel()
        result.complete("遅い結果")
        job.join()
        assertTrue(delivered.isEmpty())
    }

    @Test fun interruptionPreservesActivityAndProgress() {
        val start = 1_800_000_000L
        val home = CompanionHome().advance(start).advance(start + 60000)
        val paused = home.advance(start + 1360000, paused = true)
        assertEquals("write", paused.activity)
        assertEquals(60000L, paused.state.getJSONObject("life").getJSONObject("elapsed").getLong("write"))
        val resumed = paused.advance(start + 1460000)
        assertEquals(160000L, resumed.state.getJSONObject("life").getJSONObject("elapsed").getLong("write"))
    }

    @Test fun settingsRequireAuthenticatedOwnerAndVersion() {
        val payload = JSONObject("""{"companion_owner":"a","settings":{"companion_rooms":{"hime.home":{
          "revision":4,"state":{"scene":"sea","decor":{"desk":{"x":31,"z":53}}}
        }}}}""")
        assertNull(CompanionHome.remote(payload, "b"))
        assertNull(CompanionHome.remote(JSONObject(), "a"))
        val prior = CompanionHome.remote(payload,"a")!!
        val local = prior.edit("scene", "night")
        assertEquals("sea", prior.state.getString("scene"))
        assertTrue(CompanionHome.parse(local.local(), true).dirty)
        val patch = local.patch("a")
        assertEquals(4L, patch.getLong("expected_companion_revision"))
        assertEquals("a", patch.getString("expected_companion_owner"))
        assertEquals(31, patch.getJSONObject("companion_rooms").getJSONObject(HOME_ID)
            .getJSONObject("state").getJSONObject("decor").getJSONObject("desk").getInt("x"))
        assertThrows(ProtocolError::class.java) {
            CompanionHome.parse(JSONObject().put("revision",0).put("state",JSONObject()))
        }
    }

    @Test fun generatedWorksAreStableAndPlayable() {
        val start = 1725838000000L
        val home = CompanionHome().advance(start,choose="music").advance(start+480000L)
        val works = home.state.getJSONObject("life").getJSONArray("works")
        assertEquals(1, works.length())
        assertEquals("music-1725838480000", works.getJSONObject(0).getString("id"))
        val seed = works.getJSONObject(0).getInt("seed")
        val wav = companionTrack(seed)
        assertEquals("RIFF", String(wav,0,4))
        assertTrue(wav.size > 400000)
        assertArrayEquals(wav, companionTrack(seed))
    }

    @Test fun twoDevicesKeepNewWorksAndRespectRemovals() {
        val base = CompanionHome().advance(500000000, finish="music").state
        val saved = CompanionHome(base, 1)
        val mine = saved.advance(500000100, finish="music").edit("gift","flower")
        val theirs = CompanionHome().advance(500000200, finish="draw").edit("scene","sea")
        val restored = CompanionHome.parse(mine.local(), true)
        val merged = restored.reconcile(CompanionHome(theirs.state, 2))!!
        assertEquals(2L, merged.revision)
        assertEquals("sea", merged.state.getString("scene"))
        assertEquals("flower", merged.state.getString("gift"))
        val works = merged.state.getJSONObject("life").getJSONArray("works")
        assertEquals(2, works.length())
        assertEquals("draw-500000200", works.getJSONObject(0).getString("id"))
        assertEquals("music-500000100", works.getJSONObject(1).getString("id"))
    }

    @Test fun roomPageReportsTouchesWithHerAnswer() {
        val event = lifeEvent("""{"type":"touch","part":"head","reaction":"accept",
            "reply":{"mood":"happy","gesture":"pet","text":"へへ","strength":0.8}}""") as LifeEvent.Touch
        assertEquals("head", event.record.getString("part"))
        assertEquals(Cue("へへ", "pet", mood = "happy", strength = .8), event.reply)
        val hand = lifeEvent("""{"type":"touch","part":"hand","reaction":"accept","reply":{"gesture":"highfive"}}""") as LifeEvent.Touch
        assertEquals("invite", hand.reply.gesture)
        assertEquals(LifeEvent.Use("sofa"), lifeEvent("""{"type":"use","item":"sofa"}"""))
        assertNull(lifeEvent("""{"type":"touch"}"""))
        assertNull(lifeEvent("nonsense"))
    }

    @Test fun onlyTheSpokenWordsOfHerAnswerAreShown() {
        fun line(id: String, role: String, text: String, client: String? = null, failed: Boolean = false) =
            Line(id, role, text, "", clientId = client, failed = failed)
        val before = listOf(line("1", "assistant", "前の返事"), line("2", "user", "ねえ", "mine"))
        assertNull(answerTo(before, "mine"))
        assertNull(answerTo(before + line("3", "assistant", "別の返事"), "other"))
        assertEquals("うん、なあに？", answerTo(before + line("3", "assistant", "*顔を上げる*\n**うん**、なあに？"), "mine"))
        assertThrows(DeliveryError::class.java) { answerTo(before + line("3", "assistant", "エラー", failed = true), "mine") }
        assertEquals("うなずく", spoken("*うなずく*"))
        assertTrue(Cue("うん", "nod", felt = true).page(false, false).getBoolean("felt"))
    }

    @Test fun onlyFinishedSentencesOfAGrowingAnswerAreSaid() {
        assertEquals(emptyList<String>(), finishedSentences("やっほ"))
        assertEquals(emptyList<String>(), finishedSentences("えっ！"))
        assertEquals(listOf("えっ！？"), finishedSentences("えっ！？ほん"))
        assertEquals(listOf("やっほー！"), finishedSentences("やっほー！", settled = true))
        assertEquals(listOf("やっほー！"), finishedSentences("やっほー！ *手を振"))
        assertEquals(emptyList<String>(), finishedSentences("*手を振る！*", settled = true))
        assertEquals(listOf("やっほー！", "今日は？", "うん"), sentences("やっほー！今日は？\nうん"))
    }

    @Test fun answersReachTheRoomPageInItsOwnWords() {
        val invited = Cue("はいっ、ここ！", "invite").page(attending = false, watching = false)
        assertEquals("highfive", invited.getString("gesture"))
        assertTrue(invited.getBoolean("inviting"))
        assertTrue(invited.getBoolean("attending"))
        val quiet = Cue().page(attending = false, watching = true)
        assertEquals("none", quiet.getString("gesture"))
        assertFalse(quiet.getBoolean("attending"))
        assertTrue(quiet.getBoolean("watching"))
        assertEquals("shy", Cue("わっ", "touched", mood = "shy").page(false, false).getString("mood"))
    }

    @Test fun ttsOnlyUsesUniqueCanonicalOrUnambiguousDisplayName() {
        val plain = Character("legacy", "鳴花 ヒメ", "")
        val canonical = Character("ＭＥＩＫＡ_Hi-me", "別衣装", "")
        assertEquals(canonical.slug, companionVoiceSlug(listOf(plain, canonical)))
        assertNull(companionVoiceSlug(listOf(canonical, canonical.copy(slug = "meika-hime"))))
        assertNull(companionVoiceSlug(listOf(plain, plain.copy(slug = "other"))))
        assertEquals("legacy", companionVoiceSlug(listOf(plain)))
        assertNull(companionVoiceSlug(listOf(plain.copy(slug = ""))))
    }

    @Test fun strongJoyCanBloomWithoutAHighFive() {
        val cue = previewReply("大成功！", "write", 0)
        assertTrue(cue.bloom)
        assertEquals("happy", cue.gesture)
        assertFalse(previewReply("ただいま", "write", 0).bloom)
    }

    @Test fun silentCueAndHighFiveAreDistinct() {
        assertEquals("",previewReply("静かにして", "rest",0).text)
        assertEquals("invite",previewReply("公開した", "draw",0).gesture)
    }

    @Test fun tellingKeepsListenCueUntilVoiceArrivesAndSignalsSaid() = runBlocking {
        assertEquals(6_000L, TELL_EARLY_MS)
        val rest = Channel<String>(Channel.UNLIMITED)
        rest.trySend("やっほー！")
        rest.close()
        val gate = CompletableDeferred<ByteArray>()
        var currentCue = Cue("", "listen")
        val cues = mutableListOf<Cue>()
        val said = mutableListOf<Boolean>()
        val played = mutableListOf<String>()
        val job = launch {
            runTelling(
                rest = rest,
                firstSentence = "やっほー！",
                speaksAnswers = true,
                earlyMs = 5_000L,
                finishDelayMs = 10L,
                synthesize = { gate.await() },
                play = { text, _ -> played.add(text) },
                onCue = { currentCue = it; cues.add(it) },
                onSaid = { said.add(it) },
            )
        }
        kotlinx.coroutines.delay(50)
        // 1文目の声が届くまでは listen のまま消えない
        assertEquals("listen", currentCue.gesture)
        assertTrue(cues.isEmpty())
        gate.complete(byteArrayOf(1, 2, 3))
        job.join()
        assertEquals(listOf("やっほー！"), played)
        assertEquals(Cue("やっほー！", "nod", felt = true, voiced = true), cues.first())
        assertTrue(cues.first().page(false, false).getBoolean("voiced"))
        assertEquals(listOf(false), said)
        assertEquals(Cue(), currentCue)
    }

    @Test fun tellingRevivesCaptionOnlyWithoutRepeatingGestureWhenVoiceArrivesLate() = runBlocking {
        val rest = Channel<String>(Channel.UNLIMITED)
        rest.trySend("お待たせ！")
        rest.close()
        val gate = CompletableDeferred<ByteArray>()
        val cues = mutableListOf<Cue>()
        val said = mutableListOf<Boolean>()
        val played = mutableListOf<String>()
        val earlyShown = CompletableDeferred<Unit>()
        val job = launch {
            runTelling(
                rest = rest,
                firstSentence = "お待たせ！",
                speaksAnswers = true,
                earlyMs = 40L,
                finishDelayMs = 10L,
                synthesize = { gate.await() },
                play = { text, _ -> played.add(text) },
                onCue = { cues.add(it); if (it.text == "お待たせ！" && !it.voiced) earlyShown.complete(Unit) },
                onSaid = { said.add(it) },
            )
        }
        kotlinx.coroutines.withTimeout(2_000) { earlyShown.await() }
        // 遅延後に1文目の字幕が先に出る
        assertEquals(listOf(Cue("お待たせ！", "nod", felt = true, voiced = false)), cues)
        // 遅れて声が届いたら、しぐさは二度出さず字幕だけ声の終わりまで出す
        gate.complete(byteArrayOf(1, 2, 3))
        job.join()
        assertEquals(listOf("お待たせ！"), played)
        val lateCues = cues.filter { it.text == "お待たせ！" }
        assertEquals(2, lateCues.size)
        assertEquals("none", lateCues[1].gesture)
        assertTrue(lateCues[1].voiced)
        assertTrue(lateCues[1].page(false, false).optBoolean("captionOnly", false))
        assertEquals(listOf(false), said)
        assertEquals(Cue(), cues.last())
    }

    @Test fun thinkingStaysTrueUntilFirstCaptionAndClearsOnStopOrFailure() = runBlocking {
        assertTrue(isFrontThinking(asking = true, expecting = false, tellingWaiting = false))
        assertTrue(isFrontThinking(asking = false, expecting = true, tellingWaiting = false))
        assertTrue(isFrontThinking(asking = false, expecting = false, tellingWaiting = true))
        assertFalse(isFrontThinking(asking = false, expecting = false, tellingWaiting = false))

        // ひとこと用の waiting は返事待ちで telling が始まる前だけ true
        assertTrue(isFrontWaiting(asking = true, expecting = false, telling = false))
        assertTrue(isFrontWaiting(asking = false, expecting = true, telling = false))
        assertFalse(isFrontWaiting(asking = false, expecting = true, telling = true))
        assertFalse(isFrontWaiting(asking = false, expecting = false, telling = false))

        // runTelling: 声が届くまで firstCaption は呼ばれず、1文目が出た瞬間に false に落ちる
        val rest = Channel<String>(Channel.UNLIMITED)
        rest.trySend("おはよう！")
        rest.close()
        val gate = CompletableDeferred<ByteArray>()
        var tellingWaiting = true
        val job = launch {
            try {
                runTelling(
                    rest = rest,
                    firstSentence = "おはよう！",
                    speaksAnswers = true,
                    earlyMs = 5_000L,
                    finishDelayMs = 10L,
                    synthesize = { gate.await() },
                    play = { _, _ -> },
                    onCue = { if (it.text.isNotBlank()) tellingWaiting = false },
                    onSaid = {},
                )
            } finally {
                tellingWaiting = false
            }
        }
        kotlinx.coroutines.delay(50)
        assertTrue(tellingWaiting)
        assertTrue(isFrontThinking(asking = false, expecting = false, tellingWaiting = tellingWaiting))
        gate.complete(byteArrayOf(1, 2, 3))
        job.join()
        assertFalse(tellingWaiting)
        assertFalse(isFrontThinking(asking = false, expecting = false, tellingWaiting = tellingWaiting))
    }

    @Test fun thinkingClearsWhenTellingIsCancelledOrVoiceFails() = runBlocking {
        val rest = Channel<String>(Channel.UNLIMITED)
        rest.trySend("失敗するよ")
        rest.close()
        var tellingWaiting = true
        val job = launch {
            try {
                runTelling(
                    rest = rest,
                    firstSentence = "失敗するよ",
                    speaksAnswers = true,
                    earlyMs = 5_000L,
                    finishDelayMs = 10L,
                    synthesize = { error("voice failed") },
                    play = { _, _ -> },
                    onCue = { if (it.text.isNotBlank()) tellingWaiting = false },
                    onSaid = {},
                )
            } catch (_: IllegalStateException) {
            } finally {
                tellingWaiting = false
            }
        }
        job.join()
        assertFalse(tellingWaiting)
    }
}
