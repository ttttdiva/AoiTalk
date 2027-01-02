package com.aoitalk.mobile.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AttachmentImageSizeTest {
    @Test fun unknownDimensionsUseCompactPlaceholderWithinBounds() {
        val defaultFrame = attachmentImageSize(null, null)
        assertEquals(200f, defaultFrame.widthDp, 0.01f)
        assertEquals(150f, defaultFrame.heightDp, 0.01f)
        assertFalse(defaultFrame.cropped)

        val narrow = attachmentImageSize(0, 100, maxWidthDp = 160f, maxHeightDp = 120f)
        assertEquals(160f, narrow.widthDp, 0.01f)
        assertEquals(120f, narrow.heightDp, 0.01f)
    }

    @Test fun normalImagesKeepNaturalAspectRatioInsideMaxBounds() {
        val landscape = attachmentImageSize(1600, 900, maxWidthDp = 260f, maxHeightDp = 320f)
        assertEquals(260f, landscape.widthDp, 0.01f)
        assertEquals(146.25f, landscape.heightDp, 0.01f)
        assertFalse(landscape.cropped)

        val portrait = attachmentImageSize(900, 1600, maxWidthDp = 260f, maxHeightDp = 320f)
        assertEquals(180f, portrait.widthDp, 0.01f)
        assertEquals(320f, portrait.heightDp, 0.01f)
        assertFalse(portrait.cropped)

        val square = attachmentImageSize(1024, 1024, maxWidthDp = 260f, maxHeightDp = 320f)
        assertEquals(260f, square.widthDp, 0.01f)
        assertEquals(260f, square.heightDp, 0.01f)
        assertFalse(square.cropped)
    }

    @Test fun extremeAspectRatiosAreClampedAndCropped() {
        val wide = attachmentImageSize(5000, 100, maxWidthDp = 260f, maxHeightDp = 320f)
        assertTrue(wide.cropped)
        assertEquals(260f, wide.widthDp, 0.01f)
        assertEquals(260f / 3.0f, wide.heightDp, 0.01f)

        val tall = attachmentImageSize(100, 5000, maxWidthDp = 260f, maxHeightDp = 320f)
        assertTrue(tall.cropped)
        assertEquals(320f, tall.heightDp, 0.01f)
        assertEquals(320f * 0.35f, tall.widthDp, 0.01f)
    }
}
