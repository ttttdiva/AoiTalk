package com.aoitalk.mobile.operations

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.label
import com.aoitalk.mobile.objects
import com.aoitalk.mobile.rows
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import org.json.JSONObject

internal data class ShelfItem(
    val key: String, val title: String, val searchTerms: String, val status: String? = null, val app: AppRef? = null,
)

internal fun shelfItems(apps: List<ShelfItem>, work: Boolean, status: Map<String, String>,
                        filter: String, usage: JSONObject): List<ShelfItem> {
    val items = buildList {
        addAll(apps)
        add(ShelfItem("repos", "アプリ開発", "リポジトリ・ブランチ・作業場所"))
        add(ShelfItem("finance", "家計簿", "支出・明細"))
        add(ShelfItem("reports", "仕事の記録", "作業時間・レポート"))
        add(ShelfItem("characters", "キャラクター", "共有キャラクター・声・記憶"))
        add(ShelfItem("models", "モデル検証", "モデルの評価と比較"))
        if (work) {
            add(ShelfItem("health", "健康", "体調の記録・目標・通院予定"))
            add(ShelfItem("sns", "SNS", "投稿の下書き・公開状況"))
            add(ShelfItem("jobs", "案件探し", "CrowdWorks・開始前の確認", status["jobs"]))
            add(ShelfItem("auto", "自動化", "実行条件・履歴", status["auto"]))
        }
    }
    val query = filter.trim()
    return items.filter { it.title.contains(query, true) || it.searchTerms.contains(query, true) }
        .sortedByDescending { usage.optInt(it.key) }
}

internal fun automationStatus(rows: List<JSONObject>): String {
    val failures = rows.count { it.optJSONObject("last_run")?.label("state") == "failed" }
    val next = rows.filter { it.optBoolean("enabled") }.mapNotNull { it.stringOrNull("next_run_at") }.minOrNull()
    return listOfNotNull(if (failures > 0) "失敗 ${failures}件" else null, next?.let { "次回 ${stamp(it)}" })
        .joinToString(" · ").ifEmpty { if (rows.isEmpty()) "未登録" else "次の予定なし" }
}

internal suspend fun shelfStatus(client: MobileClient): Map<String, String> {
    suspend fun readStatus(read: suspend () -> String): String = try {
        read()
    } catch (cancel: CancellationException) {
        throw cancel
    } catch (_: Exception) {
        "状態を取得できません"
    }
    val auto = readStatus { automationStatus(client.get("/api/automations").obj().rows("automations")) }
    val jobs = readStatus {
        val rows = client.get("/api/operations/opportunities", mapOf("status" to "contract_accepted", "limit" to "50"))
            .array().objects()
        if (rows.isEmpty()) "確認なし" else "開始前の確認 ${rows.size}${if (rows.size == 50) "件以上" else "件"}"
    }
    return mapOf("auto" to auto, "jobs" to jobs)
}
