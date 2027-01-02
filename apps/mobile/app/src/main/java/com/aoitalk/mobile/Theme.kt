package com.aoitalk.mobile

import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.ReadOnlyComposable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color

/**
 * Semantic color tokens shared across all Native Mobile screens.
 *
 * Keeps dark and light themes unified around deep blue / sky-cyan palettes while
 * preserving clear hue separation for semantic meanings (success, warning, danger, info).
 */
@Immutable
internal data class AoiTalkColors(
    val actionContainer: Color,
    val onActionContainer: Color,
    val navSelected: Color,
    val navIndicator: Color,
    val deskAccent: Color,
    val toolbarSurface: Color,
    val chipSelectedContainer: Color,
    val onChipSelectedContainer: Color,
    val chipContainer: Color,
    val success: Color,
    val onSuccess: Color,
    val successContainer: Color,
    val onSuccessContainer: Color,
    val warning: Color,
    val onWarning: Color,
    val warningContainer: Color,
    val onWarningContainer: Color,
    val danger: Color,
    val onDanger: Color,
    val dangerContainer: Color,
    val onDangerContainer: Color,
    val info: Color,
    val onInfo: Color,
    val infoContainer: Color,
    val onInfoContainer: Color,
    val folderTint: Color,
    val folderContainer: Color,
    val fileTint: Color,
    val fileContainer: Color,
    val todayAccent: Color,
    val selectedDayContainer: Color,
    val onSelectedDayContainer: Color,
    val sundayAccent: Color,
    val saturdayAccent: Color,
    val mediaStage: Color,
    val mediaStageText: Color,
    val mediaStageScrim: Color,
    val mediaStageBar: Color,
)

internal val DarkAoiTalkColors = AoiTalkColors(
    actionContainer = Color(0xFF0E74C0),
    onActionContainer = Color(0xFFFFFFFF),
    navSelected = Color(0xFF5CC8FF),
    navIndicator = Color(0xFF143554),
    deskAccent = Color(0xFF67D4FF),
    toolbarSurface = Color(0xFF0F1828),
    chipSelectedContainer = Color(0xFF123E63),
    onChipSelectedContainer = Color(0xFFD9F1FF),
    chipContainer = Color(0xFF1B2A42),
    success = Color(0xFF4ADE80),
    onSuccess = Color(0xFF042B14),
    successContainer = Color(0xFF123A2A),
    onSuccessContainer = Color(0xFFC6F6D5),
    warning = Color(0xFFFBBF24),
    onWarning = Color(0xFF332100),
    warningContainer = Color(0xFF3D2D0D),
    onWarningContainer = Color(0xFFFDE68A),
    danger = Color(0xFFFF7A85),
    onDanger = Color(0xFF450811),
    dangerContainer = Color(0xFF591824),
    onDangerContainer = Color(0xFFFFD6DA),
    info = Color(0xFF5CC8FF),
    onInfo = Color(0xFF042338),
    infoContainer = Color(0xFF123E63),
    onInfoContainer = Color(0xFFD9F1FF),
    folderTint = Color(0xFFFBBF24),
    folderContainer = Color(0xFF1B2A3E),
    fileTint = Color(0xFF5CC8FF),
    fileContainer = Color(0xFF132238),
    todayAccent = Color(0xFF38D9FF),
    selectedDayContainer = Color(0xFF164770),
    onSelectedDayContainer = Color(0xFFE6F4FF),
    sundayAccent = Color(0xFFFF8590),
    saturdayAccent = Color(0xFF6CCBFF),
    mediaStage = Color(0xFF060B14),
    mediaStageText = Color(0xFFE8F1FB),
    mediaStageScrim = Color(0xB3060B14),
    mediaStageBar = Color(0xFF0D1626),
)

internal val LightAoiTalkColors = AoiTalkColors(
    actionContainer = Color(0xFF0161A8),
    onActionContainer = Color(0xFFFFFFFF),
    navSelected = Color(0xFF015DA1),
    navIndicator = Color(0xFFD1EEFA),
    deskAccent = Color(0xFF015DA1),
    toolbarSurface = Color(0xFFEFF5FC),
    chipSelectedContainer = Color(0xFFCBE8FF),
    onChipSelectedContainer = Color(0xFF002D52),
    chipContainer = Color(0xFFE3EFFA),
    success = Color(0xFF106B39),
    onSuccess = Color(0xFFFFFFFF),
    successContainer = Color(0xFFD1F5DF),
    onSuccessContainer = Color(0xFF06381C),
    warning = Color(0xFF8A4E00),
    onWarning = Color(0xFFFFFFFF),
    warningContainer = Color(0xFFFDECC8),
    onWarningContainer = Color(0xFF3B2100),
    danger = Color(0xFFB51F2E),
    onDanger = Color(0xFFFFFFFF),
    dangerContainer = Color(0xFFFFDAD9),
    onDangerContainer = Color(0xFF410008),
    info = Color(0xFF015DA1),
    onInfo = Color(0xFFFFFFFF),
    infoContainer = Color(0xFFCBE8FF),
    onInfoContainer = Color(0xFF002D52),
    folderTint = Color(0xFF9A5B00),
    folderContainer = Color(0xFFE5EFFA),
    fileTint = Color(0xFF015DA1),
    fileContainer = Color(0xFFE5EFFA),
    todayAccent = Color(0xFF015DA1),
    selectedDayContainer = Color(0xFFC8E6FF),
    onSelectedDayContainer = Color(0xFF002D52),
    sundayAccent = Color(0xFFB51F2E),
    saturdayAccent = Color(0xFF015DA1),
    mediaStage = Color(0xFF060B14),
    mediaStageText = Color(0xFFE8F1FB),
    mediaStageScrim = Color(0xB3060B14),
    mediaStageBar = Color(0xFF0D1626),
)

internal val LocalAoiTalkColors = staticCompositionLocalOf { DarkAoiTalkColors }

internal val MaterialTheme.aoiColors: AoiTalkColors
    @Composable
    @ReadOnlyComposable
    get() = LocalAoiTalkColors.current

internal val night: ColorScheme = darkColorScheme(
    primary = Color(0xFF5CC8FF),
    onPrimary = Color(0xFF042338),
    primaryContainer = Color(0xFF123E63),
    onPrimaryContainer = Color(0xFFD9F1FF),
    inversePrimary = Color(0xFF0B69A3),
    secondary = Color(0xFF38BDF8),
    onSecondary = Color(0xFF04263A),
    secondaryContainer = Color(0xFF143554),
    onSecondaryContainer = Color(0xFFD6EEFF),
    tertiary = Color(0xFF4DD9C0),
    onTertiary = Color(0xFF042B24),
    tertiaryContainer = Color(0xFF113B3B),
    onTertiaryContainer = Color(0xFFC6F7ED),
    background = Color(0xFF0B1220),
    onBackground = Color(0xFFE6F1FF),
    surface = Color(0xFF121C2E),
    onSurface = Color(0xFFE6F1FF),
    surfaceVariant = Color(0xFF1B2A42),
    onSurfaceVariant = Color(0xFFA3BCD9),
    surfaceTint = Color(0xFF5CC8FF),
    inverseSurface = Color(0xFFDCEAF8),
    inverseOnSurface = Color(0xFF101B2C),
    error = Color(0xFFFF7A85),
    onError = Color(0xFF450811),
    errorContainer = Color(0xFF591824),
    onErrorContainer = Color(0xFFFFD6DA),
    outline = Color(0xFF5B7CA3),
    outlineVariant = Color(0xFF263B57),
    scrim = Color(0xFF000000),
    surfaceBright = Color(0xFF1E2E47),
    surfaceDim = Color(0xFF0A101D),
    surfaceContainerLowest = Color(0xFF080E1A),
    surfaceContainerLow = Color(0xFF0F1828),
    surfaceContainer = Color(0xFF121C2E),
    surfaceContainerHigh = Color(0xFF18253B),
    surfaceContainerHighest = Color(0xFF1F304B),
)

internal val day: ColorScheme = lightColorScheme(
    primary = Color(0xFF015DA1),
    onPrimary = Color(0xFFFFFFFF),
    primaryContainer = Color(0xFFCBE8FF),
    onPrimaryContainer = Color(0xFF002D52),
    inversePrimary = Color(0xFF67C8FF),
    secondary = Color(0xFF006B87),
    onSecondary = Color(0xFFFFFFFF),
    secondaryContainer = Color(0xFFD1EEFA),
    onSecondaryContainer = Color(0xFF003242),
    tertiary = Color(0xFF0A6E63),
    onTertiary = Color(0xFFFFFFFF),
    tertiaryContainer = Color(0xFFC7F2EC),
    onTertiaryContainer = Color(0xFF00302A),
    background = Color(0xFFF2F7FC),
    onBackground = Color(0xFF0F2138),
    surface = Color(0xFFFFFFFF),
    onSurface = Color(0xFF0F2138),
    surfaceVariant = Color(0xFFE3EFFA),
    onSurfaceVariant = Color(0xFF364F6B),
    surfaceTint = Color(0xFF015DA1),
    inverseSurface = Color(0xFF16263B),
    inverseOnSurface = Color(0xFFE8F2FC),
    error = Color(0xFFB51F2E),
    onError = Color(0xFFFFFFFF),
    errorContainer = Color(0xFFFFDAD9),
    onErrorContainer = Color(0xFF410008),
    outline = Color(0xFF526E8E),
    outlineVariant = Color(0xFFC2D6EA),
    scrim = Color(0xFF000000),
    surfaceBright = Color(0xFFFFFFFF),
    surfaceDim = Color(0xFFE4EEF8),
    surfaceContainerLowest = Color(0xFFFFFFFF),
    surfaceContainerLow = Color(0xFFEFF5FC),
    surfaceContainer = Color(0xFFE8F2FB),
    surfaceContainerHigh = Color(0xFFE5F0FA),
    surfaceContainerHighest = Color(0xFFDCEAF7),
)

@Composable
internal fun AoiTalkTheme(dark: Boolean, content: @Composable () -> Unit) {
    CompositionLocalProvider(
        LocalAoiTalkColors provides if (dark) DarkAoiTalkColors else LightAoiTalkColors,
    ) {
        MaterialTheme(
            colorScheme = if (dark) night else day,
            content = content,
        )
    }
}
