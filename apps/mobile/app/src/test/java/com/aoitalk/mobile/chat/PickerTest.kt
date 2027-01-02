package com.aoitalk.mobile.chat

import org.junit.Assert.*
import org.junit.Test

class PickerTest {
    @Test fun singleSectionListHidesRedundantSectionHeadingWhileProjectSpacesKeepHeadings() {
        assertFalse(shouldShowChoiceSections(emptyList()))
        assertFalse(shouldShowChoiceSections(listOf(Choice("", "担当なし"), Choice("a", "Agent A"))))

        val characters = characterChoices(listOf(
            Character("hime", "鳴花ヒメ", ROLEPLAY, "hime"),
            Character("sora", "桜乃そら", ROLEPLAY, "sora"),
        ))
        assertFalse(shouldShowChoiceSections(characters))

        val singleSpaceProjects = listOf(
            Choice("", "プロジェクトなし"),
            Choice("p1", "プロジェクト Alpha", section = "個人"),
            Choice("p2", "プロジェクト Beta", section = "個人"),
        )
        assertTrue(shouldShowChoiceSections(singleSpaceProjects))

        val multiSpaceProjects = listOf(
            Choice("p1", "プロジェクト Alpha", section = "個人"),
            Choice("p2", "プロジェクト Gamma", section = "仕事"),
        )
        assertTrue(shouldShowChoiceSections(multiSpaceProjects))
    }

    @Test fun choicePanelAnchorsBelowTriggerChipAndFitsAboveKeyboard() {
        val density = 3f
        // 画面 2400px、ステータスバー 108px、ナビゲーションバー 72px、チップ下端 330px
        val open = computeChoicePanelBounds(
            windowHeightPx = 2400,
            statusBarTopPx = 108,
            bottomInsetPx = 72,
            anchorBottomPx = 330f,
            density = density,
        )
        assertEquals(330 + 18, open.topPx) // 6dp gap
        assertEquals(2400 - 72 - 36 - open.topPx, open.maxHeightPx) // 12dp bottom margin

        // キーボード表示時は下端がキーボード上に収まる
        val withIme = computeChoicePanelBounds(
            windowHeightPx = 2400,
            statusBarTopPx = 108,
            bottomInsetPx = 900,
            anchorBottomPx = 330f,
            density = density,
        )
        assertEquals(open.topPx, withIme.topPx)
        assertEquals(2400 - 900 - 36 - withIme.topPx, withIme.maxHeightPx)
        assertTrue(withIme.topPx + withIme.maxHeightPx <= 2400 - 900 - 36)

        // チップ座標がない場合（メニューから開く担当選択など）は 52dp の既定位置を使う
        val fallback = computeChoicePanelBounds(
            windowHeightPx = 2400,
            statusBarTopPx = 108,
            bottomInsetPx = 72,
            anchorBottomPx = null,
            density = density,
        )
        assertEquals(108 + 156, fallback.topPx)

        // 下端に近いチップでも最小高さを確保できるよう上端を繰り上げる
        val lowAnchor = computeChoicePanelBounds(
            windowHeightPx = 2400,
            statusBarTopPx = 108,
            bottomInsetPx = 900,
            anchorBottomPx = 1400f,
            density = density,
        )
        assertTrue(lowAnchor.maxHeightPx >= (PANEL_MIN_HEIGHT_DP * density).toInt())
        assertTrue(lowAnchor.topPx >= 108 + 18)

        // 無効な寸法では 0 を返す
        assertEquals(ChoicePanelBounds(0, 0), computeChoicePanelBounds(0, 0, 0, null, density))
        assertEquals(ChoicePanelBounds(0, 0), computeChoicePanelBounds(2400, 0, 0, null, 0f))
    }

    @Test fun modelSheetHeightStaysCappedAndLeavesTopMarginOnCompactHeight() {
        assertEquals(480f, modelSheetHeightDp(800f), 0.01f)
        assertEquals(480f, modelSheetHeightDp(504f), 0.01f)
        assertEquals(336f, modelSheetHeightDp(360f), 0.01f)
        assertEquals(0f, modelSheetHeightDp(10f), 0.01f)
    }

    @Test fun sheetDragDismissRequiresDistanceOver80dpOrDownwardFlick() {
        val density = 2.5f
        val thresholdPx = SHEET_DISMISS_DISTANCE_DP * density
        val fastVelocityPx = SHEET_DISMISS_VELOCITY_DP_PER_SEC * density

        assertFalse(shouldDismissSheetDrag(thresholdPx, 0f, density))
        assertTrue(shouldDismissSheetDrag(thresholdPx + 1f, 0f, density))
        assertFalse(shouldDismissSheetDrag(30f * density, fastVelocityPx - 1f, density))
        assertTrue(shouldDismissSheetDrag(12f * density, fastVelocityPx, density))
        assertFalse(shouldDismissSheetDrag(0f, fastVelocityPx * 2f, density))
        assertFalse(shouldDismissSheetDrag(40f * density, -fastVelocityPx, density))
        assertFalse(shouldDismissSheetDrag(thresholdPx + 50f, fastVelocityPx, 0f))
    }

    @Test fun initialScrollTargetsSelectedChoiceWithOneRowOfContext() {
        val choices = (0 until 54).map { Choice("c$it", "キャラ $it", section = ChatMode.CHARACTER.label) }
        assertEquals(0, initialChoiceScrollIndex(choices, null))
        assertEquals(0, initialChoiceScrollIndex(choices, "c0"))
        assertEquals(0, initialChoiceScrollIndex(choices, "c1"))
        assertEquals(24, initialChoiceScrollIndex(choices, "c25"))
        assertEquals(52, initialChoiceScrollIndex(choices, "c53"))
        assertEquals(0, initialChoiceScrollIndex(choices, "missing"))
    }

    @Test fun filterChoicesMatchesLabelDetailAndSectionCaseInsensitively() {
        val choices = listOf(
            Choice("hime", "鳴花ヒメ", detail = "正面・生活の部屋が開きます", section = "キャラクター"),
            Choice("p1", "プロジェクト Alpha", section = "WorkSpace"),
        )
        assertEquals(choices, filterChoices(choices, "   "))
        assertEquals(listOf(choices[0]), filterChoices(choices, "生活の部屋"))
        assertEquals(listOf(choices[1]), filterChoices(choices, "workspace"))
        assertEquals(listOf(choices[1]), filterChoices(choices, "alpha"))
        assertTrue(filterChoices(choices, "存在しない").isEmpty())
    }
}
