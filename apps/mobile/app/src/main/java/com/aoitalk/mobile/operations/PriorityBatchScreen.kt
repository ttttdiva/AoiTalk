package com.aoitalk.mobile.operations

import com.aoitalk.mobile.Reveal
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*
import org.json.JSONObject
import java.time.OffsetDateTime

@Composable
internal fun PriorityBatch(
    client: MobileClient, mode: String, ledger: List<JSONObject>, rules: List<JSONObject>, online: Boolean,
    close: () -> Unit, saved: (String) -> Unit,
) {
    val action = rememberAction(client, mode)
    var draft by remember { mutableStateOf(BatchDraft(mode)) }
    var selecting by remember { mutableStateOf(true) }
    var preview by remember { mutableStateOf<BatchPreview?>(null) }
    val snapshot = preview
    val clearing = mode == "clear"
    val title = when (mode) {
        "clear" -> "一括解除"
        "edit" -> "一括編集"
        else -> "一時優先を一括設定"
    }
    fun back() {
        if (action.busy) return
        action.message = null
        when {
            snapshot != null -> preview = null
            !selecting -> selecting = true
            else -> close()
        }
    }
    BackHandler { back() }
    val listState = rememberLazyListState()
    var query by remember { mutableStateOf("") }
    val available = if (mode == "set") ledger else rules
    val shown = remember(available, query) {
        available.filter { item ->
            listOf("label", "model_id", "id", "ledger_label", "ledger_id", "use_label").any {
                item.label(it).contains(query.trim(), ignoreCase = true)
            }
        }
    }
    val input = draft.request(rules, OffsetDateTime.now())
    val ready = online && !action.busy
    Column(Modifier.fillMaxSize().imePadding()) {
        PageTitle(if (snapshot == null) title else "変更内容を確認", ::back)
        if (!online) Notice("オフライン")
        ActionStatus(action)
        Column(Modifier.weight(1f)) content@{
            if (action.busy) return@content
            when {
                snapshot != null -> PriorityReview(snapshot, clearing, draft.reason)
                selecting -> {
                    TextFieldLine(if (mode == "set") "モデル名・経路を検索" else "経路・用途を検索", query,
                        { query = it; listState.requestScrollToItem(0) })
                    LazyColumn(Modifier.fillMaxSize(), state = listState) {
                        if (shown.isEmpty()) item { Notice("一致する候補がありません。") }
                        items(shown, key = { it.required("id") }) { row ->
                            val id = row.required("id")
                            val checked = id in draft.ids
                            val label = if (mode == "set") row.label("label", "id") else row.ruleTitle()
                            val detail = if (mode == "set") listOf(row.label("model_id"), id).distinct()
                                .filter { it.isNotBlank() }.joinToString("  ·  ") else row.ruleDetail()
                            Row(Modifier.fillMaxWidth().heightIn(min = 48.dp)
                                .toggleable(checked, enabled = checked || draft.ids.size < draft.limit, role = Role.Checkbox) {
                                    draft = draft.copy(ids = if (it) draft.ids + id else draft.ids - id)
                                }.padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                                Checkbox(checked, null, enabled = checked || draft.ids.size < draft.limit)
                                Column(Modifier.weight(1f)) {
                                    Text(label)
                                    Text(detail, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                            }
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        }
                    }
                }
                else -> PriorityCriteria(draft, ledger, rules) { draft = it }
            }
        }
        if (selecting && snapshot == null) {
            ToolRow("${draft.ids.size}件選択中（最大${draft.limit}件）", "選択を外す") {
                if (!action.busy) draft = draft.copy(ids = emptySet())
            }
        }
        when {
            snapshot != null -> {
                if (snapshot.targets.isEmpty()) Notice("適用できる対象がありません。")
                else Button({
                    action.run {
                        try {
                            snapshot.verify(requestPriorities(client, snapshot.confirmation()))
                            saved(if (clearing) "${snapshot.targets.size}件を解除しました。" else "${snapshot.targets.size}件を保存しました。")
                        } finally {
                            preview = null
                        }
                    }
                }, Modifier.fillMaxWidth(), enabled = ready) {
                    Text("${snapshot.targets.size}件を" + if (clearing) "解除する" else "適用する")
                }
            }
            selecting && !clearing -> Button({
                action.message = null
                selecting = false
            }, Modifier.fillMaxWidth(), enabled = draft.ids.isNotEmpty() && !action.busy) {
                Text(if (mode == "set") "用途・順位・期限を指定" else "変更項目を指定")
            }
            else -> Button({
                val request = draft.request(rules, OffsetDateTime.now()) ?: return@Button
                action.run { preview = BatchPreview(request, requestPriorities(client, request)) }
            }, Modifier.fillMaxWidth(), enabled = ready && input != null) {
                Text(if (clearing) "解除する設定を確認" else "対象・除外理由・競合を確認")
            }
        }
    }
}

@Composable
private fun PriorityCriteria(
    draft: BatchDraft, ledger: List<JSONObject>, rules: List<JSONObject>, update: (BatchDraft) -> Unit,
) {
    val editing = draft.mode == "edit"
    val labels = remember(ledger, rules) {
        rules.associate { it.label("ledger_id") to it.label("ledger_label", "ledger_id") } +
            ledger.associate { it.required("id") to it.label("label", "id") }
    }
    val groups = draft.pairs(rules).groupBy { it.use }
    var expanded by remember { mutableStateOf(false) }
    var active by remember { mutableStateOf("") }
    val role = active.takeIf { it in groups } ?: groups.keys.firstOrNull()
    Sheet {
        if (!editing) {
            Section("用途")
            ToggleLine("適用可能な全用途（窓口を除く）", draft.all, true) { update(draft.copy(all = it)) }
            if (!draft.all) Choices {
                priorityUses.forEach { (id, label) ->
                    FilterChip(id in draft.uses, {
                        update(draft.copy(uses = if (id in draft.uses) draft.uses - id else draft.uses + id))
                    }, { Text(label) })
                }
            }
            ToggleLine("同じ経路・用途の既存設定を置き換える", draft.replace, true) { update(draft.copy(replace = it)) }
        } else Text("選択中　${draft.ids.size}件")
        Section("優先順位")
        Choices {
            if (editing) FilterChip(draft.direction == "keep", { update(draft.copy(direction = "keep")) }, { Text("現在の指定を維持") })
            FilterChip(draft.direction == "prefer", { update(draft.copy(direction = "prefer")) }, { Text("優先") })
            FilterChip(draft.direction == "avoid", { update(draft.copy(direction = "avoid")) }, { Text("使用を避ける") })
        }
        if (draft.direction != "avoid") {
            TextFieldLine("共通順位（1〜10000位）", draft.rank, { update(draft.copy(rank = it)) })
            if (role != null) {
                val count = groups.values.flatten().count { !draft.ranks[it].isNullOrBlank() }
                ToolRow("用途別の順位　${count}件", if (expanded) "閉じる" else "個別に指定") { expanded = !expanded }
                Reveal(expanded, spacing = 8.dp) {
                    OptionPicker("用途", role, priorityUses.filter { it.first in groups }) { active = it }
                    groups.getValue(role).forEach { key ->
                        TextFieldLine(labels[key.ledger] ?: key.ledger, draft.ranks[key].orEmpty(), {
                            update(draft.copy(ranks = draft.ranks + (key to it)))
                        })
                    }
                }
            }
        }
        Section("共通の期限")
        OptionPicker("期間", draft.period, priorityPeriods(editing)) { update(draft.copy(period = it)) }
        if (draft.period == "custom") TextFieldLine("終了日時（日本時間 yyyy-MM-dd HH:mm）", draft.custom, {
            update(draft.copy(custom = it))
        })
        TextFieldLine("理由（任意、500文字まで）", draft.reason, { update(draft.copy(reason = it)) }, lines = 2)
        if (draft.request(rules, OffsetDateTime.now()) == null) Notice(when {
            groups.isEmpty() -> "用途を選んでください。"
            draft.reason.length > 500 -> "理由は500文字以内で入力してください。"
            draft.period == "custom" && deadline("custom", draft.custom, OffsetDateTime.now()) == null -> "31日以内の未来の日時を指定してください。"
            editing && draft.direction == "keep" && draft.period == "keep" && draft.rank.isBlank() &&
                draft.reason.isBlank() && groups.values.flatten().none { !draft.ranks[it].isNullOrBlank() } -> "変更する項目を指定してください。"
            else -> "共通順位と用途別の順位に1〜10000の整数を指定してください。"
        })
    }
}

private fun JSONObject.ruleTitle(): String = label("ledger_label", "ledger_id") + "　" + label("use_label", "use")

private fun JSONObject.ruleDetail(reset: Boolean = optBoolean("until_reset")): String {
    val order = when {
        opt("direction") == "avoid" -> "使用を避ける"
        isNull("rank") -> "優先"
        else -> "${optInt("rank")}位"
    }
    return order + "　" + priorityDeadline(reset)
}

@Composable
private fun PriorityReview(snapshot: BatchPreview, clearing: Boolean, reason: String) {
    LazyColumn(Modifier.fillMaxSize()) {
        item {
            Text("対象 ${snapshot.targets.size}件　除外 ${snapshot.excluded.size}件　競合 ${snapshot.conflicts.size}件",
                style = MaterialTheme.typography.titleMedium)
            if (!clearing && reason.isNotBlank()) Text(reason)
        }
        if (snapshot.conflicts.isNotEmpty()) {
            item { Section("同じ用途で実行先や順位が重なる設定") }
            items(snapshot.conflicts) { row -> ItemRow(row.ruleTitle(), row.ruleDetail(),
                if (snapshot.targets.any { it.opt("existing_id") == row.opt("id") }) "変更あり" else "維持") }
        }
        if (snapshot.excluded.isNotEmpty()) {
            item { Section("除外") }
            items(snapshot.excluded) { row -> ItemRow(row.ruleTitle(), row.label("reason")) }
        }
        if (snapshot.targets.isNotEmpty()) {
            item { Section(if (clearing) "解除する設定" else "適用する設定") }
            items(snapshot.targets) { row -> ItemRow(row.ruleTitle(), row.ruleDetail(snapshot.untilReset(row)),
                if (clearing) "解除" else if (row.isNull("existing_id")) "新規" else "変更") }
        }
    }
}
