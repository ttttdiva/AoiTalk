package com.aoitalk.mobile.tts

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Low-latency 24kHz mono PCM16 AudioTrack player for chibi-tts with transient audio focus
 * management and instant interruption support.
 */
internal class ChibiAudioPlayer(private val context: Context) {

    private val audioManager: AudioManager? =
        context.applicationContext.getSystemService(Context.AUDIO_SERVICE) as? AudioManager

    private val lock = Any()
    @Volatile private var currentTrack: AudioTrack? = null
    @Volatile private var focusRequest: AudioFocusRequest? = null
    private val cancelled = AtomicBoolean(false)

    private val speechAttributes: AudioAttributes = AudioAttributes.Builder()
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
        .setUsage(AudioAttributes.USAGE_MEDIA)
        .build()

    fun stop() {
        cancelled.set(true)
        synchronized(lock) {
            currentTrack?.let { track ->
                runCatching {
                    if (track.playState == AudioTrack.PLAYSTATE_PLAYING) {
                        track.pause()
                    }
                    track.flush()
                    track.stop()
                }
            }
            abandonFocusLocked()
        }
    }

    suspend fun playPcm16(pcm16: ByteArray, sampleRate: Int = CHIBI_SAMPLE_RATE) {
        if (pcm16.isEmpty()) return
        withContext(Dispatchers.IO) {
            cancelled.set(false)
            currentCoroutineContext().ensureActive()

            val minBuf = AudioTrack.getMinBufferSize(
                sampleRate,
                AudioFormat.CHANNEL_OUT_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
            ).coerceAtLeast(4096)
            val bufferSize = maxOf(minBuf, sampleRate * 2 / 5) // ~200ms buffer for smooth playback

            val format = AudioFormat.Builder()
                .setSampleRate(sampleRate)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                .build()

            val track = AudioTrack.Builder()
                .setAudioAttributes(speechAttributes)
                .setAudioFormat(format)
                .setBufferSizeInBytes(bufferSize)
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build()

            synchronized(lock) {
                currentTrack = track
                requestFocusLocked()
            }

            try {
                if (cancelled.get()) return@withContext
                track.play()
                val chunkBytes = 4096
                var offset = 0
                while (offset < pcm16.size && !cancelled.get()) {
                    currentCoroutineContext().ensureActive()
                    val count = minOf(chunkBytes, pcm16.size - offset)
                    val written = track.write(pcm16, offset, count, AudioTrack.WRITE_BLOCKING)
                    if (written <= 0) break
                    offset += written
                }
                if (!cancelled.get()) {
                    // Drain final frames cleanly before releasing.
                    runCatching { track.stop() }
                }
            } finally {
                synchronized(lock) {
                    if (currentTrack === track) {
                        currentTrack = null
                    }
                    abandonFocusLocked()
                }
                runCatching { track.release() }
            }
        }
    }

    private fun requestFocusLocked() {
        val am = audioManager ?: return
        if (focusRequest != null) return
        val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
            .setAudioAttributes(speechAttributes)
            .setOnAudioFocusChangeListener { change ->
                if (change == AudioManager.AUDIOFOCUS_LOSS || change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT) {
                    stop()
                }
            }
            .build()
        focusRequest = req
        runCatching { am.requestAudioFocus(req) }
    }

    private fun abandonFocusLocked() {
        val am = audioManager ?: return
        val req = focusRequest ?: return
        focusRequest = null
        runCatching { am.abandonAudioFocusRequest(req) }
    }
}
