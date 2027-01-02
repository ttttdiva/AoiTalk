package com.aoitalk.mobile

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.aoitalk.mobile.docs.decodePicture
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayOutputStream

@RunWith(AndroidJUnit4::class)
class PictureDecodeTest {
    private fun png(width: Int, height: Int): ByteArray {
        val image = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        return try {
            ByteArrayOutputStream().use { buffer ->
                check(image.compress(Bitmap.CompressFormat.PNG, 100, buffer))
                buffer.toByteArray()
            }
        } finally { image.recycle() }
    }

    @Test fun authenticatedImageShowsAsBothThumbnailAndPreview() {
        val bytes = png(1024, 1024)
        for ((mini, size) in listOf(true to 256, false to 1024)) {
            val result = decodePicture(mini) { options ->
                assertTrue(options.inSampleSize >= 1)
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, options)
            }
            assertEquals(size, requireNotNull(result).width)
            assertEquals(size, result.height)
        }
    }

    @Test fun cachedSourceIsRewoundBeforeDecodingTheScaledPortrait() {
        val stream = png(800, 3200).inputStream()
        var rewinds = 0
        val result = decodePicture(false) { options ->
            if (!options.inJustDecodeBounds) {
                rewinds++
                stream.reset()
            }
            BitmapFactory.decodeStream(stream, null, options)
        }
        assertEquals(1, rewinds)
        assertEquals(400, requireNotNull(result).width)
        assertEquals(1600, result.height)
    }

    @Test fun malformedPreviewStopsAtBoundsWithoutAllocatingPixels() {
        var reads = 0
        val bad = byteArrayOf(1, 2, 3)
        assertNull(decodePicture(false) { options ->
            reads++
            assertTrue(options.inJustDecodeBounds)
            BitmapFactory.decodeByteArray(bad, 0, bad.size, options)
        })
        assertEquals(1, reads)
    }
}
