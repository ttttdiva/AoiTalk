package com.aoitalk.mobile.work

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import kotlinx.coroutines.launch

internal fun columns(rows: Map<String, List<ChatRow>>) = listOf("blocked", "running", "queued", "failed", "done", "cancelled")
    .map { status -> status to rows[status].orEmpty() }

@Composable
internal fun WorkBoard(store: WorkStore, open: (String) -> Unit) {
    val rows = workRows(store)
    val state by store.state.collectAsStateWithLifecycle()
    if (state.today?.paused == true || rows.any { it.paused }) PauseNotice(store)
    val groups = remember(rows) { columns(rows.groupBy { it.status }) }
    val first = groups.indexOfFirst { it.second.isNotEmpty() }
    if (first < 0) {
        WorkNotice(store)
        if (!state.loading && state.error == null) GuestEmpty("仕事はまだありません")
        return
    }
    val pager = rememberPagerState(initialPage = first) { groups.size }
    val scope = rememberCoroutineScope()
    WorkNotice(store)
    val scroll = rememberLazyListState()
    LaunchedEffect(pager.currentPage) { scroll.scrollToItem(pager.currentPage) }
    LazyRow(state = scroll, contentPadding = PaddingValues(horizontal = 8.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        itemsIndexed(groups) { index, (status, group) ->
            FilterChip(pager.currentPage == index, { scope.launch { pager.animateScrollToPage(index) } },
                { Text("${statusLabel(status)} ${group.size}") })
        }
    }
    HorizontalPager(pager, Modifier.fillMaxSize(), verticalAlignment = Alignment.Top) { page ->
        val (status, group) = groups[page]
        LazyColumn(Modifier.fillMaxSize()) {
            if (group.isEmpty()) item { GuestEmpty("「${statusLabel(status)}」の仕事はありません") }
            items(group, key = { it.id }) { WorkRow(it, open, state.today?.paused == true) }
        }
    }
}
