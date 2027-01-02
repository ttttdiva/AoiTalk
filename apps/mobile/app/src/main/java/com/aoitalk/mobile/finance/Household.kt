package com.aoitalk.mobile.finance

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*
import org.json.JSONObject
import java.util.Locale

private const val LEDGER = "/api/docs/supertag-apps/ledger"

internal data class HouseholdEntry(
    val id: String, val title: String, val date: String, val monthOnly: Boolean, val income: Boolean,
    val amount: Long, val category: String, val merchant: String, val origin: String,
) {
    val day: String get() = (if (monthOnly) date.take(7) else date).replace('-', '/')
}

/** 期間は "all"、"2025"、"2025-07" のどれか。 */
internal data class HouseholdView(val entries: List<HouseholdEntry>, val period: String) {
    val rows = entries.filter { period == ALL || it.date.startsWith(period) }.sortedByDescending { it.date }
    val expense = rows.filter { !it.income }.sumOf { it.amount }
    val income = rows.filter { it.income }.sumOf { it.amount }
    val years = entries.map { it.date.take(4) }.distinct().sortedDescending()
    val months = if (period == ALL) emptyList() else
        entries.map { it.date.take(7) }.filter { it.startsWith(period.take(4)) }.distinct().sorted()
    val categories = rows.filter { !it.income }.groupBy { it.category }
        .map { (name, list) -> name to list.sumOf { it.amount } }.sortedByDescending { it.second }

    /** 全期間は年ごと、年を選んだ時は月ごとの支出。月を選んだ時は出さない。 */
    val trend: List<Pair<String, Long>> = when (period.length) {
        3 -> years.map { year -> year to spent(year) }
        4 -> months.reversed().map { month -> month to spent(month) }
        else -> emptyList()
    }

    private fun spent(prefix: String) = rows.filter { !it.income && it.date.startsWith(prefix) }.sumOf { it.amount }

    companion object { const val ALL = "all" }
}

internal fun householdEntries(board: JSONObject): List<HouseholdEntry> = board.rows("entries").map {
    HouseholdEntry(it.text("id"), it.label("title"), it.text("date"), it.label("date_precision") == "月",
        it.label("kind") == "収入", it.getLong("amount"), it.label("category"), it.label("merchant"), it.label("origin"))
}

internal fun yen(value: Long) = "¥" + String.format(Locale.JAPAN, "%,d", value)
private fun periodName(period: String) = when (period.length) {
    3 -> "全期間"
    4 -> period + "年"
    else -> period.take(4) + "年" + period.drop(5).toInt() + "月"
}

/** 家計簿。Webと同じ明細を使い、最初は全期間を開くので、今月の記録が無くても中身が見える。 */
@Composable
internal fun Household(client: MobileClient, openDocs: (String) -> Unit) {
    var period by rememberSaveable { mutableStateOf(HouseholdView.ALL) }
    Load(client, fetch = {
        val board = client.get("$LEDGER/dashboard").obj()
        // 新しく残った購入記録や領収書があれば、明細にしてから見せる。
        if (board.rows("sources").none { it.label("state") == "new" }) board else {
            client.send("POST", "$LEDGER/sync", JSONObject())
            client.get("$LEDGER/dashboard").obj()
        }
    }) { board ->
        val entries = remember(board) { householdEntries(board) }
        val view = remember(entries, period) { HouseholdView(entries, period) }
        val monthly = remember(board) {
            board.rows("recurring").filter { it.label("status") == "利用中" }.sumOf { it.optDouble("monthly", 0.0) }.toLong()
        }
        val missing = remember(board) { board.rows("sources").count { it.label("state") == "missing" } }
        LazyColumn(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            item {
                Periods(listOf(HouseholdView.ALL) + view.years, period.takeIf { it == HouseholdView.ALL } ?: period.take(4)) { period = it }
                if (view.months.isNotEmpty()) Periods(view.months, period, { it.drop(5).toInt().toString() + "月" }) {
                    period = if (period == it) it.take(4) else it
                }
            }
            item {
                Column(Modifier.padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Muted("支出（" + periodName(period) + "）　" + view.rows.size + "件")
                    Text(yen(view.expense), style = MaterialTheme.typography.headlineMedium)
                    Text(if (view.income > 0) "収入 " + yen(view.income) + "　収支 " + yen(view.income - view.expense)
                        else "収入の記録はありません", style = MaterialTheme.typography.bodyMedium)
                    if (monthly > 0) Muted("固定費・サブスクの見込み　月 " + yen(monthly) + "　年 " + yen(monthly * 12))
                    if (missing > 0) Muted("日付・金額の不足　" + missing + "件")
                }
            }
            if (view.trend.isNotEmpty()) item {
                Bars(if (period == HouseholdView.ALL) "年別の支出" else "月別の支出", view.trend.map { periodName(it.first) to it.second })
            }
            if (view.categories.isNotEmpty()) item { Bars("分類別の支出", view.categories) }
            item { Heading("明細", Modifier.padding(top = 12.dp)) }
            if (view.rows.isEmpty()) item { Notice("この期間の明細はありません。") }
            items(view.rows, key = { it.id }) { row ->
                ItemRow(row.title, listOf(yen(row.amount), row.merchant).filter { it.isNotBlank() }.joinToString("　"),
                    listOf(row.day, row.category, if (row.income) "収入" else "").filter { it.isNotBlank() }.joinToString("　"),
                    if (row.origin == "statement") null else ({ openDocs(row.id) }))
            }
        }
    }
}

@Composable
private fun Muted(text: String) =
    Text(text, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)

@Composable
private fun Periods(options: List<String>, selected: String, name: (String) -> String = ::periodName, choose: (String) -> Unit) {
    Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        options.forEach { option -> FilterChip(option == selected, { choose(option) }, { Text(name(option)) }) }
    }
}

@Composable
private fun Bars(title: String, rows: List<Pair<String, Long>>) {
    val max = rows.maxOf { it.second }.coerceAtLeast(1)
    val colors = MaterialTheme.colorScheme
    Column(Modifier.padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Heading(title)
        rows.forEach { (name, amount) ->
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Row {
                    Text(name, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                    Text(yen(amount), style = MaterialTheme.typography.bodyMedium)
                }
                Box(Modifier.fillMaxWidth().height(8.dp).background(colors.surfaceVariant, RoundedCornerShape(4.dp))) {
                    Box(Modifier.fillMaxWidth(amount.toFloat() / max).fillMaxHeight().background(colors.primary, RoundedCornerShape(4.dp)))
                }
            }
        }
    }
}
