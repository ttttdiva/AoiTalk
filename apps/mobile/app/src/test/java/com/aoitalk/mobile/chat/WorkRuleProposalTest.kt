package com.aoitalk.mobile.chat

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class WorkRuleProposalTest {

    private fun sampleProposalJson(
        id: String = "prop-1",
        operation: String = "add",
        status: String = "pending",
        scopeKind: String = "global",
        scopeLabel: String = "全体",
    ): JSONObject = JSONObject()
        .put("proposal_id", id)
        .put("operation", operation)
        .put("status", status)
        .put("rule_text", "生成した画像は output/images フォルダに格納する")
        .put("previous_rule_text", if (operation == "update") "生成した画像は output フォルダに格納する" else JSONObject.NULL)
        .put("target_rule_id", if (operation == "add") JSONObject.NULL else "rule-99")
        .put("scope_kind", scopeKind)
        .put("scope_label", scopeLabel)
        .put("project_id", if (scopeKind == "project") "proj-1" else JSONObject.NULL)
        .put("project_name", if (scopeKind == "project") "AoiTalk" else JSONObject.NULL)
        .put("file_type", if (scopeKind == "file_type") "image" else JSONObject.NULL)
        .put("work_type", if (scopeKind == "work_type") "report" else JSONObject.NULL)
        .put("storage_path", "work_rules/global.md")
        .put("ambiguity_note", "今回限りか次回以降も適用するか確認してください。")
        .put("conflict_summary", if (operation == "update") "既存の保存先ルールを統合しました。" else JSONObject.NULL)
        .put("confirmation_text", if (status == "confirmed") "全体ルールとして保存しました。" else JSONObject.NULL)
        .put("can_undo", status == "confirmed")
        .put("applied_rule_id", if (status == "confirmed") "rule-100" else JSONObject.NULL)
        .put("updated_at", "2026-12-27T06:00:00Z")

    @Test
    fun proposalDecodesAndRoundTripsThroughJson() {
        val raw = sampleProposalJson(operation = "update", scopeKind = "file_type", scopeLabel = "ファイル種別: image")
        val decoded = WorkRuleProposal.decode(raw)!!
        assertEquals("prop-1", decoded.proposalId)
        assertEquals("update", decoded.operation)
        assertEquals("ルール変更・統合", decoded.operationLabel)
        assertEquals("pending", decoded.status)
        assertEquals("生成した画像は output/images フォルダに格納する", decoded.ruleText)
        assertEquals("生成した画像は output フォルダに格納する", decoded.previousRuleText)
        assertEquals("rule-99", decoded.targetRuleId)
        assertEquals("file_type", decoded.scopeKind)
        assertEquals("ファイル種別: image", decoded.resolvedScopeLabel)
        assertEquals("image", decoded.fileType)
        assertEquals("work_rules/global.md", decoded.storagePath)
        assertEquals("既存の保存先ルールを統合しました。", decoded.conflictSummary)
        assertEquals("今回限りか次回以降も適用するか確認してください。", decoded.ambiguityNote)
        assertFalse(decoded.canUndo)

        val restored = WorkRuleProposal.decode(decoded.json())
        assertEquals(decoded, restored)
    }

    @Test
    fun proposalRejectsMissingIdAndComputesFallbackScopeLabels() {
        assertNull(WorkRuleProposal.decode(JSONObject().put("rule_text", "no id")))

        val projectRule = WorkRuleProposal(
            proposalId = "p2",
            operation = "delete",
            status = "pending",
            ruleText = "旧ルールを削除",
            scopeKind = "project",
            projectName = "AoiTalk",
        )
        assertEquals("ルール削除", projectRule.operationLabel)
        assertEquals("プロジェクト: AoiTalk", projectRule.resolvedScopeLabel)

        val workTypeRule = WorkRuleProposal(
            proposalId = "p3",
            operation = "add",
            status = "pending",
            ruleText = "週報は箇条書きでまとめる",
            scopeKind = "work_type",
            workType = "週報",
        )
        assertEquals("ルール追加", workTypeRule.operationLabel)
        assertEquals("作業種別: 週報", workTypeRule.resolvedScopeLabel)
    }

    @Test
    fun normalChatMetadataDecodesAndSurvivesEncryptedCache() {
        val message = JSONObject()
            .put("id", "msg-1")
            .put("role", "assistant")
            .put("content", "このルールを追加しますか？")
            .put("created_at", "2026-12-27T06:10:00Z")
            .put(
                "metadata",
                JSONObject().put(
                    "work_rule_proposals",
                    JSONArray().put(sampleProposalJson("prop-chat-1")),
                ),
            )

        val line = Line.decode(message, "session-1")
        assertEquals(1, line.workRuleProposals.size)
        assertEquals("prop-chat-1", line.workRuleProposals.first().proposalId)
        assertTrue(line.cards.isEmpty())

        val restored = Line.decode(line.json(), "session-1")
        assertEquals(line.workRuleProposals, restored.workRuleProposals)
    }

    @Test
    fun deskCardsDecodeWorkRuleAlongsideExistingCards() {
        val message = JSONObject()
            .put("id", "desk-1")
            .put("role", "assistant")
            .put("content", "仕事のルール候補を作成しました。")
            .put(
                "cards",
                JSONArray()
                    .put(JSONObject().put("type", "task").put("id", "t1").put("title", "整理タスク").put("status", "open"))
                    .put(JSONObject().put("type", "work_rule").put("work_rule", sampleProposalJson("prop-desk-1")))
                    .put(JSONObject().put("type", "work_rule").put("id", "broken-no-payload")),
            )

        val line = Line.decode(message, "desk-session")
        assertEquals(2, line.cards.size)
        assertEquals("task", line.cards[0].type)
        assertEquals("work_rule", line.cards[1].type)
        assertEquals("prop-desk-1", line.cards[1].id)
        assertEquals("prop-desk-1", line.cards[1].workRule?.proposalId)
        assertNull(deskCardRoute(line.cards[1]))

        val restored = Line.decode(line.json(), "desk-session")
        assertEquals(line.cards, restored.cards)
    }

    @Test
    fun actionResponsesTransitionPendingToConfirmedRejectedAndReverted() {
        val pending = WorkRuleProposal.decode(sampleProposalJson("prop-flow"))!!

        val confirmResponse = JSONObject()
            .put(
                "proposal",
                sampleProposalJson("prop-flow", status = "confirmed").put("confirmation_text", JSONObject.NULL),
            )
            .put("confirmation_text", "全体ルールとして work_rules/global.md に保存しました。")
        val confirmed = parseWorkRuleActionResponse(confirmResponse, pending, "confirmed")
        assertEquals("confirmed", confirmed.proposal.status)
        assertTrue(confirmed.proposal.canUndo)
        assertEquals("全体ルールとして work_rules/global.md に保存しました。", confirmed.proposal.confirmationText)
        assertEquals("確定済み", confirmed.proposal.statusLabel)

        val undoResponse = JSONObject()
            .put("proposal", sampleProposalJson("prop-flow", status = "reverted").put("can_undo", false))
            .put("message", "直前の追加を取り消しました。")
        val reverted = parseWorkRuleActionResponse(undoResponse, confirmed.proposal, "reverted")
        assertEquals("reverted", reverted.proposal.status)
        assertFalse(reverted.proposal.canUndo)
        assertEquals("直前の追加を取り消しました。", reverted.message)
        assertEquals("元に戻しました", reverted.proposal.statusLabel)

        val rejectResponse = JSONObject()
            .put("proposal", sampleProposalJson("prop-flow", status = "rejected").put("can_undo", false))
            .put("message", "保存せずに見送りました。")
        val rejected = parseWorkRuleActionResponse(rejectResponse, pending, "rejected")
        assertEquals("rejected", rejected.proposal.status)
        assertFalse(rejected.proposal.canUndo)
        assertEquals("見送り", rejected.proposal.statusLabel)
    }

    @Test
    fun confirmRequestEncodesOnlyPresentOverrides() {
        val payload = WorkRuleConfirmRequest(
            ruleText = "更新後の文面",
            scopeKind = "file_type",
            fileType = "pdf",
        ).json()

        assertEquals("更新後の文面", payload.getString("rule_text"))
        assertEquals("file_type", payload.getString("scope_kind"))
        assertEquals("pdf", payload.getString("file_type"))
        assertFalse(payload.has("project_id"))
        assertFalse(payload.has("work_type"))
        assertFalse(payload.has("storage_path"))
    }

    @Test
    fun localLineListUpdatesBothChatProposalsAndDeskCardsImmediately() {
        val chatProposal = WorkRuleProposal.decode(sampleProposalJson("prop-shared"))!!
        val otherProposal = WorkRuleProposal.decode(sampleProposalJson("prop-other"))!!

        val chatLine = Line(
            id = "l1",
            role = "assistant",
            text = "chat",
            time = "2026-12-27T06:00:00Z",
            workRuleProposals = listOf(chatProposal, otherProposal),
        )
        val deskLine = Line(
            id = "l2",
            role = "assistant",
            text = "desk",
            time = "2026-12-27T06:01:00Z",
            cards = listOf(DeskCard(type = "work_rule", id = "prop-shared", workRule = chatProposal)),
        )
        val untouchedLine = Line(id = "l3", role = "user", text = "hi", time = "2026-12-27T06:02:00Z")

        val updated = chatProposal.copy(
            status = "confirmed",
            ruleText = "確定後のルール文面",
            confirmationText = "保存しました",
            canUndo = true,
        )
        val next = listOf(chatLine, deskLine, untouchedLine).updateWorkRule(updated)

        assertEquals("confirmed", next[0].workRuleProposals[0].status)
        assertEquals("確定後のルール文面", next[0].workRuleProposals[0].ruleText)
        assertEquals("pending", next[0].workRuleProposals[1].status)
        assertEquals("confirmed", next[1].cards[0].workRule?.status)
        assertEquals("確定後のルール文面", next[1].cards[0].headline)
        assertSame(untouchedLine, next[2])
    }
}
