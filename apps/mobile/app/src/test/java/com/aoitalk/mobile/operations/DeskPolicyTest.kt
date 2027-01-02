package com.aoitalk.mobile.operations

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class DeskPolicyTest {
    @Test fun routeLabelsSeparateGrantsFromPaidBalancesAndUnavailableRoutes() {
        assertEquals("付与枠", fundingClassSummary(JSONObject().put("funding_class", "promo_credit")))
        assertEquals("購入残高", fundingClassSummary(JSONObject().put("cost_tier", "prepaid")))
        assertEquals("付与枠を利用不可", candidateStatus(JSONObject().put("exclusion", "campaign_unavailable")))
        assertEquals("無料プラン未確認", candidateStatus(JSONObject().put("exclusion", "free_cloud_free_plan_disabled")))
        assertEquals("課金設定で対象外", candidateStatus(JSONObject().put("exclusion", "api_billing_policy")))
    }

    @Test fun orderOnlyNeverReplacesAnExpirationOrAnUnrelatedRule() {
        val first = JSONObject().put("id","one").put("ledger_id","a").put("use","worker")
            .put("direction","prefer").put("expires_at","2026-12-20T00:00:00Z").put("rank",1)
        val second = JSONObject(first.toString()).put("id","two").put("ledger_id","b").put("rank",2)
        val ordered = priorityOrder(listOf(second,first)).getJSONArray("rules")
        assertEquals("two",ordered.getJSONObject(0).getString("replace_rule_id"))
        assertTrue(ordered.getJSONObject(1).getBoolean("order_only"))
        assertEquals(2,ordered.getJSONObject(1).getInt("rank"))
        assertFalse(ordered.getJSONObject(0).has("expires_at"))
        assertThrows(IllegalArgumentException::class.java) { priorityOrder(listOf(first,first)) }
        assertThrows(IllegalArgumentException::class.java) { priorityOrder(listOf(first,second.put("use","coding"))) }
    }

    private val policy = JSONObject("""{
        "version":2, "role_order":{"worker":[["a"]],"verify":[["b"]]},
        "roles":{
            "worker":{"efforts":{"a":"medium"},"banned":["c"],"reserve":[]},
            "verify":{"minimum":65,"efforts":{},"banned":["c","d"],"reserve":[]}
        }
    }""")

    @Test fun selectionChangesOnlyTheSelectedRoleWithExactPrecondition() {
        val draft = roleDraft(policy, "worker")
        // How hard the work is sets the score for a worker, so there is none to edit or send.
        assertNull(draft.minimum)
        val changed = draft.copy(groups = listOf(listOf("a", "b")),
            efforts = mapOf("a" to "high"), reserve = listOf("d"))
        val payload = selectionRequest(policy, "worker", changed)
        assertEquals(draft, roleDraft(payload.getJSONObject("expected"), "worker"))
        assertEquals(changed, roleDraft(payload.getJSONObject("settings"), "worker"))
        assertEquals(roleDraft(policy, "verify"), roleDraft(payload.getJSONObject("settings"), "verify"))
        assertTrue(draft.copy(groups = emptyList()).valid)
        assertFalse(draft.copy(groups = listOf(listOf("a"), listOf("a"))).valid)
        assertFalse(draft.copy(reserve = listOf("c")).valid)
        assertFalse(payload.getJSONObject("settings").getJSONObject("roles").getJSONObject("worker").has("minimum"))
        val lead = roleDraft(policy, "verify").copy(minimum = "78")
        assertEquals(lead, roleDraft(selectionRequest(policy, "verify", lead).getJSONObject("settings"), "verify"))
        assertFalse(lead.copy(minimum = "101").valid)
    }

    @Test fun candidatesShowTheActualSelectionReason() {
        assertEquals("軽い作業の無料優先", candidateStatus(JSONObject().put("selection_reason", "easy_free")))
        assertEquals("自動（性能点順）", candidateStatus(JSONObject().put("selection_reason", "automatic")))
    }

    @Test fun recoveryWindowsDistinguishUnknownFromObservedZero() {
        val quota = JSONObject("""{"next_check_at":"2026-12-17T01:00:00Z","windows":[
            {"key":"weekly","minutes":10080,"used_ratio":0,"resets_at":"2026-12-19T00:00:00Z"},
            {"key":"short","minutes":300,"rolls_over":true}]}""")
        val detail = quotaDetail(quota)
        assertTrue(detail.contains("次回確認"))
        assertTrue(detail.contains("10080分枠  0%"))
        assertTrue(detail.contains("300分枠  使用率未確認"))
        assertTrue(detail.contains("繰越あり"))
    }

    @Test fun routeStatusNeverConflatesDisabledAlternativesAndProhibitions() {
        assertTrue(bannedEverywhere(policy, "c"))
        assertFalse(bannedEverywhere(policy, "d"))
        val row = JSONObject().put("alternative", true)
        assertEquals("同枠の代替", candidateStatus(row))
        assertEquals("役割で禁止", candidateStatus(row.put("exclusion", "role_banned")))
        assertEquals("経路が無効", candidateStatus(row.put("exclusion", "harness_paused")))
        assertEquals("枠切れ", candidateStatus(row.put("exclusion", "quota_exhausted")))
        assertEquals("サーバーエラー", candidateStatus(row.put("exclusion", "server_error")))
        assertEquals("クールタイム", candidateStatus(row.put("exclusion", "cooldown")))
        assertEquals("モデルが無効", candidateStatus(row.put("exclusion", "model_disabled")))
    }

    @Test fun modelSwitchPreservesOtherModelsAndConnectionState() {
        val disabled = listOf("a", "opus")
        val patch = modelSwitch(disabled, "opus")
        assertEquals(disabled, patch.strings("expected_disabled_models"))
        assertEquals(listOf("a"), patch.strings("disabled_models"))
        assertEquals(disabled, modelSwitch(listOf("a"), "opus").strings("disabled_models"))
        val quota = JSONObject()
        val provider = JSONObject().put("status_label", "未ログイン").put("quota", quota)
        assertEquals("未ログイン", providerState(provider))
        quota.put("recovery_pending", true)
        assertEquals("クールタイム", providerState(provider))
        quota.put("exhausted_until", "2999-01-01T00:00:00Z")
        assertEquals("枠切れ", providerState(provider))
    }

    @Test fun catalogEditPreservesUnknownZeroAndSourceAcrossAllRoutes() {
        val models = JSONObject("""{"a":{"label":"A","score":90,"input_usd_per_1m":8,"output_usd_per_1m":40,
            "pricing_url":"https://example.org","price_checked_at":"2026-12-16","confidence":"高"},"b":{"score":0}}""")
        val a = models.getJSONObject("a")
        assertEquals("90 点", a.performanceLabel())
        val draft = catalogDraft(a).copy(input = "", output = "0", score = "")
        val request = catalogRequest(models, "a", draft)
        assertEquals("90 点", request.getJSONObject("expected").getJSONObject("a").performanceLabel())
        val result = request.getJSONObject("settings")
        val changed = result.getJSONObject("a")
        assertEquals("0 点", result.getJSONObject("b").performanceLabel())
        assertEquals("未採点", changed.performanceLabel())
        assertTrue(changed.isNull("input_usd_per_1m"))
        assertEquals(0, changed.getInt("output_usd_per_1m"))
        assertEquals("高", changed.getString("confidence"))
        assertFalse(draft.copy(input = "NaN").valid)
        assertFalse(draft.copy(output = "-2").valid)
        assertFalse(draft.copy(score = "200").valid)
        assertFalse(draft.copy(date = "2026-02-30").valid)
        assertFalse(draft.copy(url = "https://user@example.org").valid)
    }
}
