package com.aoitalk.mobile

import androidx.compose.material3.ColorScheme
import androidx.compose.ui.graphics.Color
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow

class ThemeTest {
    private fun linear(channel: Float): Double =
        if (channel <= 0.03928f) channel / 12.92 else ((channel + 0.055) / 1.055).pow(2.4)

    private fun relativeLuminance(color: Color): Double =
        0.2126 * linear(color.red) + 0.7152 * linear(color.green) + 0.0722 * linear(color.blue)

    private fun contrastRatio(a: Color, b: Color): Double {
        val la = relativeLuminance(a)
        val lb = relativeLuminance(b)
        return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)
    }

    private fun isBlueCyanFamily(color: Color): Boolean =
        color.blue >= color.red && color.blue > color.red + 0.03f

    private fun assertContrast(label: String, fg: Color, bg: Color, minimum: Double) {
        val ratio = contrastRatio(fg, bg)
        assertTrue("$label contrast was ${"%.2f".format(ratio)}:1 (< $minimum:1)", ratio >= minimum)
    }

    private fun assertSchemeReadability(name: String, scheme: ColorScheme, aoi: AoiTalkColors) {
        val surfaces = listOf(
            "background" to scheme.background,
            "surface" to scheme.surface,
            "surfaceVariant" to scheme.surfaceVariant,
            "surfaceContainerLow" to scheme.surfaceContainerLow,
            "surfaceContainerHigh" to scheme.surfaceContainerHigh,
            "surfaceContainerHighest" to scheme.surfaceContainerHighest,
        )
        for ((surfaceName, surface) in surfaces) {
            assertContrast("$name onSurface on $surfaceName", scheme.onSurface, surface, 4.5)
            assertContrast("$name onSurfaceVariant on $surfaceName", scheme.onSurfaceVariant, surface, 4.5)
            assertContrast("$name primary on $surfaceName", scheme.primary, surface, 4.5)
            assertContrast("$name error on $surfaceName", scheme.error, surface, 4.5)
            assertContrast("$name success on $surfaceName", aoi.success, surface, 4.5)
            assertContrast("$name warning on $surfaceName", aoi.warning, surface, 4.5)
            assertContrast("$name outline on $surfaceName", scheme.outline, surface, 3.0)
        }
        assertContrast("$name onPrimary on primary", scheme.onPrimary, scheme.primary, 4.5)
        assertContrast("$name onPrimaryContainer on primaryContainer", scheme.onPrimaryContainer, scheme.primaryContainer, 4.5)
        assertContrast("$name onSecondary on secondary", scheme.onSecondary, scheme.secondary, 4.5)
        assertContrast("$name onSecondaryContainer on secondaryContainer", scheme.onSecondaryContainer, scheme.secondaryContainer, 4.5)
        assertContrast("$name onTertiary on tertiary", scheme.onTertiary, scheme.tertiary, 4.5)
        assertContrast("$name onTertiaryContainer on tertiaryContainer", scheme.onTertiaryContainer, scheme.tertiaryContainer, 4.5)
        assertContrast("$name onError on error", scheme.onError, scheme.error, 4.5)
        assertContrast("$name onErrorContainer on errorContainer", scheme.onErrorContainer, scheme.errorContainer, 4.5)
        assertContrast("$name onActionContainer on actionContainer", aoi.onActionContainer, aoi.actionContainer, 4.5)
        assertContrast("$name onChipSelected on chipSelected", aoi.onChipSelectedContainer, aoi.chipSelectedContainer, 4.5)
        assertContrast("$name onSuccess on success", aoi.onSuccess, aoi.success, 4.5)
        assertContrast("$name onSuccessContainer on successContainer", aoi.onSuccessContainer, aoi.successContainer, 4.5)
        assertContrast("$name onWarning on warning", aoi.onWarning, aoi.warning, 4.5)
        assertContrast("$name onWarningContainer on warningContainer", aoi.onWarningContainer, aoi.warningContainer, 4.5)
        assertContrast("$name onDanger on danger", aoi.onDanger, aoi.danger, 4.5)
        assertContrast("$name onDangerContainer on dangerContainer", aoi.onDangerContainer, aoi.dangerContainer, 4.5)
        assertContrast("$name onSelectedDay on selectedDay", aoi.onSelectedDayContainer, aoi.selectedDayContainer, 4.5)
    }

    @Test
    fun darkPaletteUsesDeepBlueSurfacesCyanAccentsAndReadableContrast() {
        assertTrue("dark background must be blue-tinted dark", isBlueCyanFamily(night.background))
        assertTrue("dark surface must be blue-tinted dark", isBlueCyanFamily(night.surface))
        assertTrue("dark surfaceContainerHigh must be blue-tinted", isBlueCyanFamily(night.surfaceContainerHigh))
        assertTrue("dark primary must be blue/cyan", isBlueCyanFamily(night.primary))
        assertTrue("dark primary must not lean purple", night.primary.green > night.primary.red)
        assertTrue("dark secondary must be blue/cyan", isBlueCyanFamily(night.secondary))
        assertTrue("dark actionContainer must be blue", isBlueCyanFamily(DarkAoiTalkColors.actionContainer))
        assertTrue("dark navSelected must be blue/cyan", isBlueCyanFamily(DarkAoiTalkColors.navSelected))
        assertSchemeReadability("dark", night, DarkAoiTalkColors)
    }

    @Test
    fun lightPaletteUsesBlueCyanAccentsAndReadableContrast() {
        assertTrue("light primary must be blue/cyan", isBlueCyanFamily(day.primary))
        assertTrue("light primary must not lean purple", day.primary.green > day.primary.red)
        assertTrue("light secondary must be blue/cyan", isBlueCyanFamily(day.secondary))
        assertTrue("light actionContainer must be blue", isBlueCyanFamily(LightAoiTalkColors.actionContainer))
        assertSchemeReadability("light", day, LightAoiTalkColors)
    }

    @Test
    fun semanticStatusColorsRemainDistinctFromBlueAccents() {
        for ((label, aoi) in listOf("dark" to DarkAoiTalkColors, "light" to LightAoiTalkColors)) {
            assertTrue("$label success must be green-dominant", aoi.success.green > aoi.success.red && aoi.success.green > aoi.success.blue)
            assertTrue("$label warning must be warm amber", aoi.warning.red > aoi.warning.blue && aoi.warning.green > aoi.warning.blue)
            assertTrue("$label danger must be red-dominant", aoi.danger.red > aoi.danger.green && aoi.danger.red > aoi.danger.blue)
        }
    }
}
