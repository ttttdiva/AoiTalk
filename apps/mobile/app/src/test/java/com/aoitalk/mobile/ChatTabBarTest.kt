package com.aoitalk.mobile

import org.junit.Assert.assertEquals
import org.junit.Test

class ChatTabBarTest {
    @Test fun keyboardCoversMeasuredTabsBeforeMovingInputInBothDirections() {
        for (bars in listOf(0, 24, 96)) {
            for (height in listOf(53, 81, 159)) {
                val frames = (0..400) + (400 downTo 0)
                for (ime in frames) {
                    val tab = visibleTabHeight(height, ime, bars)
                    val inputBottomInset = maxOf(ime, bars) + tab
                    assertEquals(maxOf(bars + height, ime), inputBottomInset)
                }
            }
        }
    }
}
