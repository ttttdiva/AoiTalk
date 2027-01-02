package com.aoitalk.mobile.chat

import android.graphics.*
import androidx.core.graphics.withSave
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.*

// Reconstruct the Web composition from its seed, without downloading executable content.
internal fun companionTrack(seed: Int): ByteArray {
    val random = WorkRandom(seed)
    val rate = 24_000
    val beat = 60.0 / (86 + floor(random.next() * 20))
    val tonic = 60 + floor(random.next() * 5)
    val samples = FloatArray(ceil((beat * 16 + 1) * rate).toInt())
    fun pluck(note: Int, start: Double, length: Double, level: Double) {
        val pitch = 2 * PI * 440 * 2.0.pow((tonic + note - 69) / 12)
        val offset = (start * beat * rate).roundToInt()
        val count = min((length * beat * rate).roundToInt(), samples.size - offset)
        repeat(count) { i ->
            val t = i.toDouble() / rate
            val envelope = minOf(1.0, t * 100, (count - i) / 512.0) * exp(-3.2 * t)
            val wave = sin(t * pitch) + .24 * sin(2.004 * t * pitch) + .08 * sin(4 * t * pitch)
            samples[offset+i] = (samples[offset+i] + level * envelope * wave).toFloat()
        }
    }
    val scale = intArrayOf(0,2,4,7,9,12,14,16,19)
    val motif = IntArray(5) { floor(random.next() * 5).toInt() + 2 }
    listOf(listOf(-12,-5,4), listOf(-15,-8,0), listOf(-17,-10,2), listOf(-12,-5,4)).forEachIndexed { bar, chord ->
        val start = bar * 4.0
        chord.forEachIndexed { i, note -> pluck(note, start + i*.5, 2.25, if (i==0) .18 else .09) }
        if (bar == 3) {
            pluck(9, start, 1.0, .23)
            pluck(7, start+1, 1.0, .21)
            pluck(12, start+2, 3.0, .27)
        } else listOf(0.0, .75, 1.0, 2.0, 3.0).forEachIndexed { i, position ->
            val index = motif[i] + when {
                bar == 1 -> -2
                bar == 2 && i >= 3 -> 2
                else -> 0
            }
            pluck(scale[index], start+position, 1.7, if (i == 1) .13 else .24)
        }
    }
    return ByteBuffer.allocate(44 + samples.size*2).order(ByteOrder.LITTLE_ENDIAN).apply {
        put("RIFF".toByteArray()).putInt(capacity()-8).put("WAVEfmt ".toByteArray())
        putInt(16).putShort(1).putShort(1).putInt(rate).putInt(rate*2).putShort(2).putShort(16)
        put("data".toByteArray()).putInt(samples.size*2)
        samples.forEach { putShort((32767 * tanh(it.toDouble())).roundToInt().toShort()) }
    }.array()
}

internal fun companionArt(seed: Int): Bitmap {
    val random = WorkRandom(seed)
    fun int(size: Int) = (random.next() * size).toInt()
    val palettes = listOf(
        "603d7a ff998a ffe4ad 50335c", "314375 9b9ed1 fcd8cc 252b55",
        "825492 ffa6c9 ffedd6 58305e", "142c58 3c67a2 a3dfee 182545",
        "7d4561 fe9952 fff4cc 412a47", "266c75 83bfa9 fff1c1 17425a",
        "825596 e09ab2 ffe4e6 553365", "4c8391 e1c4c8 faf5d4 344760",
    )
    val (sky, mist, light, ink) = palettes[(seed ushr 8) % palettes.size].split(' ').map { Color.parseColor("#$it") }
    val image = Bitmap.createBitmap(900,640,Bitmap.Config.ARGB_8888)
    val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    val x = 320f + int(310)
    val y = 130f + int(120)
    with(Canvas(image)) {
        paint.shader = LinearGradient(0f,0f,0f,640f,intArrayOf(sky,mist,light,sky),floatArrayOf(0f,.4f,.64f,1f),Shader.TileMode.CLAMP)
        drawPaint(paint)
        paint.shader = null
        paint.color = light
        paint.alpha = 38
        drawCircle(x,y,64f,paint)
        paint.alpha = 255
        drawCircle(x,y,47f,paint)
        paint.color = 0x99ffffff.toInt()
        repeat(90) { drawCircle(int(900).toFloat(), int(270).toFloat(), int(3)+.4f, paint) }
        paint.color = ink
        repeat(3) { layer ->
            paint.alpha = 71 + layer*56
            drawPath(Path().apply {
                moveTo(0f,416f)
                repeat(11) { lineTo(it*90f,240+52f*layer+int(80)) }
                lineTo(900f,416f)
                close()
            },paint)
        }
        paint.color = light
        repeat(130) { i ->
            val row = int(224)
            val at = if (i%2!=0) int(900).toFloat() else x+int(90+row)-(90+row)*.5f
            paint.strokeWidth = 1+row/130f
            paint.alpha = if (i%2!=0) 64 else 179
            drawLine(at,416f+row,at+int(52)+4,416f+row,paint)
        }
        paint.color = ink
        paint.strokeWidth = 12f
        paint.style = Paint.Style.STROKE
        drawPath(Path().apply {
            moveTo(-20f,530f); quadTo(135f,340f,86f,210f); quadTo(37f,80f,114f,-10f)
            moveTo(92f,236f); quadTo(150f,160f,291f,146f)
            moveTo(109f,90f); quadTo(181f,38f,226f,38f)
        },paint)
        paint.style = Paint.Style.FILL
        repeat(95) { i ->
            val cx = int(290).toFloat()
            val cy = if (i<45) 16f+int(88) else 135f+int(64)+(250-cx)*.24f
            withSave {
                translate(cx,cy)
                rotate(int(90).toFloat())
                val scale = .4f+int(10)/10f
                scale(scale,scale)
                paint.color = listOf(0xffffc6d5,0xffff8ba8,0xfffff1eb)[int(3)].toInt()
                repeat(5) {
                    drawOval(-7f,-18f,7f,0f,paint)
                    rotate(72f)
                }
                paint.color=0xffec9d54.toInt()
                drawCircle(0f,0f,3f,paint)
            }
        }
    }
    return image
}
