package com.aoitalk.mobile.docs

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import org.json.JSONObject

private const val MODEL_LAB_RUNS = "/api/model-lab/runs"
private const val MODEL_LAB_COMPARE = "/api/model-lab/compare"

internal data class BenchmarkRunMeta(
    val runId: String,
    val docsNodeId: String,
    val status: String,
    val labels: List<String>,
    val turnCount: Int,
    val modelLabel: String,
    val characterLabel: String,
    val suiteLabel: String,
)

internal data class BenchmarkTurnPrompt(
    val index: Int,
    val user: String,
    val response: String,
    val label: String,
)

internal data class BenchmarkCompareMatch(
    val runId: String,
    val modelLabel: String,
    val characterLabel: String,
    val suiteLabel: String,
    val response: String,
)

internal suspend fun loadBenchmarkRunsForDocs(
    client: MobileClient,
    online: Boolean,
    docNodeIds: Set<String>,
): Map<String, BenchmarkRunMeta> {
    if (!online || client.role != "admin" || docNodeIds.isEmpty()) return emptyMap()
    return try {
        val body = client.get(MODEL_LAB_RUNS, cache = false).obj()
        val runs = body.optJSONArray("runs") ?: return emptyMap()
        val result = linkedMapOf<String, BenchmarkRunMeta>()
        for (i in 0 until runs.length()) {
            val item = runs.optJSONObject(i) ?: continue
            val status = item.str("status").trim()
            if (status == "cancelled") continue
            val docsNodeId = item.str("docs_node_id").trim()
            if (docsNodeId.isEmpty() || docsNodeId !in docNodeIds) continue
            val runId = item.str("run_id").trim()
            if (runId.isEmpty()) continue
            val labelsArray = item.optJSONArray("labels")
            val labels = if (labelsArray != null) {
                List(labelsArray.length()) { idx -> (labelsArray.opt(idx) as? String).orEmpty().trim() }
            } else {
                emptyList()
            }
            val turnCount = item.optInt("turn_count", labels.size).coerceAtLeast(0)
            val modelLabel = item.str("model_label").trim()
                .ifEmpty { item.str("model_id").trim() }
                .ifEmpty { "不明" }
            val characterLabel = item.stringOrNull("character_label")?.let(::cleanCharacterLabel).orEmpty()
            val suiteLabel = item.str("suite_label").trim().ifEmpty { item.str("suite_id").trim() }
            result.putIfAbsent(
                docsNodeId,
                BenchmarkRunMeta(
                    runId = runId,
                    docsNodeId = docsNodeId,
                    status = status,
                    labels = labels,
                    turnCount = turnCount,
                    modelLabel = modelLabel,
                    characterLabel = characterLabel,
                    suiteLabel = suiteLabel,
                ),
            )
        }
        result
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: Exception) {
        emptyMap()
    }
}

internal suspend fun loadBenchmarkRunTurns(
    client: MobileClient,
    runId: String,
): List<BenchmarkTurnPrompt> {
    val trimmedId = runId.trim()
    if (trimmedId.isEmpty()) return emptyList()
    val body = client.get("$MODEL_LAB_RUNS/${segment(trimmedId)}", cache = false).obj()
    val turns = body.optJSONArray("turns") ?: return emptyList()
    return buildList(turns.length()) {
        for (i in 0 until turns.length()) {
            val item = turns.optJSONObject(i) ?: continue
            add(
                BenchmarkTurnPrompt(
                    index = item.optInt("index", i + 1),
                    user = item.str("user"),
                    response = item.str("response"),
                    label = item.str("label").trim(),
                ),
            )
        }
    }
}

internal suspend fun compareBenchmarkPrompt(
    client: MobileClient,
    userPrompt: String,
    runsByRunId: Map<String, BenchmarkRunMeta>,
): List<BenchmarkCompareMatch> {
    if (userPrompt.isBlank()) return emptyList()
    val array = client.send(
        method = "POST",
        path = MODEL_LAB_COMPARE,
        body = JSONObject().put("user", userPrompt),
    ).array()
    return buildList(array.length()) {
        for (i in 0 until array.length()) {
            val item = array.optJSONObject(i) ?: continue
            val runId = item.str("run_id").trim()
            if (runId.isEmpty()) continue
            val meta = runsByRunId[runId]
            add(
                BenchmarkCompareMatch(
                    runId = runId,
                    modelLabel = meta?.modelLabel?.ifBlank { runId } ?: runId,
                    characterLabel = meta?.characterLabel.orEmpty(),
                    suiteLabel = meta?.suiteLabel.orEmpty(),
                    response = item.str("response"),
                ),
            )
        }
    }
}

internal fun firstBreakTurnIndex(labels: List<String>): Int =
    labels.indexOfFirst { it.substringBefore("（").trim() != "継続" }
