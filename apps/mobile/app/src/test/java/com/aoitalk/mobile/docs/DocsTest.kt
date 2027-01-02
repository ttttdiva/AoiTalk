package com.aoitalk.mobile.docs

import androidx.compose.ui.text.SpanStyle
import com.aoitalk.mobile.*
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException
import java.lang.reflect.Proxy
import java.lang.reflect.UndeclaredThrowableException
import java.time.Instant

class DocsTest {
    private fun row(id: String = "n", title: String = "記録") = JSONObject()
        .put("id", id).put("title", title).put("updated_at", "2026-08-01T03:22:41.123456Z")
        .put("permission", "write").put("node_type", "node").put("docs_library_id", "library")

    private fun fake(handle: (String, Array<out Any?>) -> Any?): MobileClient =
        Proxy.newProxyInstance(javaClass.classLoader, arrayOf(MobileClient::class.java)) { _, method, args ->
            handle(method.name, args ?: emptyArray())
        } as MobileClient

    private fun outline(parent: String, vararg ids: String, next: String? = null): DocsBranch {
        val nodes = ids.map { row(it).put("parent_id", parent).put("permission", if (it == "b") "read" else "write") }
        return parsePage(JSONObject().put("parent", row(parent)).put("nodes", JSONArray(nodes))
            .put("has_children_ids", JSONArray(ids.toList())).put("next_cursor", next), parent, null, false)
    }

    @Test fun independentBranchesKeepOrderPermissionsAndDepth() = runBlocking {
        val root = outline("root", "a", "b")
        val calls = mutableListOf<String>()
        val tree = DocTree(this) { id, _ -> calls.add(id); outline(id, "$id-1") }
        assertEquals(2, tree.rows(root).size)
        assertTrue(calls.isEmpty())
        tree.toggle("a")
        tree.toggle("b")
        yield()
        tree.toggle("a-1")
        yield()
        assertEquals(listOf("a", "a-1", "a-1-1", "b", "b-1"), tree.rows(root).map { it.node.id })
        assertEquals(listOf(0, 1, 2, 0, 1), tree.rows(root).map { it.depth })
        assertFalse(tree.rows(root)[3].node.edit)
        assertTrue(tree.rows(root)[1].node.edit)
        tree.toggle("a")
        assertEquals(listOf("a", "b", "b-1"), tree.rows(root).map { it.node.id })
        assertNull(tree["a-1"])
        assertEquals(listOf("a", "b", "a-1"), calls)
    }

    @Test fun branchRetryKeepsCursorAndDenialDropsStaleRows() = runBlocking {
        var calls = 0
        val tree = DocTree(this) { id, cursor ->
            when (++calls) {
                1 -> outline(id, "first", next = "more")
                2 -> throw IOException()
                3 -> {
                    assertEquals("more", cursor)
                    outline(id, "first", "second", next = "last")
                }
                else -> throw RequestError(403)
            }
        }
        tree.toggle("a")
        yield()
        tree.load("a")
        tree.load("a")
        yield()
        assertEquals(2, calls)
        assertTrue(tree["a"]!!.failed)
        tree.load("a")
        yield()
        assertEquals(listOf("first", "second"), tree["a"]!!.page!!.nodes.map { it.id })
        tree.load("a")
        yield()
        assertNull(tree["a"]!!.page)
        assertTrue(tree["a"]!!.failed)
    }

    @Test fun staleResultCannotReopenCollapsedBranch() = runBlocking {
        var calls = 0
        val gate = CompletableDeferred<Unit>()
        val tree = DocTree(this) { id, _ ->
            if (++calls == 1) {
                withContext(NonCancellable) { gate.await() }
                outline(id, "stale")
            } else outline(id, "fresh")
        }
        tree.toggle("a")
        yield()
        tree.toggle("a")
        tree.toggle("a")
        yield()
        gate.complete(Unit)
        yield()
        assertEquals("fresh", tree["a"]!!.page!!.nodes.single().id)
    }

    @Test fun inlineEditsUseReturnedVersionForNextWrite() = runBlocking {
        var node = Node(row())
        val client = fake { method, args ->
            assertEquals("send", method)
            assertEquals("PATCH", args[0])
            assertTrue(args.contains(node.updated))
            val title = (args[2] as JSONObject).getString("title")
            JsonReply(JSONObject().put("node", row(title = title).put("updated_at", "revision-$title")))
        }
        for (title in listOf("入力", "入力の続き")) {
            val patch = editData(node, title, "", "")
            assertTrue(client.commit(Mutation("update", node.id, patch, node.updated), false) { node = Node(it) })
            assertEquals("revision-$title", node.updated)
        }
    }

    @Test fun rootHidesVerbatimBodyWhileOpenedPageKeepsSource() {
        val typed = Node(row().put("body_json", JSONObject().put("format", "doc_block")
            .put("block_type", "markdown").put("content", "# ガイド\n\n本文")))
        val root = DocsBranch(null, listOf(typed), emptyList(), emptySet(), null, false, false, emptyList())
        assertFalse(root.showsSource(typed))
        assertTrue(root.copy(parent = Node(row("parent"))).showsSource(typed))
        assertEquals("# ガイド\n\n本文", typed.content)
    }

    @Test fun displayUsesReferenceCaptionWithoutReplacingTheSourceTitle() {
        val node = Node(row(title = "先頭 [[node:a-1|設計メモ]] #会議 [[task:t2|着手]]"))
        val shown = docTitle(node.title, SpanStyle(), SpanStyle())
        assertEquals("先頭 設計メモ #会議 着手", shown.text)
        assertEquals("先頭 [[node:a-1|設計メモ]] #会議 [[task:t2|着手]]", node.title)
    }

    @Test fun inlineRenameKeepsDescriptionAndVerbatimSource() {
        for (kind in listOf("markdown", "code")) {
            val node = Node(row().put("description", "補足").put("body_json", JSONObject()
                .put("format", "doc_block").put("block_type", kind).put("content", "  # 本文\n")))
            val patch = editData(node, "変更", node.content.orEmpty(), node.description)
            assertFalse(patch.has("description"))
            assertEquals("  # 本文\n", patch.getJSONObject("body_json").getString("content"))
        }
    }

    @Test fun labelAliasesAreScopedToManagedMetadata() {
        assertEquals("プロジェクト", Node(row(title = "案件情報").put("system_key", "project_information_root")).label())
        assertEquals("案件情報", Node(row(title = "案件情報")).label())
        val query = Node(row(title = "案件一覧").put("node_type", "search"))
        assertEquals("プロジェクト一覧", query.label("home"))
        assertEquals("案件一覧", query.label("other"))
    }

    @Test fun noWriteFromMissingAclOrAnUnresolvedPointer() {
        assertFalse(Node(row().apply { remove("permission") }).edit)
        assertFalse(Node(row().put("permission", "read")).archive)
        assertFalse(Node(row().put("system_key", "project_mail:test")).add)
        val canonical = row().put("project_id", "a").put("system_key", "project_information:a")
        assertFalse(Node(canonical).move)
        assertFalse(Node(canonical).add)
        canonical.put("lifecycle", JSONObject().put("state", "active").put("pointer_valid", true))
        assertTrue(Node(canonical).add)
        assertFalse(Node(canonical).tag)
    }

    @Test fun explicitBlankRequiresTheFullDiscriminator() {
        val data = newData("blank", Node(row()), "blank", "", "", "")
        assertFalse(data.has("body_text"))
        assertFalse(Node(data).visible)
        val blank = Node(data.put("is_explicit_blank", true).put("permission", "write").put("updated_at", "v1"))
        assertTrue(blank.blank)
        assertFalse(editData(blank, "段落", "", "").getJSONObject("body_json").has("blank"))
        assertFalse(Node(data.put("title", " ")).visible)
    }

    @Test fun rawCodeHasOnlyLineEndingNormalizationAndKeepsSource() {
        val before = row().put("body_json", JSONObject().put("format", "doc_block")
            .put("block_type", "code").put("label", "記録").put("content", "old")
            .put("clip_ingest", JSONObject().put("hash", "source")))
        val patch = editData(Node(before), " 例 ", "\r\n\tobj.x  \r\r", "")
        assertEquals(" 例 ", patch.getString("title"))
        assertFalse(patch.has("body_text"))
        assertEquals("\n\tobj.x  \n\n", patch.getJSONObject("body_json").getString("content"))
        assertEquals("source", patch.getJSONObject("body_json").getJSONObject("clip_ingest").getString("hash"))
        assertEquals("old", before.getJSONObject("body_json").getString("content"))
        assertFalse(titleValid("段落\n改行"))
        assertFalse(titleValid("字".repeat(20_001)))
    }

    @Test fun pageRejectsOtherParentsAndCrossProjectTargets() {
        val data = JSONObject().put("parent", row("dest")).put("nodes", JSONArray().put(row("child").put("parent_id", "dest")))
        val page = parsePage(data, "dest", null, false)
        assertTrue(page.accepts(Node(row())))
        assertFalse(page.accepts(Node(row("dest"))))
        assertFalse(page.accepts(Node(row().put("project_id", "other"))))
        assertFalse(page.copy(ancestors = listOf(row())).accepts(Node(row())))
        assertThrows(ProtocolError::class.java) { parsePage(data, "another", null, false) }
        assertThrows(ProtocolError::class.java) { parsePage(data, "dest", "other", false) }
    }

    @Test fun offlineWritesRetainTheBaseRevisionWithoutADirectSend() = runBlocking {
        val calls = mutableListOf<String>()
        val client = fake { method, args ->
            calls.add(method)
            assertEquals("knowledge_nodes", args[0])
            assertEquals("update", args[1])
            assertEquals("node", args[2])
            assertEquals("dest", (args[3] as JSONObject).text("parent_id"))
            assertEquals("version", args[4])
            "receipt"
        }
        assertFalse(client.commit(Mutation("move", "node", JSONObject().put("new_parent_id", "dest"), "version"), true))
        assertEquals(listOf("queueEdit"), calls)
    }

    @Test fun failedOnlineResponseDoesNotTurnIntoAnOfflineCopy() {
        var sends = 0
        val client = fake { method, args ->
            assertEquals("send", method)
            assertEquals("PATCH", args[0])
            assertEquals("version", args[4])
            sends++
            throw IOException()
        }
        // The reflective suspend fake wraps the checked transport exception.
        val error = assertThrows(UndeclaredThrowableException::class.java) {
            runBlocking { client.commit(Mutation("update", "n", JSONObject().put("title", "new"), "version"), false) }
        }
        assertTrue(error.cause is IOException)
        assertEquals(1, sends)
    }

    @Test fun fieldSaveUsesTheVersionSeenAtOpenAndNeverRereadsBeforeWriting() = runBlocking {
        val version = "2026-12-13T08:12:03.123456"
        val before = JSONObject().put("node_id", "n").put("field_id", "count").put("updated_at", version)
        val update = FieldUpdate("n", "count", before)
        before.put("updated_at", "2026-12-13T08:13:04.123456")
        val sent = mutableListOf<String>()
        val client = fake { method, args ->
            assertEquals("send", method)
            assertEquals("PUT", args[0])
            assertEquals("/api/docs/nodes/n/fields/count", args[1])
            assertEquals(3, (args[2] as JSONObject).getInt("value"))
            sent.add(args[4] as String)
            JsonReply(JSONObject().put("ok", true))
        }
        update.save(client, 3)
        FieldUpdate("n", "count", null).save(client, 3)
        assertEquals(listOf(version, "absent"), sent)
    }

    @Test fun conflictingFieldIsNeverRetriedOrDowngradedToAnUnconditionalPut() {
        val before = JSONObject().put("node_id", "n").put("field_id", "count")
        var calls = 0
        val client = fake { method, args ->
            assertEquals("send", method)
            assertEquals("absent", args[4])
            assertEquals(3, (args[2] as JSONObject).getInt("value"))
            calls++
            throw RequestError(409)
        }
        assertEquals(409, assertThrows(RequestError::class.java) {
            runBlocking { FieldUpdate("n", "count", before).save(client, 3) }
        }.status)
        assertEquals(0, calls)
        val conflict = assertThrows(UndeclaredThrowableException::class.java) {
            runBlocking { FieldUpdate("n", "count", null).save(client, 3) }
        }
        assertEquals(409, (conflict.cause as RequestError).status)
        assertEquals(1, calls)
    }

    @Test fun tokyoDateUsesClickTimeAndNotTheSystemTimeZone() {
        assertEquals("2026-12-31", jstDay(Instant.parse("2026-12-31T14:59:59Z")))
        assertEquals("2027-01-01", jstDay(Instant.parse("2026-12-31T15:00:00Z")))
    }

    @Test fun musicAndVideoReferencesStayBoundToTheActualItem() {
        val id = "a".repeat(22)
        val track = JSONObject().put("id", id).put("type", "track")
        assertNull(spotify(track.put("external_url", "https://example.org/track/$id")))
        assertNotNull(spotify(track.put("external_url", "https://open.spotify.com/track/$id")))
        assertNull(spotify(track.put("type", "playlist")))
        val media = row().put("node_id", "a").put("asset_id", "asset").put("size_bytes", 1)
        val first = albumOriginal(media).key
        assertNotEquals(first, albumOriginal(media.put("node_id", "b")).key)
        assertEquals(listOf("景色", "夜"), splitTags("景色 , 夜、景色"))
    }

    @Test fun uncertainRosterWriteReusesItsOperationAndPayload() {
        var pending: JSONObject? = null
        val actions = mutableListOf<String>()
        val sent = mutableListOf<String>()
        val client = fake { method, args ->
            when (method) {
                "readLocal" -> pending
                "writeLocal" -> { pending = args[1] as? JSONObject; Unit }
                "send" -> {
                    val body = args[2] as JSONObject
                    actions.add(body.str("action"))
                    assertEquals("token", body.getJSONObject("args").text("operation_id"))
                    if (body.str("action") == "upsert_note") {
                        sent.add(body.toString())
                        if (sent.size == 1) throw IOException()
                    }
                    JsonReply(JSONObject().put("data", JSONObject().put("state", "unknown")))
                }
                else -> error(method)
            }
        }
        val error = assertThrows(UndeclaredThrowableException::class.java) {
            runBlocking { client.submitNote("source", JSONObject().put("operation_id", "token").put("text", "note")) }
        }
        assertTrue(error.cause is IOException)
        assertNotNull(pending)
        assertThrows(IllegalStateException::class.java) { runBlocking { client.checkNote("other", true) } }
        assertTrue(runBlocking { client.checkNote("source", true) })
        assertEquals(listOf("upsert_note", "operation_status", "upsert_note"), actions)
        assertEquals(sent.first(), sent.last())
        assertNull(pending)
    }

    @Test fun resolveVisibleFieldsByUniqueSystemKeyBeforeComparingCanonicalIds() {
        val nodes = listOf(row("first"), row("next"))
        val fields = listOf(row("f1").put("system_key", "priority").put("name", "優先度"))
        val values = listOf(JSONObject().put("node_id", "first").put("field_id", "f1").put("value_number", 3),
            JSONObject().put("node_id", "next").put("field_id", "priority").put("value_number", 7))
        fun matches(field: String, catalog: List<JSONObject>) = evaluateSearch(
            JSONObject().put("and", JSONArray().put(JSONObject().put("field", field).put("op", ">").put("value", 1))),
            nodes, catalog, values, emptyList(), emptyList())
        assertEquals(listOf(nodes.first()), matches("priority", fields))
        assertEquals(listOf(nodes.first()), matches("優先度", fields))
        assertNull(matches("priority", fields + row("f2").put("system_key", "priority")))
        assertNull(matches("unknown", fields))
    }

    @Test fun savedQueriesRespectTagAncestryAndDenyUnknownConditions() {
        val tags = listOf(row("parent").put("name", "資料"), row("sub").put("parent_supertag_id", "parent"))
        val assignments = listOf(JSONObject().put("node_id", "n").put("supertag_id", "sub"))
        val node = row()
        val clause = JSONObject().put("tag_name", "資料")
        fun hits() = evaluateSearch(JSONObject().put("and", JSONArray().put(clause)), listOf(node),
            emptyList(), emptyList(), tags, assignments)
        assertEquals(listOf(node), hits())
        clause.put("include_descendants", false)
        assertTrue(hits()?.isEmpty() == true)
        clause.put("unrecognized", true)
        assertNull(hits())
    }

    @Test fun syncFallbackIsBoundedReadableAndCannotGrantOfflineWrite() {
        val rows = listOf(row("parent"), row("child").put("parent_id", "parent"),
            row("outside").put("parent_id", "parent").put("docs_library_id", "elsewhere"),
            row("archived").put("parent_id", "parent").put("archived_at", "time"))
        val page = cachedBranch(rows, "parent", null)
        assertTrue(page.offline)
        assertFalse(page.createRoot)
        assertEquals(listOf("child"), page.nodes.map { it.id })
        assertFalse(page.nodes.single().edit)
        assertEquals("write", rows[1].str("permission"))
        assertThrows(IOException::class.java) { cachedBranch(rows, "parent", "project") }
    }

    @Test fun referencesKeepDirectionAndRequireVisibleScopeWhenOffline() {
        val known = listOf(row("source", "参照元"), row("body", "本文"), row("dest", "参照先"),
            row("other", "別の案件").put("project_id","other"), row("archived", "非表示").put("archived_at", "then"))
        fun edge(a: String, b: String) = JSONObject().put("source_node_id",a).put("target_node_id",b)
        val edges = listOf(edge("source","body"), edge("body","dest"), edge("body","dest"), edge("body","other"),
            edge("body","body"), edge("source","dest"), edge("body","archived"), edge("body","missing"))
        val active = known.map { if (it.text("id") == "other") it else it.put("project_id","p") }
        val found = resolvePageLinks("body", "p", edges, active, true)
        assertEquals(listOf("source","dest"), found.map { it.id })
        assertEquals(listOf(false,true), found.map { it.outgoing })
        assertEquals(listOf("参照元","参照先"), found.map { it.title })
        assertTrue(resolvePageLinks("body", "p", edges, emptyList(), true).isEmpty())
    }

    @Test fun outlineMarkerSpecProvidesOnlyToggleCueForParentRows() {
        val leaf = outlineMarkerSpec(hasChildren = false, expanded = false)
        assertFalse(leaf.showToggle)
        assertNull(leaf.toggleDescription)

        val collapsedParent = outlineMarkerSpec(hasChildren = true, expanded = false)
        assertTrue(collapsedParent.showToggle)
        assertEquals("展開", collapsedParent.toggleDescription)

        val expandedParent = outlineMarkerSpec(hasChildren = true, expanded = true)
        assertTrue(expandedParent.showToggle)
        assertEquals("折りたたむ", expandedParent.toggleDescription)
    }

    @Test fun dayPageSupportsDirectParagraphOutlineAndNestedChildren() = runBlocking {
        val dayRaw = row("day-2026-12-25", "2026年12月25日")
            .put("node_type", "day")
            .put("day_date", "2026-12-25")
        val paragraphBody = JSONObject().put("format", "doc_block").put("block_type", "paragraph")
        val leafRaw = row("line-1", "ISMS受講").put("parent_id", "day-2026-12-25").put("body_json", paragraphBody)
        val groupRaw = row("line-2", "午後の作業").put("parent_id", "day-2026-12-25").put("body_json", paragraphBody)
        val childRaw = row("line-2-1", "資料確認").put("parent_id", "line-2").put("body_json", paragraphBody)

        val dayBranch = parsePage(
            JSONObject()
                .put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(leafRaw, groupRaw)))
                .put("has_children_ids", JSONArray(listOf("line-2"))),
            "day-2026-12-25",
            null,
            false,
        )
        val childBranch = parsePage(
            JSONObject()
                .put("parent", groupRaw)
                .put("nodes", JSONArray(listOf(childRaw)))
                .put("has_children_ids", JSONArray()),
            "line-2",
            null,
            false,
        )

        val dayNode = requireNotNull(dayBranch.parent)
        assertFalse(dayNode.edit)
        assertTrue(dayNode.add)

        val leafNode = dayBranch.nodes[0]
        assertTrue(leafNode.edit)
        assertTrue(leafNode.add)
        assertFalse(leafNode.typed)
        assertFalse(dayBranch.showsSource(leafNode))

        val created = newData("line-3", dayNode, "paragraph", "追加メモ", "", "")
        assertEquals("day-2026-12-25", created.getString("parent_id"))
        assertEquals("paragraph", created.getJSONObject("body_json").getString("block_type"))

        val updated = editData(leafNode, "ISMS受講（完了）", "", "")
        assertEquals("ISMS受講（完了）", updated.getString("title"))
        assertFalse(updated.has("body_json"))

        val tree = DocTree(this) { id, _ ->
            assertEquals("line-2", id)
            childBranch
        }
        assertEquals(listOf("line-1", "line-2"), tree.rows(dayBranch).map { it.node.id })
        tree.toggle("line-2")
        yield()
        val expandedRows = tree.rows(dayBranch)
        assertEquals(listOf("line-1", "line-2", "line-2-1"), expandedRows.map { it.node.id })
        assertEquals(listOf(0, 0, 1), expandedRows.map { it.depth })
        tree.toggle("line-2")
        assertEquals(listOf("line-1", "line-2"), tree.rows(dayBranch).map { it.node.id })
    }

    @Test fun recordTableMatchesSameNameSupertagAndPreservesNonRecordChildren() {
        val ledgerPage = Node(row("ledger-root", "アプリケーション台帳"))
        val ruleChild = Node(row("rule-node", "運用ルール・新規ポートの予約方法").put("parent_id", "ledger-root"))
        val rec1 = Node(row("rec-3000", "TCP 03000｜41_AoiTalk｜FastAPI").put("parent_id", "ledger-root"))
        val rec2 = Node(row("rec-16333", "TCP 16333｜41_AoiTalk｜Qdrant").put("parent_id", "ledger-root"))
        val tag = JSONObject()
            .put("id", "tag-ledger")
            .put("name", "アプリケーション台帳")
            .put("config_json", JSONObject().put("default_layout", "table").put("registry_root_id", "ledger-root"))
            .put("pinned_field_ids", JSONArray())
        val cardTag = JSONObject()
            .put("id", "tag-card")
            .put("name", "Card")
            .put("config_json", JSONObject().put("default_layout", "cards"))

        val target = resolveRecordTableTarget(ledgerPage, listOf(cardTag, tag))
        assertNotNull(target)
        assertEquals("tag-ledger", target!!.tag.str("id"))
        assertEquals("records", target.mode)
        assertFalse(target.showTitle)
        assertNull(resolveRecordTableTarget(Node(row("card-page", "Card")), listOf(cardTag)))
        assertNull(resolveRecordTableTarget(Node(row("plain-page", "通常メモ")), listOf(tag)))

        val fields = listOf(
            JSONObject().put("id", "f-date").put("supertag_id", "tag-ledger").put("name", "台帳確認日").put("field_type", "date").put("sort_order", 8.0),
            JSONObject().put("id", "f-port").put("supertag_id", "tag-ledger").put("name", "台帳ポート番号").put("field_type", "number").put("sort_order", 1.0),
            JSONObject().put("id", "f-repo").put("supertag_id", "tag-ledger").put("name", "台帳リポジトリ").put("field_type", "text").put("sort_order", 2.0),
            JSONObject().put("id", "f-state").put("supertag_id", "tag-ledger").put("name", "台帳状態").put("field_type", "options").put("sort_order", 5.0),
        )
        val stFields = listOf(
            JSONObject().put("supertag_id", "tag-ledger").put("field_id", "f-port").put("sort_order", 1.0),
            JSONObject().put("supertag_id", "tag-ledger").put("field_id", "f-repo").put("sort_order", 2.0),
            JSONObject().put("supertag_id", "tag-ledger").put("field_id", "f-state").put("sort_order", 5.0),
            JSONObject().put("supertag_id", "tag-ledger").put("field_id", "f-date").put("sort_order", 8.0),
        )
        val links = listOf(
            JSONObject().put("node_id", "rec-3000").put("supertag_id", "tag-ledger"),
            JSONObject().put("node_id", "rec-16333").put("supertag_id", "tag-ledger"),
        )
        val values = listOf(
            JSONObject().put("node_id", "rec-3000").put("field_id", "f-port").put("value_number", 3000.0),
            JSONObject().put("node_id", "rec-3000").put("field_id", "f-repo").put("value_text", "41_AoiTalk"),
            JSONObject().put("node_id", "rec-3000").put("field_id", "f-state").put("value_text", "稼働確認"),
            JSONObject().put("node_id", "rec-3000").put("field_id", "f-date").put("value_datetime", "2026-12-08T00:00:00"),
            JSONObject().put("node_id", "rec-16333").put("field_id", "f-port").put("value_number", 16333.0),
            JSONObject().put("node_id", "rec-16333").put("field_id", "f-repo").put("value_text", "41_AoiTalk"),
        )

        val table = buildLocalRecordTable(target, listOf(ruleChild, rec1, rec2), emptyMap(), links, stFields, fields, values)
        assertNotNull(table)
        assertEquals(listOf("台帳ポート番号", "台帳リポジトリ", "台帳状態", "台帳確認日"), table!!.columns.map { it.name })
        assertEquals(2, table.rows.size)
        assertEquals("3000", table.rows[0].cells["f-port"])
        assertEquals("41_AoiTalk", table.rows[0].cells["f-repo"])
        assertEquals("稼働確認", table.rows[0].cells["f-state"])
        assertEquals("2026-12-08", table.rows[0].cells["f-date"])
        // 空セルは「?」ではなく空欄
        assertEquals("16333", table.rows[1].cells["f-port"])
        assertEquals("", table.rows[1].cells["f-state"])
        assertEquals("", table.rows[1].cells["f-date"])
        // 非レコード子は hiddenIds に入らず通常アウトラインに残る
        assertFalse("rule-node" in table.hiddenIds)
        assertTrue("rec-3000" in table.hiddenIds)
        assertTrue("rec-16333" in table.hiddenIds)
    }

    @Test fun recordTableSkipsFolderPagesWithNoTaggedChildren() {
        val folder = Node(row("impressions", "感想"))
        val child = Node(row("movies", "映画").put("parent_id", "impressions"))
        val tag = JSONObject().put("id", "tag-imp").put("name", "感想")
        // 表示形式の指定がない同名 Supertag は表にしない
        assertNull(resolveRecordTableTarget(folder, listOf(tag)))
        tag.put("config_json", JSONObject().put("default_layout", "table"))
        val target = resolveRecordTableTarget(folder, listOf(tag))
        assertNotNull(target)
        assertTrue(target!!.showTitle)
        val table = buildLocalRecordTable(target, listOf(child), emptyMap(), emptyList(), emptyList(), emptyList(), emptyList())
        assertNull(table)
    }

    @Test fun recordTableFormatsReferenceWithoutRawUuidAndLoadsOnlineWithinLocalRowLimit() = runBlocking {
        val ledgerRaw = row("ledger-root", "アプリケーション台帳")
        val ruleRaw = row("rule-node", "運用ルール").put("parent_id", "ledger-root")
        val rec1Raw = row("rec-3000", "TCP 03000").put("parent_id", "ledger-root")
        val rec2Raw = row("rec-3001", "TCP 03001").put("parent_id", "ledger-root")
        val tag = JSONObject()
            .put("id", "tag-ledger")
            .put("name", "アプリケーション台帳")
            .put("config_json", JSONObject().put("default_layout", "table").put("registry_root_id", "ledger-root"))
        val fPort = JSONObject().put("id", "f-port").put("supertag_id", "tag-ledger").put("name", "ポート").put("field_type", "number").put("sort_order", 1.0)
        val fRef = JSONObject().put("id", "f-ref").put("supertag_id", "tag-ledger").put("name", "関連").put("field_type", "reference").put("sort_order", 2.0)

        assertEquals("参照先", formatRecordCell(fRef, JSONObject().put("target_node_id", "11111111-2222-3333-4444-555555555555")))

        val branch = parsePage(
            JSONObject()
                .put("parent", ledgerRaw)
                .put("nodes", JSONArray(listOf(ruleRaw, rec1Raw, rec2Raw)))
                .put("has_children_ids", JSONArray()),
            "ledger-root",
            null,
            false,
        )

        val localRowLimits = mutableListOf<Int>()
        val remoteNodesCalled = mutableListOf<String>()
        val client = fake { method, args ->
            when (method) {
                "localRows" -> {
                    val tableName = args[0] as String
                    val limit = args[1] as Int
                    localRowLimits.add(limit)
                    assertTrue("limit must stay within MemoryStore 1..1000", limit in 1..1000)
                    when (tableName) {
                        "knowledge_node_supertags" -> listOf(JSONObject().put("node_id", "rec-3000").put("supertag_id", "tag-ledger"))
                        "knowledge_supertag_fields" -> listOf(JSONObject().put("supertag_id", "tag-ledger").put("field_id", "f-port").put("sort_order", 1.0))
                        "knowledge_fields" -> listOf(fPort)
                        "knowledge_field_values" -> listOf(JSONObject().put("node_id", "rec-3000").put("field_id", "f-port").put("value_number", 3000.0))
                        else -> emptyList()
                    }
                }
                "get" -> {
                    val path = args[0] as String
                    remoteNodesCalled.add(path)
                    when {
                        path.endsWith("/rule-node") -> throw IOException("simulated transient single-node failure")
                        path.endsWith("/rec-3000") -> JsonReply(JSONObject()
                            .put("node", rec1Raw)
                            .put("supertags", JSONArray(listOf(tag)))
                            .put("fields", JSONArray(listOf(fPort, fRef)))
                            .put("supertag_fields", JSONArray(listOf(
                                JSONObject().put("supertag_id", "tag-ledger").put("field_id", "f-port").put("sort_order", 1.0),
                                JSONObject().put("supertag_id", "tag-ledger").put("field_id", "f-ref").put("sort_order", 2.0),
                            )))
                            .put("field_values", JSONArray(listOf(
                                JSONObject().put("node_id", "rec-3000").put("field_id", "f-port").put("value_number", 3000.0),
                                JSONObject().put("node_id", "rec-3000").put("field_id", "f-ref").put("target_node_id", "target-uuid"),
                            ))))
                        path.endsWith("/rec-3001") -> JsonReply(JSONObject()
                            .put("node", rec2Raw)
                            .put("supertags", JSONArray(listOf(tag)))
                            .put("fields", JSONArray(listOf(fPort, fRef)))
                            .put("supertag_fields", JSONArray(listOf(
                                JSONObject().put("supertag_id", "tag-ledger").put("field_id", "f-port").put("sort_order", 1.0),
                                JSONObject().put("supertag_id", "tag-ledger").put("field_id", "f-ref").put("sort_order", 2.0),
                            )))
                            .put("field_values", JSONArray(listOf(
                                JSONObject().put("node_id", "rec-3001").put("field_id", "f-port").put("value_number", 3001.0),
                            ))))
                        else -> throw RequestError(404)
                    }
                }
                else -> error("unexpected method: $method")
            }
        }

        val emissions = mutableListOf<RecordTableData?>()
        loadRecordTable(client, branch, null, listOf(tag)) { emissions.add(it) }

        assertTrue(localRowLimits.isNotEmpty())
        assertTrue(localRowLimits.all { it in 1..1000 })
        // オンライン時はローカルプレビューだけで止まらず、サーバー上の最新2件（rec-3000, rec-3001）で上書きされる
        assertEquals(3, remoteNodesCalled.size)
        val finalTable = emissions.last()
        assertNotNull(finalTable)
        assertEquals(listOf("rec-3000", "rec-3001"), finalTable!!.rows.map { it.node.id })
        assertEquals("参照先", finalTable.rows[0].cells["f-ref"])
        assertEquals("", finalTable.rows[1].cells["f-ref"])
        assertFalse(finalTable.loadingMore)
        assertFalse("rule-node" in finalTable.hiddenIds)
    }

    @Test fun loadRecordTablePropagatesCancellation() = runBlocking {
        val ledgerRaw = row("ledger-root", "アプリケーション台帳")
        val rec1Raw = row("rec-3000", "TCP 03000").put("parent_id", "ledger-root")
        val tag = JSONObject().put("id", "tag-ledger").put("name", "アプリケーション台帳")
            .put("config_json", JSONObject().put("default_layout", "table"))
        val branch = parsePage(
            JSONObject().put("parent", ledgerRaw).put("nodes", JSONArray(listOf(rec1Raw))).put("has_children_ids", JSONArray()),
            "ledger-root",
            null,
            false,
        )
        val client = fake { method, _ ->
            when (method) {
                "localRows" -> emptyList<JSONObject>()
                "get" -> throw CancellationException("cancelled")
                else -> error("unexpected: $method")
            }
        }
        var cancelled = false
        try {
            loadRecordTable(client, branch, null, listOf(tag)) {}
        } catch (_: CancellationException) {
            cancelled = true
        }
        assertTrue("CancellationException must not be swallowed", cancelled)
    }

    @Test fun sortOrderCalculationHandlesMidpointEndsPaginationAndCollisions() {
        assertEquals(1.0, sortOrderBetween(null, null)!!, 1e-9)
        assertEquals(0.0, sortOrderBetween(null, 1.0)!!, 1e-9)
        assertEquals(3.0, sortOrderBetween(2.0, null)!!, 1e-9)
        assertEquals(1.5, sortOrderBetween(1.0, 2.0)!!, 1e-9)
        assertNull(sortOrderBetween(1.0, 1.0))
        assertNull(sortOrderBetween(2.0, 1.0))

        val n1 = Node(row("a", "A").put("sort_order", 1.0))
        val n2 = Node(row("b", "B").put("sort_order", 2.0))
        assertEquals(0.0, computeInsertSortOrder(listOf(n1, n2), 0, hasMore = false)!!, 1e-9)
        assertEquals(1.5, computeInsertSortOrder(listOf(n1, n2), 1, hasMore = false)!!, 1e-9)
        assertEquals(3.0, computeInsertSortOrder(listOf(n1, n2), 2, hasMore = false)!!, 1e-9)
        // When paginated and next sibling is unknown, refuse guessing at tail until next page is fetched.
        assertNull(computeInsertSortOrder(listOf(n1, n2), 2, hasMore = true))
        assertEquals(2.25, computeInsertSortOrder(listOf(n1, n2), 2, hasMore = true, nextPageFirstSortOrder = 2.5)!!, 1e-9)
    }

    @Test fun indentAndOutdentTargetsRespectBoundsChildrenAndPermissions() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val aRaw = row("a", "親A").put("parent_id", "day").put("sort_order", 1.0)
        val bRaw = row("b", "親B").put("parent_id", "day").put("sort_order", 2.0)
        val roRaw = row("ro", "読取専用").put("parent_id", "day").put("sort_order", 3.0).put("permission", "read")
        val cRaw = row("c", "後ろの行").put("parent_id", "day").put("sort_order", 4.0)
        val codeRaw = row("code", "コード").put("parent_id", "day").put("sort_order", 5.0)
            .put("body_json", JSONObject().put("format", "doc_block").put("block_type", "code").put("content", "x"))
        val childRaw = row("a1", "子A1").put("parent_id", "a").put("sort_order", 1.0)

        val rootBranch = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(aRaw, bRaw, roRaw, cRaw, codeRaw)))
                .put("has_children_ids", JSONArray(listOf("a"))),
            "day", null, false,
        )
        val aBranch = parsePage(
            JSONObject().put("parent", aRaw)
                .put("nodes", JSONArray(listOf(childRaw)))
                .put("has_children_ids", JSONArray()),
            "a", null, false,
        )
        val tree = DocTree(this) { id, _ -> if (id == "a") aBranch else error(id) }
        tree.toggle("a")
        yield()
        val rows = tree.rows(rootBranch)
        val byId = rows.associateBy { it.node.id }

        // First row cannot indent; top-level row cannot outdent
        assertFalse(canIndentRow(byId["a"]!!))
        assertFalse(canOutdentRow(byId["a"]!!, rows, "day"))
        // Second row can indent under A, cannot outdent above root
        assertTrue(canIndentRow(byId["b"]!!))
        assertEquals("a", findIndentPreviousSibling(byId["b"]!!)?.id)
        assertFalse(canOutdentRow(byId["b"]!!, rows, "day"))
        // Child a1 cannot indent (first child of A), CAN outdent to day right after A
        assertFalse(canIndentRow(byId["a1"]!!))
        assertTrue(canOutdentRow(byId["a1"]!!, rows, "day"))
        val (grand, idx) = findOutdentTarget(byId["a1"]!!, rows, "day")!!
        assertEquals("day", grand.parent?.id)
        assertEquals(1, idx)
        // Row after read-only sibling cannot indent (prev.add == false)
        assertFalse(canIndentRow(byId["c"]!!))
        // Read-only row and code row cannot indent
        assertFalse(canIndentRow(byId["ro"]!!))
        assertFalse(canIndentRow(byId["code"]!!))
    }

    @Test fun offlineMoveIncludesSortOrderInOutboxPatch() = runBlocking {
        var capturedPatch: JSONObject? = null
        val client = fake { method, args ->
            assertEquals("queueEdit", method)
            assertEquals("knowledge_nodes", args[0])
            assertEquals("update", args[1])
            assertEquals("n1", args[2])
            capturedPatch = args[3] as JSONObject
            "receipt"
        }
        val movePayload = JSONObject().put("new_parent_id", "p2").put("sort_order", 2.5).put("leave_reference", false)
        assertFalse(client.commit(Mutation("move", "n1", movePayload, "v1"), offline = true))
        assertEquals("p2", capturedPatch?.getString("parent_id"))
        assertEquals(2.5, capturedPatch!!.getDouble("sort_order"), 1e-9)
    }

    @Test fun enterCreatesDraftDiscardsEmptyAndSerializesCreateUpdateAndIndent() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val parentRaw = row("p1", "親").put("parent_id", "day").put("sort_order", 1.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(parentRaw)))
                .put("has_children_ids", JSONArray()),
            "day", null, false,
        )
        val createGate = CompletableDeferred<Unit>()
        val ops = mutableListOf<String>()
        var createCount = 0
        val client = fake { method, args ->
            when (method) {
                "send" -> {
                    val verb = args[0] as String
                    val path = args[1] as String
                    val body = args[2] as JSONObject
                    val expected = args[4] as? String
                    when {
                        verb == "POST" && path == "/api/docs/nodes" -> {
                            createCount++
                            ops.add("create:${body.getString("id")}:${body.getString("title")}:${body.getDouble("sort_order")}")
                            runBlocking { createGate.await() }
                            JsonReply(JSONObject().put("node",
                                row(body.getString("id"), body.getString("title"))
                                    .put("parent_id", body.getString("parent_id"))
                                    .put("sort_order", body.getDouble("sort_order"))
                                    .put("updated_at", "v-created")))
                        }
                        verb == "PATCH" -> {
                            ops.add("update:${body.getString("title")}:$expected")
                            JsonReply(JSONObject().put("node",
                                row(path.substringAfterLast('/'), body.getString("title"))
                                    .put("parent_id", "day")
                                    .put("sort_order", 2.0)
                                    .put("updated_at", "v-updated")))
                        }
                        verb == "POST" && path.endsWith("/move") -> {
                            ops.add("move:${body.getString("new_parent_id")}:${body.getDouble("sort_order")}:$expected")
                            JsonReply(JSONObject().put("node",
                                row(path.substringBefore("/move").substringAfterLast('/'), "子1")
                                    .put("parent_id", body.getString("new_parent_id"))
                                    .put("sort_order", body.getDouble("sort_order"))
                                    .put("updated_at", "v-moved")))
                        }
                        else -> error("unexpected $verb $path")
                    }
                }
                else -> error("unexpected $method")
            }
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { id, _ ->
            parsePage(JSONObject().put("parent", parentRaw).put("nodes", JSONArray()).put("has_children_ids", JSONArray()),
                id, null, false)
        }
        val focused = mutableListOf<String>()
        var seq = 0
        val session = OutlineSession(
            scope = this,
            client = client,
            edits = edits,
            tree = tree,
            getRootPage = { rootPage },
            setRootPage = { rootPage = it },
            loadRootNextPage = { it },
            onFocusRequest = { focused.add(it) },
            newIdProvider = { "new-${++seq}" },
        )

        // 1. Enter creates an empty draft row and focuses it; leaving without typing discards it.
        val p1Row = tree.rows(rootPage).single()
        val p1Draft = edits.draft(p1Row.node).also { session.bindDraft(it) }
        session.onEnter(p1Row, p1Draft)
        yield()
        assertEquals(listOf("p1", "new-1"), rootPage.nodes.map { it.id })
        assertEquals("new-1", focused.last())
        assertEquals(0, createCount)
        session.discardIfEmpty("new-1")
        assertEquals(listOf("p1"), rootPage.nodes.map { it.id })
        assertNull(edits.existing("new-1"))

        // 2. Enter -> rapid typing while create is queued -> no duplicate create, then update + indent serialize with fresh versions
        session.onEnter(tree.rows(rootPage).single(), p1Draft)
        yield()
        assertEquals(listOf("p1", "new-2"), rootPage.nodes.map { it.id })
        val d2 = edits.existing("new-2")!!
        d2.change("子", local = false)
        // Second keystroke while create is queued must not double-create
        d2.change("子A", local = false)
        createGate.complete(Unit)
        repeat(10) { yield() }
        assertEquals(1, createCount)
        assertEquals("v-created", d2.base.updated)

        // Subsequent edit + immediate indent flushes update with v-created, then moves with v-updated
        d2.change("子1", local = false)
        val new2Row = tree.rows(rootPage).last()
        session.indent(new2Row, d2)
        repeat(10) { yield() }

        assertEquals(1, createCount)
        assertEquals(listOf(
            "create:new-2:子A:2.0",
            "update:子1:v-created",
            "move:p1:1.0:v-updated",
        ), ops)
        // p1 is expanded and contains new-2 as its child with updated version
        val finalRows = tree.rows(rootPage)
        assertEquals(listOf("p1", "new-2"), finalRows.map { it.node.id })
        assertEquals(listOf(0, 1), finalRows.map { it.depth })
        assertEquals("v-moved", d2.base.updated)
        assertEquals("子1", d2.value)
    }

    @Test fun failedMoveRollsBackTreeAndPreservesText() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val aRaw = row("a", "親").put("parent_id", "day").put("sort_order", 1.0)
        val bRaw = row("b", "子").put("parent_id", "day").put("sort_order", 2.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(aRaw, bRaw)))
                .put("has_children_ids", JSONArray()),
            "day", null, false,
        )
        val client = fake { method, _ ->
            if (method == "send") throw IOException("network down")
            error(method)
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { id, _ ->
            parsePage(JSONObject().put("parent", aRaw).put("nodes", JSONArray()).put("has_children_ids", JSONArray()),
                id, null, false)
        }
        val session = OutlineSession(
            scope = this,
            client = client,
            edits = edits,
            tree = tree,
            getRootPage = { rootPage },
            setRootPage = { rootPage = it },
            loadRootNextPage = { it },
            onFocusRequest = {},
        )
        val bRow = tree.rows(rootPage)[1]
        val bDraft = edits.draft(bRow.node).also { session.bindDraft(it) }
        session.indent(bRow, bDraft)
        repeat(5) { yield() }

        // Rolled back to root level, text preserved, short error shown
        val rows = tree.rows(rootPage)
        assertEquals(listOf("a", "b"), rows.map { it.node.id })
        assertEquals(listOf(0, 0), rows.map { it.depth })
        assertEquals("子", bDraft.value)
        assertNotNull(session.notice)
    }

    @Test fun bug1_offlineCreatedRowStaysEditableMovableAndQueuesOrderedOutbox() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val p1Raw = row("p1", "親").put("parent_id", "day").put("sort_order", 1.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray()),
            "day", null, offline = true,
        )
        val queued = mutableListOf<Triple<String, String, JSONObject>>()
        val client = fake { method, args ->
            assertEquals("queueEdit", method)
            assertEquals("knowledge_nodes", args[0])
            queued.add(Triple(args[1] as String, args[2] as String, JSONObject((args[3] as JSONObject).toString())))
            "receipt-${queued.size}"
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { _, _ -> throw IOException("offline") }
        var seq = 0
        val session = OutlineSession(
            scope = this,
            client = client,
            edits = edits,
            tree = tree,
            getRootPage = { rootPage },
            setRootPage = { rootPage = it },
            loadRootNextPage = { throw IOException("offline") },
            onFocusRequest = {},
            newIdProvider = { "off-${++seq}" },
        )
        val p1Row = tree.rows(rootPage).single()
        val p1Draft = edits.draft(p1Row.node).also { session.bindDraft(it) }
        session.onEnter(p1Row, p1Draft)
        yield()

        val draft = edits.existing("off-1")!!
        draft.change("o", local = true)
        repeat(5) { yield() }

        val nodeAfterFirstChar = rootPage.nodes.first { it.id == "off-1" }
        assertTrue("offline created row must remain editable after first char", nodeAfterFirstChar.edit)
        assertTrue("offline created row must remain movable after first char", nodeAfterFirstChar.move)

        draft.change("offchild", local = true)
        assertTrue(draft.flushNow())
        val rowToIndent = tree.rows(rootPage).first { it.node.id == "off-1" }
        session.indent(rowToIndent, draft)
        repeat(5) { yield() }

        assertEquals(listOf("create", "update", "update"), queued.map { it.first })
        assertEquals(listOf("off-1", "off-1", "off-1"), queued.map { it.second })
        assertEquals("o", queued[0].third.getString("title"))
        assertEquals("offchild", queued[1].third.getString("title"))
        assertEquals("p1", queued[2].third.getString("parent_id"))
        assertEquals(1.0, queued[2].third.getDouble("sort_order"), 1e-9)
    }

    @Test fun bug2_offlineIndentUsesEmptyBranchWithoutFetchAndUsesCachedChildren() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val aRaw = row("a", "子なし親").put("parent_id", "day").put("sort_order", 1.0)
        val bRaw = row("b", "動かす行").put("parent_id", "day").put("sort_order", 2.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(aRaw, bRaw)))
                .put("has_children_ids", JSONArray()),
            "day", null, offline = true,
        )
        var browseCalls = 0
        val queued = mutableListOf<JSONObject>()
        val client = fake { method, args ->
            assertEquals("queueEdit", method)
            queued.add(JSONObject((args[3] as JSONObject).toString()))
            "r1"
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { _, _ ->
            browseCalls++
            throw IOException("offline")
        }
        val session = OutlineSession(
            scope = this,
            client = client,
            edits = edits,
            tree = tree,
            getRootPage = { rootPage },
            setRootPage = { rootPage = it },
            loadRootNextPage = { throw IOException("offline") },
            onFocusRequest = {},
        )
        val bRow = tree.rows(rootPage)[1]
        val bDraft = edits.draft(bRow.node).also { session.bindDraft(it) }
        session.indent(bRow, bDraft)
        repeat(5) { yield() }

        assertEquals("must not fetch children when prev sibling is not in hasChildren", 0, browseCalls)
        assertNull(session.notice)
        val rows = tree.rows(rootPage).filterNot { it.footer }
        assertEquals(listOf("a", "b"), rows.map { it.node.id })
        assertEquals(listOf(0, 1), rows.map { it.depth })
        assertEquals(1, queued.size)
        assertEquals("a", queued.single().getString("parent_id"))

        // Part B: prev sibling HAS children cached on device -> uses cached children offline
        val cRaw = row("c", "子あり親").put("parent_id", "day").put("sort_order", 3.0)
        val dRaw = row("d", "子あり親の下へ").put("parent_id", "day").put("sort_order", 4.0)
        val cChildRaw = row("c1", "既存の子").put("parent_id", "c").put("sort_order", 5.0)
        rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(cRaw, dRaw)))
                .put("has_children_ids", JSONArray(listOf("c"))),
            "day", null, offline = true,
        )
        val cachedTree = DocTree(this) { id, _ ->
            if (id == "c") parsePage(
                JSONObject().put("parent", cRaw).put("nodes", JSONArray(listOf(cChildRaw))).put("has_children_ids", JSONArray()),
                "c", null, offline = true,
            ) else throw IOException("not cached")
        }
        val session2 = OutlineSession(
            scope = this, client = client, edits = edits, tree = cachedTree,
            getRootPage = { rootPage }, setRootPage = { rootPage = it },
            loadRootNextPage = { throw IOException("offline") }, onFocusRequest = {},
        )
        val dRow = cachedTree.rows(rootPage)[1]
        val dDraft = edits.draft(dRow.node).also { session2.bindDraft(it) }
        session2.indent(dRow, dDraft)
        repeat(5) { yield() }
        assertNull(session2.notice)
        assertEquals(listOf("c", "c1", "d"), cachedTree.rows(rootPage).filterNot { it.footer }.map { it.node.id })
        assertEquals(6.0, queued.last().getDouble("sort_order"), 1e-9)

        // Part C: prev sibling HAS children NOT cached on device -> short notice, row stays put
        val eRaw = row("e", "未キャッシュ親").put("parent_id", "day").put("sort_order", 7.0)
        val fRaw = row("f", "未キャッシュ親の下へ").put("parent_id", "day").put("sort_order", 8.0)
        rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(eRaw, fRaw)))
                .put("has_children_ids", JSONArray(listOf("e"))),
            "day", null, offline = true,
        )
        val fRow = cachedTree.rows(rootPage)[1]
        val fDraft = edits.draft(fRow.node).also { session2.bindDraft(it) }
        session2.indent(fRow, fDraft)
        repeat(5) { yield() }
        assertNotNull("offline indent into uncached parent must show a short reason", session2.notice)
        assertEquals(listOf("e", "f"), rootPage.nodes.map { it.id })
    }

    @Test fun bug3_enterInsertsNewRowSynchronouslyBeforeCoroutineDispatch() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val p1Raw = row("p1", "rapid1").put("parent_id", "day").put("sort_order", 1.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray()),
            "day", null, false,
        )
        val client = fake { method, args ->
            if (method == "send") {
                val body = args[2] as JSONObject
                JsonReply(JSONObject().put("node",
                    row(body.optString("id", "p1"), body.optString("title", "rapid1"))
                        .put("parent_id", "day").put("sort_order", 1.0).put("updated_at", "v2")))
            } else error(method)
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { _, _ -> error("unexpected") }
        val focused = mutableListOf<String>()
        var seq = 0
        val session = OutlineSession(
            scope = this,
            client = client,
            edits = edits,
            tree = tree,
            getRootPage = { rootPage },
            setRootPage = { rootPage = it },
            loadRootNextPage = { it },
            onFocusRequest = { focused.add(it) },
            newIdProvider = { "new-${++seq}" },
        )
        val p1Row = tree.rows(rootPage).single()
        val p1Draft = edits.draft(p1Row.node).also { session.bindDraft(it) }
        session.onEnter(p1Row, p1Draft)
        // Must ALREADY be inserted and focus requested synchronously without yield()
        assertEquals(listOf("p1", "new-1"), rootPage.nodes.map { it.id })
        assertEquals(listOf("new-1"), focused)
    }

    @Test fun bug3_rapidEnterIndentAndForwardedTypingPreservesAllTextAndHierarchy() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val p1Raw = row("p1", "rapid1").put("parent_id", "day").put("sort_order", 1.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray()),
            "day", null, false,
        )
        val networkGate = CompletableDeferred<Unit>()
        val createdNodes = mutableListOf<Triple<String, String, String>>()
        val client = fake { method, args ->
            assertEquals("send", method)
            val verb = args[0] as String
            val path = args[1] as String
            val body = args[2] as JSONObject
            runBlocking { networkGate.await() }
            when {
                verb == "POST" && path == "/api/docs/nodes" -> {
                    val id = body.getString("id")
                    val parentId = body.getString("parent_id")
                    val title = body.getString("title")
                    createdNodes.add(Triple(id, parentId, title))
                    JsonReply(JSONObject().put("node",
                        row(id, title).put("parent_id", parentId).put("sort_order", body.getDouble("sort_order"))
                            .put("updated_at", "v-$id")))
                }
                verb == "PATCH" -> {
                    val id = path.substringAfterLast('/')
                    val title = body.optString("title", "rapid1")
                    JsonReply(JSONObject().put("node",
                        row(id, title).put("parent_id", "day").put("sort_order", 1.0).put("updated_at", "v-$id-2")))
                }
                else -> error("$verb $path")
            }
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { _, _ -> error("should not fetch childless siblings") }
        var seq = 0
        val session = OutlineSession(
            scope = this, client = client, edits = edits, tree = tree,
            getRootPage = { rootPage }, setRootPage = { rootPage = it },
            loadRootNextPage = { it }, onFocusRequest = {},
            newIdProvider = { "r-${++seq}" },
        )

        // Rapid sequence while OS focus stays stuck on p1 and network is paused:
        // rapid1 -> Enter -> Indent -> "rapid2" -> Enter -> Indent -> "rapid3"
        val p1Row = tree.rows(rootPage).single()
        val p1Draft = edits.draft(p1Row.node).also { session.bindDraft(it) }
        session.onRowFocused("p1")
        session.onEnter(p1Row, p1Draft)
        assertEquals("r-1", session.activeRowId)
        assertTrue(session.isRedirectingFrom("p1"))

        session.indentActive()
        // Focus has NOT arrived at r-1 yet; keystrokes arrive on p1's BasicTextField shadow
        session.forwardShadowText("p1", "rapid1r", offline = false)
        session.forwardShadowText("p1", "rapid1rapid2", offline = false)
        assertEquals("rapid1", p1Draft.value)
        assertEquals("rapid2", edits.existing("r-1")!!.value)

        // Next Enter also arrives on p1 before focus moves
        val shadowAtEnter2 = androidx.compose.ui.text.input.TextFieldValue(
            "rapid1rapid2", androidx.compose.ui.text.TextRange(12),
        )
        session.onEnterActive(fromNodeId = "p1", currentShadow = shadowAtEnter2)
        assertEquals("r-2", session.activeRowId)
        session.indentActive()
        session.forwardShadowText("p1", "rapid1rapid2rapid3", offline = false)

        assertEquals("rapid1", p1Draft.value)
        assertEquals("rapid2", edits.existing("r-1")!!.value)
        assertEquals("rapid3", edits.existing("r-2")!!.value)

        // Release network and verify strict FIFO creation order & hierarchy
        networkGate.complete(Unit)
        repeat(15) { yield() }

        val rows = tree.rows(rootPage)
        assertEquals(listOf("p1", "r-1", "r-2"), rows.map { it.node.id })
        assertEquals(listOf(0, 1, 2), rows.map { it.depth })
        assertEquals(listOf("rapid1", "rapid2", "rapid3"), rows.map { it.node.title })
        assertEquals(listOf(Triple("r-1", "p1", "rapid2"), Triple("r-2", "r-1", "rapid3")), createdNodes)

        // Paginated branch: Enter decides target synchronously BEFORE next page finishes loading
        val pageGate = CompletableDeferred<Unit>()
        var pagedRoot = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray())
                .put("next_cursor", "cur-2"),
            "day", null, false,
        )
        val p2Raw = row("p2", "次ページ先頭").put("parent_id", "day").put("sort_order", 2.0)
        val createdOrders = mutableListOf<Double>()
        val pagedClient = fake { method, args ->
            assertEquals("send", method)
            val body = args[2] as JSONObject
            createdOrders.add(body.getDouble("sort_order"))
            JsonReply(JSONObject().put("node",
                row(body.getString("id"), body.getString("title"))
                    .put("parent_id", "day").put("sort_order", body.getDouble("sort_order")).put("updated_at", "vp")))
        }
        val pagedEdits = InlineEdits(pagedClient, this)
        val pagedSession = OutlineSession(
            scope = this, client = pagedClient, edits = pagedEdits,
            tree = DocTree(this) { _, _ -> error("unexpected") },
            getRootPage = { pagedRoot }, setRootPage = { pagedRoot = it },
            loadRootNextPage = { cur ->
                pageGate.await()
                cur.append(parsePage(
                    JSONObject().put("parent", dayRaw)
                        .put("nodes", JSONArray(listOf(p2Raw)))
                        .put("has_children_ids", JSONArray()),
                    "day", null, false,
                ))
            },
            onFocusRequest = {}, newIdProvider = { "pg-1" },
        )
        val firstRow = OutlineRow(pagedRoot, pagedRoot.nodes.single(), 0)
        val firstDraft = pagedEdits.draft(firstRow.node).also { pagedSession.bindDraft(it) }
        pagedSession.onEnter(firstRow, firstDraft)
        // Synchronously inserted and active BEFORE pageGate completes!
        assertEquals("pg-1", pagedSession.activeRowId)
        assertEquals(listOf("p1", "pg-1"), pagedRoot.nodes.map { it.id })
        pagedEdits.existing("pg-1")!!.change("次ページ前", local = false)
        pageGate.complete(Unit)
        repeat(10) { yield() }
        assertEquals(listOf(1.5), createdOrders)
    }

    @Test fun bug4_enterAtExpandedParentCreatesSiblingAndComputesScrollIndex() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val p1Raw = row("p1", "展開中の親").put("parent_id", "day").put("sort_order", 1.0)
        val p2Raw = row("p2", "次の兄弟").put("parent_id", "day").put("sort_order", 2.0)
        val children = (1..10).map { i ->
            row("c$i", "子$i").put("parent_id", "p1").put("sort_order", i.toDouble())
        }
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw, p2Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "day", null, false,
        )
        val childBranch = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(children))
                .put("has_children_ids", JSONArray()),
            "p1", null, false,
        )
        val client = fake { _, _ -> error("no network expected for empty enter") }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { id, _ -> if (id == "p1") childBranch else error(id) }
        tree.toggle("p1")
        yield()
        val focused = mutableListOf<String>()
        val session = OutlineSession(
            scope = this, client = client, edits = edits, tree = tree,
            getRootPage = { rootPage }, setRootPage = { rootPage = it },
            loadRootNextPage = { it }, onFocusRequest = { focused.add(it) },
            newIdProvider = { "after-p1" },
        )
        val p1Row = tree.rows(rootPage).first()
        val p1Draft = edits.draft(p1Row.node).also { session.bindDraft(it) }
        session.onEnter(p1Row, p1Draft)

        // Matches Web split: new sibling of p1 under day (between p1 and p2), positioned after expanded children
        assertEquals(listOf("p1", "after-p1", "p2"), rootPage.nodes.map { it.id })
        assertEquals(1.5, rootPage.nodes[1].sortOrder!!, 1e-9)
        val rows = tree.rows(rootPage)
        val rowIdx = rows.indexOfFirst { it.node.id == "after-p1" }
        assertEquals(11, rowIdx) // p1 + 10 children -> index 11
        assertEquals("after-p1", session.activeRowId)
        assertEquals("after-p1", session.pendingFocusId)
        assertEquals(listOf("after-p1"), focused)
        // LazyColumn has 1 header + rows.size + 1 footer => totalItemsCount = rows.size + 2
        assertEquals(12, computeOutlineScrollIndex(rows, "after-p1", totalItemsCount = rows.size + 2))
    }

    @Test fun bug5_unfocusedEmptyDraftIsDiscardedOnRowSwitchNextEnterAndLeave() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val p1Raw = row("p1", "親1").put("parent_id", "day").put("sort_order", 1.0)
        val p2Raw = row("p2", "親2").put("parent_id", "day").put("sort_order", 2.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw, p2Raw)))
                .put("has_children_ids", JSONArray()),
            "day", null, false,
        )
        val client = fake { method, _ -> error(method) }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { _, _ -> error("unexpected") }
        var seq = 0
        val session = OutlineSession(
            scope = this,
            client = client,
            edits = edits,
            tree = tree,
            getRootPage = { rootPage },
            setRootPage = { rootPage = it },
            loadRootNextPage = { it },
            onFocusRequest = {},
            newIdProvider = { "new-${++seq}" },
        )
        val p1Row = tree.rows(rootPage).first()
        val p1Draft = edits.draft(p1Row.node).also { session.bindDraft(it) }
        session.onEnter(p1Row, p1Draft)
        assertEquals(listOf("p1", "new-1", "p2"), rootPage.nodes.map { it.id })

        // Case 1: Switching focus to another row (p2) discards unfocused empty draft new-1
        session.onRowFocused("p2")
        assertEquals(listOf("p1", "p2"), rootPage.nodes.map { it.id })
        assertNull(edits.existing("new-1"))

        // Case 2: Pressing Enter on p1 again discards previous unfocused empty draft new-2
        session.onEnter(tree.rows(rootPage).first(), p1Draft)
        assertEquals(listOf("p1", "new-2", "p2"), rootPage.nodes.map { it.id })
        session.onEnter(tree.rows(rootPage).first(), p1Draft)
        assertEquals(listOf("p1", "new-3", "p2"), rootPage.nodes.map { it.id })
        assertNull(edits.existing("new-2"))

        // Case 3: Leaving the screen discards remaining unfocused empty draft new-3
        session.onLeave()
        assertEquals(listOf("p1", "p2"), rootPage.nodes.map { it.id })
        assertNull(edits.existing("new-3"))
    }

    @Test fun bug6_duplicateSortOrderRebalancesDenseSiblingsOnEnter() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val aRaw = row("a", "A").put("parent_id", "day").put("sort_order", 1.0).put("updated_at", "va")
        val bRaw = row("b", "B").put("parent_id", "day").put("sort_order", 1.0).put("updated_at", "vb")
        val cRaw = row("c", "C").put("parent_id", "day").put("sort_order", 4.0).put("updated_at", "vc")
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(aRaw, bRaw, cRaw)))
                .put("has_children_ids", JSONArray()),
            "day", null, false,
        )
        val patched = mutableListOf<Pair<String, Double>>()
        val created = mutableListOf<Triple<String, String, Double>>()
        val client = fake { method, args ->
            assertEquals("send", method)
            val verb = args[0] as String
            val path = args[1] as String
            val body = args[2] as JSONObject
            when {
                verb == "PATCH" -> {
                    val id = path.substringAfterLast('/')
                    val order = body.getDouble("sort_order")
                    patched.add(id to order)
                    JsonReply(JSONObject().put("node",
                        row(id, id.uppercase()).put("parent_id", "day").put("sort_order", order).put("updated_at", "v-$id-2")))
                }
                verb == "POST" && path == "/api/docs/nodes" -> {
                    val id = body.getString("id")
                    val title = body.getString("title")
                    val order = body.getDouble("sort_order")
                    created.add(Triple(id, title, order))
                    JsonReply(JSONObject().put("node",
                        row(id, title).put("parent_id", "day").put("sort_order", order).put("updated_at", "v-$id")))
                }
                else -> error("$verb $path")
            }
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { _, _ -> error("unexpected") }
        var seq = 0
        val session = OutlineSession(
            scope = this,
            client = client,
            edits = edits,
            tree = tree,
            getRootPage = { rootPage },
            setRootPage = { rootPage = it },
            loadRootNextPage = { it },
            onFocusRequest = {},
            newIdProvider = { "new-${++seq}" },
        )
        val aRow = tree.rows(rootPage).first()
        val aDraft = edits.draft(aRow.node).also { session.bindDraft(it) }
        session.onEnter(aRow, aDraft)
        yield()
        assertNull(session.notice)
        val newDraft = edits.existing("new-1")
        assertNotNull("enter between duplicate sort_orders must still create draft row", newDraft)
        newDraft!!.change("間", local = false)
        repeat(10) { yield() }

        assertEquals(listOf("b"), patched.map { it.first })
        assertEquals(1, created.size)
        val insertOrder = created.single().third
        val bNewOrder = patched.single().second
        assertTrue("1.0 < insertOrder < bNewOrder < 4.0", 1.0 < insertOrder && insertOrder < bNewOrder && bNewOrder < 4.0)
    }

    @Test fun bug6_precisionExhaustionAndConflictRetryOnceOnRebalance() = runBlocking {
        // Precision exhaustion: no Double strictly between 1.0 and Math.nextUp(1.0)
        val n1 = Node(row("a", "A").put("sort_order", 1.0))
        val n2 = Node(row("b", "B").put("sort_order", Math.nextUp(1.0)))
        val n3 = Node(row("c", "C").put("sort_order", 2.0))
        assertNull(sortOrderBetween(n1.sortOrder, n2.sortOrder))
        val plan = planSortOrderForInsert(listOf(n1, n2, n3), insertIndex = 1, hasMore = false) as SortOrderResult.Ready
        assertEquals(listOf("b"), plan.siblingUpdates.map { it.first.id })
        assertTrue(1.0 < plan.insertOrder && plan.insertOrder < plan.siblingUpdates.single().second && plan.siblingUpdates.single().second < 2.0)

        // 409 conflict on sibling PATCH -> reloads once and retries once
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val aRaw = row("a", "A").put("parent_id", "day").put("sort_order", 1.0).put("updated_at", "va")
        val bRaw = row("b", "B").put("parent_id", "day").put("sort_order", 1.0).put("updated_at", "vb-stale")
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw).put("nodes", JSONArray(listOf(aRaw, bRaw))).put("has_children_ids", JSONArray()),
            "day", null, false,
        )
        var patchAttempts = 0
        var reloads = 0
        var createdOrder: Double? = null
        val delegate = fake { method, _ -> error("unexpected $method") }
        val client = object : MobileClient by delegate {
            override suspend fun send(
                method: String,
                path: String,
                body: JSONObject?,
                query: Map<String, String>,
                expectedUpdatedAt: String?,
                idempotencyKey: String?,
            ): JsonReply {
                val payload = requireNotNull(body)
                return when {
                    method == "PATCH" -> {
                        patchAttempts++
                        if (expectedUpdatedAt == "vb-stale") throw RequestError(409)
                        val order = payload.getDouble("sort_order")
                        JsonReply(JSONObject().put("node",
                            row("b", "B").put("parent_id", "day").put("sort_order", order).put("updated_at", "vb-2")))
                    }
                    method == "POST" && path == "/api/docs/nodes" -> {
                        val order = payload.getDouble("sort_order")
                        createdOrder = order
                        JsonReply(JSONObject().put("node",
                            row(payload.getString("id"), payload.getString("title"))
                                .put("parent_id", "day").put("sort_order", order).put("updated_at", "vn")))
                    }
                    else -> error("$method $path")
                }
            }
        }
        val edits = InlineEdits(client, this)
        val session = OutlineSession(
            scope = this, client = client, edits = edits,
            tree = DocTree(this) { _, _ -> error("unexpected") },
            getRootPage = { rootPage }, setRootPage = { rootPage = it },
            loadRootNextPage = { it }, onFocusRequest = {},
            newIdProvider = { "retry-1" },
            reloadRootPage = {
                reloads++
                parsePage(
                    JSONObject().put("parent", dayRaw)
                        .put("nodes", JSONArray(listOf(aRaw, row("b", "B").put("parent_id", "day").put("sort_order", 1.0).put("updated_at", "vb-fresh"))))
                        .put("has_children_ids", JSONArray()),
                    "day", null, false,
                )
            },
        )
        val aRow = OutlineRow(rootPage, rootPage.nodes.first(), 0)
        session.onEnter(aRow, edits.draft(aRow.node).also { session.bindDraft(it) })
        edits.existing("retry-1")!!.change("競合後", local = false)
        repeat(10) { yield() }
        assertEquals(1, reloads)
        assertEquals(2, patchAttempts)
        val resolvedOrder = requireNotNull(createdOrder)
        assertTrue(resolvedOrder > 1.0)
    }

    @Test fun bug7_failedMovePreservesRowAddedDuringInFlightMove() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val aRaw = row("a", "親").put("parent_id", "day").put("sort_order", 1.0)
        val bRaw = row("b", "動かす行").put("parent_id", "day").put("sort_order", 2.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(aRaw, bRaw)))
                .put("has_children_ids", JSONArray()),
            "day", null, false,
        )
        val moveGate = CompletableDeferred<Unit>()
        val client = fake { method, args ->
            if (method == "send" && (args[1] as String).endsWith("/move")) {
                runBlocking { moveGate.await() }
                throw IOException("network down")
            }
            error(method)
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { id, _ ->
            parsePage(JSONObject().put("parent", aRaw).put("nodes", JSONArray()).put("has_children_ids", JSONArray()),
                id, null, false)
        }
        var seq = 0
        val session = OutlineSession(
            scope = this,
            client = client,
            edits = edits,
            tree = tree,
            getRootPage = { rootPage },
            setRootPage = { rootPage = it },
            loadRootNextPage = { it },
            onFocusRequest = {},
            newIdProvider = { "added-${++seq}" },
        )
        val bRow = tree.rows(rootPage)[1]
        val bDraft = edits.draft(bRow.node).also { session.bindDraft(it) }
        session.indent(bRow, bDraft)
        repeat(3) { yield() }

        // While move is in flight, user adds a new row on root
        val added = syntheticDraftNode("added-during-move", rootPage.parent!!, 3.0, "追加行")
        rootPage = rootPage.copy(nodes = rootPage.nodes + added)

        moveGate.complete(Unit)
        repeat(10) { yield() }

        val ids = rootPage.nodes.map { it.id }
        assertTrue("moved row b must be restored to root", "b" in ids)
        assertTrue("row added during in-flight move must NOT disappear", "added-during-move" in ids)
    }

    @Test fun bug8_flushClampsSelectionWhenServerReturnsShorterTitle() = runBlocking {
        val node = Node(row("n1", "old"))
        val client = fake { method, _ ->
            assertEquals("send", method)
            JsonReply(JSONObject().put("node", row("n1", "abc").put("updated_at", "v2")))
        }
        val edits = InlineEdits(client, this)
        val draft = edits.draft(node)
        draft.fieldValue = androidx.compose.ui.text.input.TextFieldValue(
            "abc   ",
            androidx.compose.ui.text.TextRange(6, 6),
        )
        assertTrue(draft.flushNow())
        assertEquals("abc", draft.fieldValue.text)
        assertEquals(androidx.compose.ui.text.TextRange(3, 3), draft.fieldValue.selection)

        val clamped = clampFieldValue(
            androidx.compose.ui.text.input.TextFieldValue(
                "abcdef",
                androidx.compose.ui.text.TextRange(5, 6),
                androidx.compose.ui.text.TextRange(2, 6),
            ),
            "ab",
        )
        assertEquals("ab", clamped.text)
        assertEquals(androidx.compose.ui.text.TextRange(2, 2), clamped.selection)
        assertNull(clamped.composition)
    }

    @Test fun bug8_imeNextCommitsCompositionAndEntersNextRow() = runBlocking {
        val client = fake { _, _ -> error("no network") }
        val edits = InlineEdits(client, this)
        val draft = edits.draft(Node(row("n1", "")))
        draft.fieldValue = androidx.compose.ui.text.input.TextFieldValue(
            "hello",
            androidx.compose.ui.text.TextRange(5),
            androidx.compose.ui.text.TextRange(0, 5),
        )
        var enteredText: String? = null
        var compositionAtEnter: androidx.compose.ui.text.TextRange? = androidx.compose.ui.text.TextRange(0, 1)
        commitCompositionAndEnter(draft) { d ->
            enteredText = d.value
            compositionAtEnter = d.fieldValue.composition
        }
        assertEquals("hello", enteredText)
        assertNull("composition must be cleared on IME Next", compositionAtEnter)
        assertNull(draft.fieldValue.composition)
    }

    @Test fun docsHistoryStackTracksSearchTreeReferencesAndAncestors() {
        val stack = DocsHistoryStack()
        // Open list A from search -> open record B from A -> pop returns to A with tab preserved
        stack.push(originId = "list-a", targetId = "record-b", tab = "本文", title = "モデルベンチマーク")
        val backToA = stack.pop()
        assertEquals(DocsHistoryEntry("list-a", "本文", "モデルベンチマーク", fromReference = false), backToA)
        assertTrue(stack.isEmpty())

        // Open B from A, follow reference C from B's 参照 tab -> pops in LIFO order with fromReference flag
        stack.push(originId = "list-a", targetId = "record-b", tab = "本文", title = "モデルベンチマーク", fromReference = false)
        stack.push(originId = "record-b", targetId = "ref-c", tab = "参照", title = "記録B", fromReference = true)
        assertEquals(2, stack.size)
        val firstPop = stack.pop()
        assertEquals(DocsHistoryEntry("record-b", "参照", "記録B", fromReference = true), firstPop)
        val secondPop = stack.pop()
        assertEquals(DocsHistoryEntry("list-a", "本文", "モデルベンチマーク", fromReference = false), secondPop)
        assertTrue(stack.isEmpty())

        // Duplicate consecutive origin does not grow the stack, and updates tab/title
        stack.push("list-a", "record-b", "本文", "旧題名", fromReference = false)
        stack.push("list-a", "record-c", "属性", "新題名", fromReference = true)
        assertEquals(1, stack.size)
        assertEquals(DocsHistoryEntry("list-a", "属性", "新題名", fromReference = true), stack.peek())

        // Same origin and target or null target is ignored
        stack.push("record-c", "record-c", "本文", "記録C")
        stack.push("record-c", null, "本文", "記録C")
        assertEquals(1, stack.size)

        // Ancestor click present in stack trims down to (and including) that ancestor
        stack.clear()
        stack.push("root-x", "list-a", "本文", "X")
        stack.push("list-a", "section-y", "本文", "A")
        stack.push("section-y", "record-b", "本文", "Y")
        stack.navigateToAncestor("list-a")
        assertEquals(listOf("root-x"), stack.snapshot().map { it.nodeId })

        // Ancestor click absent from stack clears stack
        stack.navigateToAncestor("outside-z")
        assertTrue(stack.isEmpty())
    }

    @Test fun docsHistoryStackEnforcesLimitAndClear() {
        val stack = DocsHistoryStack(maxSize = 20)
        for (i in 1..25) {
            stack.push("page-$i", "page-${i + 1}", "本文", "題名$i")
        }
        assertEquals(20, stack.size)
        assertEquals("page-6", stack.snapshot().first().nodeId)
        assertEquals("page-25", stack.peek()?.nodeId)
        stack.clear()
        assertTrue(stack.isEmpty())
    }

    @Test fun resolveDocsAddButtonModeHidesFabUntilSummaryAndTableResolved() {
        assertEquals(
            DocsAddButtonMode.None,
            resolveDocsAddButtonMode(
                canAdd = false,
                hasRecordTable = false,
                hasRecordSummary = true,
                recordTableResolved = true,
                recordSummaryResolved = true,
            ),
        )
        assertEquals(
            DocsAddButtonMode.Inline,
            resolveDocsAddButtonMode(
                canAdd = true,
                hasRecordTable = true,
                hasRecordSummary = false,
                recordTableResolved = true,
                recordSummaryResolved = true,
            ),
        )
        assertEquals(
            DocsAddButtonMode.Inline,
            resolveDocsAddButtonMode(
                canAdd = true,
                hasRecordTable = false,
                hasRecordSummary = true,
                recordTableResolved = true,
                recordSummaryResolved = true,
            ),
        )
        assertEquals(
            DocsAddButtonMode.None,
            resolveDocsAddButtonMode(
                canAdd = true,
                hasRecordTable = false,
                hasRecordSummary = false,
                recordTableResolved = true,
                recordSummaryResolved = false,
            ),
        )
        assertEquals(
            DocsAddButtonMode.None,
            resolveDocsAddButtonMode(
                canAdd = true,
                hasRecordTable = false,
                hasRecordSummary = false,
                recordTableResolved = false,
                recordSummaryResolved = true,
            ),
        )
        assertEquals(
            DocsAddButtonMode.Fab,
            resolveDocsAddButtonMode(
                canAdd = true,
                hasRecordTable = false,
                hasRecordSummary = false,
                recordTableResolved = true,
                recordSummaryResolved = true,
            ),
        )
    }

    @Test fun bug9_outdentingLastChildPrunesEmptyParentBranchWithoutOverlap() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val p1Raw = row("p1", "親").put("parent_id", "day").put("sort_order", 1.0)
        val c1Raw = row("c1", "子1").put("parent_id", "p1").put("sort_order", 1.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "day", null, false,
        )
        val p1Branch = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw)))
                .put("has_children_ids", JSONArray()),
            "p1", null, false,
        )
        val client = fake { method, args ->
            assertEquals("send", method)
            val path = args[1] as String
            val body = args[2] as JSONObject
            JsonReply(JSONObject().put("node",
                row(path.substringBefore("/move").substringAfterLast('/'), "子1")
                    .put("parent_id", body.getString("new_parent_id"))
                    .put("sort_order", body.getDouble("sort_order"))
                    .put("updated_at", "v-moved")))
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { id, _ -> if (id == "p1") p1Branch else error(id) }
        tree.toggle("p1")
        yield()
        val session = OutlineSession(
            scope = this, client = client, edits = edits, tree = tree,
            getRootPage = { rootPage }, setRootPage = { rootPage = it },
            loadRootNextPage = { it }, onFocusRequest = {},
        )
        val c1Row = tree.rows(rootPage).first { it.node.id == "c1" }
        val c1Draft = edits.draft(c1Row.node).also { session.bindDraft(it) }
        session.outdent(c1Row, c1Draft)
        repeat(5) { yield() }

        assertNull("emptied parent branch must be removed from DocTree", tree["p1"])
        assertEquals(listOf("p1", "c1"), rootPage.nodes.map { it.id })
        assertFalse("fold mark of the emptied parent must be gone", "p1" in rootPage.hasChildren)
        val rows = tree.rows(rootPage)
        assertEquals(listOf("p1", "c1"), rows.filterNot { it.footer }.map { it.node.id })
        assertEquals(listOf(0, 0), rows.filterNot { it.footer }.map { it.depth })
        assertFalse("empty-branch notice must not stay behind the moved row", rows.any { it.footer })
    }

    @Test fun bug9_failedOutdentRestoresThePrunedBranchAndExpansion() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val p1Raw = row("p1", "親").put("parent_id", "day").put("sort_order", 1.0)
        val c1Raw = row("c1", "子1").put("parent_id", "p1").put("sort_order", 1.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "day", null, false,
        )
        val p1Branch = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw)))
                .put("has_children_ids", JSONArray()),
            "p1", null, false,
        )
        val client = fake { method, _ ->
            if (method == "send") throw IOException("network down")
            error(method)
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { id, _ -> if (id == "p1") p1Branch else error(id) }
        tree.toggle("p1")
        yield()
        val session = OutlineSession(
            scope = this, client = client, edits = edits, tree = tree,
            getRootPage = { rootPage }, setRootPage = { rootPage = it },
            loadRootNextPage = { it }, onFocusRequest = {},
        )
        val c1Row = tree.rows(rootPage).first { it.node.id == "c1" }
        val c1Draft = edits.draft(c1Row.node).also { session.bindDraft(it) }
        session.outdent(c1Row, c1Draft)
        repeat(5) { yield() }

        val restored = tree["p1"]
        assertNotNull("failed move must bring the pruned branch back", restored)
        assertEquals(listOf("c1"), restored!!.page!!.nodes.map { it.id })
        assertFalse("restored branch must not be stuck loading", restored.loading)
        assertEquals(listOf("p1", "c1"), tree.rows(rootPage).map { it.node.id })
        assertEquals(listOf(0, 1), tree.rows(rootPage).map { it.depth })
        assertTrue("fold mark must come back with the branch", "p1" in rootPage.hasChildren)
        assertNotNull(session.notice)
    }

    @Test fun bug9_discardingEmptyDraftThatEmptiesParentPrunesItsBranch() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val p1Raw = row("p1", "親").put("parent_id", "day").put("sort_order", 1.0)
        val c1Raw = row("c1", "子1").put("parent_id", "p1").put("sort_order", 1.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "day", null, false,
        )
        val p1Branch = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw)))
                .put("has_children_ids", JSONArray()),
            "p1", null, false,
        )
        val client = fake { method, args ->
            assertEquals("send", method)
            val path = args[1] as String
            val body = args[2] as JSONObject
            JsonReply(JSONObject().put("node",
                row(path.substringBefore("/move").substringAfterLast('/'), "子1")
                    .put("parent_id", body.getString("new_parent_id"))
                    .put("sort_order", body.getDouble("sort_order"))
                    .put("updated_at", "v-moved")))
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { id, _ -> if (id == "p1") p1Branch else error(id) }
        tree.toggle("p1")
        yield()
        var seq = 0
        val session = OutlineSession(
            scope = this, client = client, edits = edits, tree = tree,
            getRootPage = { rootPage }, setRootPage = { rootPage = it },
            loadRootNextPage = { it }, onFocusRequest = {},
            newIdProvider = { "new-${++seq}" },
        )
        val c1Row = tree.rows(rootPage).first { it.node.id == "c1" }
        val c1Draft = edits.draft(c1Row.node).also { session.bindDraft(it) }
        session.onEnter(c1Row, c1Draft)
        assertEquals(listOf("c1", "new-1"), tree["p1"]!!.page!!.nodes.map { it.id })
        session.outdent(c1Row, c1Draft)
        repeat(5) { yield() }

        // 下書き行が残っている間は枝を残す
        assertNotNull("branch with a remaining draft row must stay", tree["p1"])
        assertEquals(listOf("new-1"), tree["p1"]!!.page!!.nodes.map { it.id })
        assertEquals(listOf("p1", "c1"), rootPage.nodes.map { it.id })

        session.discardIfEmpty("new-1")
        assertNull("empty branch left by the discarded draft must be pruned", tree["p1"])
        assertFalse("p1" in rootPage.hasChildren)
        val rows = tree.rows(rootPage)
        assertEquals(listOf("p1", "c1"), rows.filterNot { it.footer }.map { it.node.id })
        assertFalse(rows.any { it.footer })
    }

    @Test fun bug9_indentingLastChildKeepsParentBranchWhenSiblingsRemain() = runBlocking {
        val dayRaw = row("day", "2026-12-29").put("node_type", "day")
        val p1Raw = row("p1", "親").put("parent_id", "day").put("sort_order", 1.0)
        val s1Raw = row("s1", "兄").put("parent_id", "p1").put("sort_order", 1.0)
        val c1Raw = row("c1", "末っ子").put("parent_id", "p1").put("sort_order", 2.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "day", null, false,
        )
        val p1Branch = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(s1Raw, c1Raw)))
                .put("has_children_ids", JSONArray()),
            "p1", null, false,
        )
        val client = fake { method, args ->
            assertEquals("send", method)
            val path = args[1] as String
            val body = args[2] as JSONObject
            JsonReply(JSONObject().put("node",
                row(path.substringBefore("/move").substringAfterLast('/'), "末っ子")
                    .put("parent_id", body.getString("new_parent_id"))
                    .put("sort_order", body.getDouble("sort_order"))
                    .put("updated_at", "v-moved")))
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { id, _ -> if (id == "p1") p1Branch else error(id) }
        tree.toggle("p1")
        yield()
        val session = OutlineSession(
            scope = this, client = client, edits = edits, tree = tree,
            getRootPage = { rootPage }, setRootPage = { rootPage = it },
            loadRootNextPage = { it }, onFocusRequest = {},
        )
        val c1Row = tree.rows(rootPage).first { it.node.id == "c1" }
        val c1Draft = edits.draft(c1Row.node).also { session.bindDraft(it) }
        session.indent(c1Row, c1Draft)
        repeat(5) { yield() }

        // 兄が残る親の枝は外さない
        assertNotNull("parent branch with remaining siblings must stay expanded", tree["p1"])
        assertEquals(listOf("s1"), tree["p1"]!!.page!!.nodes.map { it.id })
        assertTrue("s1 gained the moved child", "s1" in tree["p1"]!!.page!!.hasChildren)
        assertEquals(listOf("p1", "s1", "c1"), tree.rows(rootPage).filterNot { it.footer }.map { it.node.id })
        assertEquals(listOf(0, 1, 2), tree.rows(rootPage).filterNot { it.footer }.map { it.depth })
        assertEquals("p1 is still a parent", 1, rootPage.nodes.count { it.parent == "day" })
    }

    @Test fun bug10_expansionSnapshotRestoresBeforePositionAndDropsRefetchedBody() = runBlocking {
        val pageRaw = row("page", "頁")
        val p1Raw = row("p1", "親").put("parent_id", "page").put("sort_order", 1.0)
        val c1Raw = row("c1", "子1").put("parent_id", "p1").put("sort_order", 1.0)
        val body = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        val p1Branch = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw)))
                .put("has_children_ids", JSONArray()),
            "p1", null, false,
        )
        val tree = DocTree(this) { id, _ -> if (id == "p1") p1Branch else error(id) }
        tree.toggle("p1")
        yield()
        val saved = DocsExpansionSnapshot(body, tree.snapshot())

        // 画面に戻った時、位置より先に展開と枝が戻る（30秒経過後の再取得待ちでも同じ本体なら戻す）
        val returned = DocTree(this) { id, _ -> error("restore must not fetch: $id") }
        assertTrue(expansionRestorable(saved, body))
        returned.restore(saved.branches)
        assertEquals(listOf("p1", "c1"), returned.rows(body).map { it.node.id })
        assertEquals(listOf(0, 1), returned.rows(body).map { it.depth })

        // 別の本体や空スナップショットはそのまま復元しない
        val refetched = body.copy()
        assertFalse(expansionRestorable(saved, refetched))
        assertFalse(expansionRestorable(DocsExpansionSnapshot(body, emptyMap()), body))
        assertFalse(expansionRestorable(null, body))

        // 本体が新しい実体へ更新されたタイミングでだけ展開中の枝を読み直す
        assertFalse(expansionNeedsRefresh(body, body, current = true))
        assertFalse(expansionNeedsRefresh(body, refetched, current = false))
        assertTrue(expansionNeedsRefresh(body, refetched, current = true))
    }

    @Test fun bug10_refreshExpandedUpdatesOrderAndPrunesDeletedOrEmptiedBranches() = runBlocking {
        val pageRaw = row("page", "頁")
        val p1Raw = row("p1", "親1").put("parent_id", "page").put("sort_order", 1.0)
        val p2Raw = row("p2", "親2").put("parent_id", "page").put("sort_order", 2.0)
        val p3Raw = row("p3", "親3").put("parent_id", "page").put("sort_order", 3.0)
        val c1Raw = row("c1", "子1").put("parent_id", "p1").put("sort_order", 1.0)
        val c2Raw = row("c2", "子2").put("parent_id", "p1").put("sort_order", 2.0)
        val g1Raw = row("g1", "孫1").put("parent_id", "c1").put("sort_order", 1.0)
        val p2cRaw = row("p2c", "消える子").put("parent_id", "p2").put("sort_order", 1.0)
        val p3cRaw = row("p3c", "親ごと消える子").put("parent_id", "p3").put("sort_order", 1.0)

        val oldRoot = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw, p2Raw, p3Raw)))
                .put("has_children_ids", JSONArray(listOf("p1", "p2", "p3"))),
            "page", null, false,
        )
        val oldP1 = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw, c2Raw)))
                .put("has_children_ids", JSONArray(listOf("c1"))),
            "p1", null, false,
        )
        val oldC1 = parsePage(
            JSONObject().put("parent", c1Raw)
                .put("nodes", JSONArray(listOf(g1Raw)))
                .put("has_children_ids", JSONArray()),
            "c1", null, false,
        )
        val oldP2 = parsePage(
            JSONObject().put("parent", p2Raw)
                .put("nodes", JSONArray(listOf(p2cRaw)))
                .put("has_children_ids", JSONArray()),
            "p2", null, false,
        )
        val oldP3 = parsePage(
            JSONObject().put("parent", p3Raw)
                .put("nodes", JSONArray(listOf(p3cRaw)))
                .put("has_children_ids", JSONArray()),
            "p3", null, false,
        )

        // 再取得後: p1 の子は並び替えられ c2->c1、c1 の孫は g2 に更新、p2 は子0件、p3 は削除済み
        val g2Raw = row("g2", "新しい孫").put("parent_id", "c1").put("sort_order", 1.0)
        val freshRoot = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw, p2Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        val freshP1 = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c2Raw, c1Raw)))
                .put("has_children_ids", JSONArray(listOf("c1"))),
            "p1", null, false,
        )
        val freshC1 = parsePage(
            JSONObject().put("parent", c1Raw)
                .put("nodes", JSONArray(listOf(g2Raw)))
                .put("has_children_ids", JSONArray()),
            "c1", null, false,
        )

        val fetched = mutableListOf<String>()
        val tree = DocTree(this) { id, _ ->
            fetched.add(id)
            when (id) {
                "p1" -> freshP1
                "c1" -> freshC1
                else -> error("must not fetch pruned branch: $id")
            }
        }
        tree.restore(mapOf(
            "p1" to Expansion(oldP1),
            "c1" to Expansion(oldC1),
            "p2" to Expansion(oldP2),
            "p3" to Expansion(oldP3),
        ))
        // 再取得待ちの間は古い枝を保ち、行数が縮まない
        assertEquals(listOf("p1", "c1", "g1", "c2", "p2", "p2c", "p3", "p3c"), tree.rows(oldRoot).map { it.node.id })

        tree.refreshExpanded(freshRoot)
        assertEquals(listOf("p1", "c1"), fetched)
        assertNull("parent without children must be pruned", tree["p2"])
        assertNull("deleted parent must be pruned", tree["p3"])
        assertEquals(listOf("p1", "c2", "c1", "g2", "p2"), tree.rows(freshRoot).map { it.node.id })
        assertEquals(listOf(0, 1, 1, 2, 0), tree.rows(freshRoot).map { it.depth })
    }

    @Test fun bug10_expansionSnapshotKeepsLoadedAndFailedBranchesButDropsPendingLoads() = runBlocking {
        val gate = CompletableDeferred<Unit>()
        val tree = DocTree(this) { id, _ ->
            when (id) {
                "a" -> outline("a", "a1")
                "b" -> throw IOException()
                else -> {
                    gate.await()
                    outline(id, "$id-1")
                }
            }
        }
        tree.toggle("a")
        yield()
        tree.toggle("b")
        yield()
        val snap = tree.snapshot()
        assertEquals("a1", snap["a"]!!.page!!.nodes.single().id)
        assertFalse(snap["a"]!!.loading)
        assertTrue("failed branch keeps its expanded retry state", snap["b"]!!.failed)

        tree.toggle("c")
        assertNull("a branch that has not loaded anything must not be saved", tree.snapshot()["c"])
        gate.complete(Unit)
        yield()
        assertNotNull(tree.snapshot()["c"])
    }

    @Test fun bug11_refetchedInitialPreservesExpansionAcrossTabReturnAndTopLevelEnterTargetsNewPage() = runBlocking {
        val pageRaw = row("page", "頁")
        val p1Raw = row("p1", "親1").put("parent_id", "page").put("sort_order", 1.0)
        val p2Raw = row("p2", "親2").put("parent_id", "page").put("sort_order", 2.0)
        val p3Raw = row("p3", "親3").put("parent_id", "page").put("sort_order", 3.0)
        val c1Raw = row("c1", "子1").put("parent_id", "p1").put("sort_order", 1.0)
        val g1Raw = row("g1", "孫1").put("parent_id", "c1").put("sort_order", 1.0)

        val body1 = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw, p2Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        val body2 = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw, p2Raw, p3Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        val p1Branch = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw)))
                .put("has_children_ids", JSONArray(listOf("c1"))),
            "p1", null, false,
        )
        val c1Branch = parsePage(
            JSONObject().put("parent", c1Raw)
                .put("nodes", JSONArray(listOf(g1Raw)))
                .put("has_children_ids", JSONArray()),
            "c1", null, false,
        )

        val client = fake { name, _ -> error("unexpected client call: $name") }
        val edits = InlineEdits(client, debounceScope = this)
        val pageState = DocsPageState()
        val slot = pageState.branchSlot
        val slotKey = listOf("scope", 0L, listOf("page", null, null))
        slot.store(slotKey, body1, true to null)

        val controller = DocumentPageController(
            scope = this,
            client = client,
            edits = edits,
            project = null,
            initial = body1,
            pages = slot,
            pageState = pageState,
            isOffline = { false },
            newIdProvider = { "draft-top-1" },
            browseBranch = { id, _ ->
                when (id) {
                    "p1" -> p1Branch
                    "c1" -> c1Branch
                    else -> error("unexpected branch: $id")
                }
            },
        )

        // 親を2段展開する
        controller.tree.toggle("p1")
        yield()
        controller.tree.toggle("c1")
        yield()
        assertEquals(listOf("p1", "c1", "g1", "p2"), controller.tree.rows(controller.page).map { it.node.id })

        // 再取得で initial が body2 へ差し替わる（1フレームも古い body1 を残さない）
        slot.store(slotKey, body2, true to null)
        controller.syncInitial(body2)
        assertSame("syncInitial must update page synchronously", body2, controller.page)
        controller.refreshIfNeeded(body2, current = true)

        // 再取得後の最上段 Enter が古い body1 ではなく新しい body2 に効くこと
        val p2Row = controller.tree.rows(controller.page).first { !it.footer && it.node.id == "p2" }
        val p2Draft = edits.draft(p2Row.node).also { controller.outline.bindDraft(it) }
        controller.outline.onEnter(p2Row, p2Draft)
        assertEquals(
            "top-level Enter after reload must insert into body2 (keeping p3)",
            listOf("p1", "p2", "draft-top-1", "p3"),
            controller.page.nodes.map { it.id },
        )
        assertSame("TabSlot must stay in sync with controller.page", controller.page, slot.read(slotKey))

        // タブ切替で離れる（空の下書きは破棄され、最新の本文と2段展開が保存される）
        controller.onDispose()
        val saved = pageState.expansion
        assertNotNull(saved)
        assertEquals(listOf("p1", "p2", "p3"), controller.page.nodes.map { it.id })
        assertSame("saved snapshot body must match latest TabSlot body", slot.read(slotKey), saved!!.body)

        // Docs タブへ戻った時（30秒経過後の再取得中 current == false でも）、通信なしで2段展開が即座に復元される
        val returnedBody = slot.read(slotKey)!!
        val body3 = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw, p2Raw, p3Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        val returnedController = DocumentPageController(
            scope = this,
            client = client,
            edits = edits,
            project = null,
            initial = returnedBody,
            pages = slot,
            pageState = pageState,
            isOffline = { false },
            browseBranch = { id, _ ->
                when (id) {
                    "p1" -> p1Branch
                    "c1" -> c1Branch
                    else -> error("unexpected branch: $id")
                }
            },
        )
        assertNotNull("p1 branch must be restored", returnedController.tree["p1"])
        assertNotNull("c1 branch must be restored", returnedController.tree["c1"])
        assertEquals(
            listOf("p1", "c1", "g1", "p2", "p3"),
            returnedController.tree.rows(returnedController.page).map { it.node.id },
        )

        // 復帰直後の再取得（current == true で body3 へ更新）のあとも、再度タブ往復して展開が維持される
        slot.store(slotKey, body3, true to null)
        returnedController.syncInitial(body3)
        assertSame(body3, returnedController.page)
        returnedController.refreshIfNeeded(body3, current = true)
        returnedController.onDispose()
        assertSame(body3, pageState.expansion!!.body)
        val secondReturn = DocumentPageController(
            scope = this,
            client = client,
            edits = edits,
            project = null,
            initial = slot.read(slotKey)!!,
            pages = slot,
            pageState = pageState,
            isOffline = { false },
            browseBranch = { id, _ -> error("second restore must not fetch immediately: $id") },
        )
        assertNotNull("p1 branch must stay restored after refetch + tab roundtrip", secondReturn.tree["p1"])
        assertNotNull("c1 branch must stay restored after refetch + tab roundtrip", secondReturn.tree["c1"])
    }

    @Test fun bug11_refreshExpandedReloadsLoadedPagesBeyond40ItemsAndKeepsDeepExpansion() = runBlocking {
        val pageRaw = row("page", "頁")
        val p1Raw = row("p1", "大量の親").put("parent_id", "page").put("sort_order", 1.0)
        val root = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )

        fun makeChildren(prefix: String, range: IntRange) = range.map { idx ->
            val id = "c%02d".format(idx)
            row(id, "$prefix$idx").put("parent_id", "p1").put("sort_order", idx.toDouble())
        }

        val oldPage1 = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(makeChildren("旧", 1..40)))
                .put("has_children_ids", JSONArray())
                .put("next_cursor", "cursor-2"),
            "p1", null, false,
        )
        val oldPage2 = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(makeChildren("旧", 41..55)))
                .put("has_children_ids", JSONArray(listOf("c45")))
                .put("next_cursor", "cursor-3"),
            "p1", null, false,
        )
        val c45Raw = row("c45", "旧45").put("parent_id", "p1").put("sort_order", 45.0)
        val oldG45 = parsePage(
            JSONObject().put("parent", c45Raw)
                .put("nodes", JSONArray(listOf(row("g45", "旧孫").put("parent_id", "c45").put("sort_order", 1.0))))
                .put("has_children_ids", JSONArray()),
            "c45", null, false,
        )

        val freshPage1 = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(makeChildren("新", 1..40)))
                .put("has_children_ids", JSONArray())
                .put("next_cursor", "cursor-2"),
            "p1", null, false,
        )
        val freshPage2 = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(makeChildren("新", 41..55)))
                .put("has_children_ids", JSONArray(listOf("c45")))
                .put("next_cursor", "cursor-3"),
            "p1", null, false,
        )
        val freshG45 = parsePage(
            JSONObject().put("parent", c45Raw)
                .put("nodes", JSONArray(listOf(row("g45_new", "新孫").put("parent_id", "c45").put("sort_order", 1.0))))
                .put("has_children_ids", JSONArray()),
            "c45", null, false,
        )

        val calls = mutableListOf<Pair<String, String?>>()
        val tree = DocTree(this) { id, cursor ->
            calls.add(id to cursor)
            when (id to cursor) {
                "p1" to null -> freshPage1
                "p1" to "cursor-2" -> freshPage2
                "c45" to null -> freshG45
                else -> error("unexpected browse: $id / $cursor")
            }
        }
        tree.restore(mapOf(
            "p1" to Expansion(oldPage1.append(oldPage2)),
            "c45" to Expansion(oldG45),
        ))

        tree.refreshExpanded(root)

        assertEquals(listOf("p1" to null, "p1" to "cursor-2", "c45" to null), calls)
        val refreshedP1 = tree["p1"]!!.page!!
        assertEquals(55, refreshedP1.nodes.size)
        assertEquals("新45", refreshedP1.nodes.first { it.id == "c45" }.title)
        assertEquals("cursor-3", refreshedP1.next)
        assertEquals(listOf("g45_new"), tree["c45"]!!.page!!.nodes.map { it.id })
    }

    @Test fun bug11_reloadPreservesUnsentLocalDraftsInRootAndBranchesWithoutDuplication() = runBlocking {
        val pageRaw = row("page", "頁")
        val p1Raw = row("p1", "親1").put("parent_id", "page").put("sort_order", 1.0)
        val p2Raw = row("p2", "親2").put("parent_id", "page").put("sort_order", 2.0)
        val c1Raw = row("c1", "子1").put("parent_id", "p1").put("sort_order", 1.0)
        val c2Raw = row("c2", "子2").put("parent_id", "p1").put("sort_order", 2.0)

        val root1 = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw, p2Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        val p1Old = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw)))
                .put("has_children_ids", JSONArray()),
            "p1", null, false,
        )
        val p1Fresh = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw, c2Raw)))
                .put("has_children_ids", JSONArray()),
            "p1", null, false,
        )

        var nextIdSeq = 0
        val ids = listOf("draft-root", "draft-nested", "draft-branch", "draft-leaf")
        var currentP1 = p1Old
        val fetchedBranches = mutableListOf<String>()
        val client = fake { name, _ -> error("unexpected client call: $name") }
        val edits = InlineEdits(client, debounceScope = this)
        val pageState = DocsPageState()
        val slot = pageState.branchSlot
        val slotKey = listOf("scope", 0L, listOf("page", null, null))
        slot.store(slotKey, root1, true to null)

        val controller = DocumentPageController(
            scope = this,
            client = client,
            edits = edits,
            project = null,
            initial = root1,
            pages = slot,
            pageState = pageState,
            isOffline = { false },
            newIdProvider = { ids[nextIdSeq++] },
            browseBranch = { id, _ ->
                fetchedBranches.add(id)
                when (id) {
                    "p1" -> currentP1
                    else -> error("must not fetch childless or unsent draft branch: $id")
                }
            },
        )

        // p1 を展開して、最上段・未送信下書き配下・p1 配下・サーバー上は子0件の p2 配下に未送信の下書きを作る
        controller.tree.toggle("p1")
        yield()
        val p1Row = controller.tree.rows(controller.page).first { !it.footer && it.node.id == "p1" }
        controller.outline.onEnter(p1Row, edits.draft(p1Row.node).also { controller.outline.bindDraft(it) })
        // 最上段の下書きに入力中テキストを持たせる（まだサーバーへ送信されていない状態）
        val rootDraft = edits.existing("draft-root")!!
        rootDraft.fieldValue = androidx.compose.ui.text.input.TextFieldValue("入力中ルート", androidx.compose.ui.text.TextRange("入力中ルート".length))
        // 下書き自身にも非空テキストを反映し、その下にネストした下書きを1段下げる
        controller.outline.replaceNodeInTree(
            syntheticDraftNode("draft-root", root1.parent!!, 1.5, "入力中ルート"),
        )
        val draftRootRow = controller.tree.rows(controller.page).first { !it.footer && it.node.id == "draft-root" }
        controller.outline.onEnter(draftRootRow, rootDraft)
        val nestedRow = controller.tree.rows(controller.page).first { !it.footer && it.node.id == "draft-nested" }
        val nestedDraft = edits.existing("draft-nested")!!
        nestedDraft.fieldValue = androidx.compose.ui.text.input.TextFieldValue("下書きの子")
        controller.outline.indent(nestedRow, nestedDraft)
        yield()

        val c1Row = controller.tree.rows(controller.page).first { !it.footer && it.node.id == "c1" }
        controller.outline.onEnter(c1Row, edits.draft(c1Row.node).also { controller.outline.bindDraft(it) })
        edits.existing("draft-branch")!!.fieldValue =
            androidx.compose.ui.text.input.TextFieldValue("入力中枝")

        val p2Row = controller.tree.rows(controller.page).first { !it.footer && it.node.id == "p2" }
        controller.outline.onEnter(p2Row, edits.draft(p2Row.node).also { controller.outline.bindDraft(it) })
        val leafRow = controller.tree.rows(controller.page).first { !it.footer && it.node.id == "draft-leaf" }
        val leafDraft = edits.existing("draft-leaf")!!
        leafDraft.fieldValue = androidx.compose.ui.text.input.TextFieldValue("葉の下書き")
        controller.outline.indent(leafRow, leafDraft)
        yield()

        // 1回目再取得: サーバーにはまだ4つの下書きが存在しない（p2 や draft-root はサーバー側 has_children に含まれない）
        fetchedBranches.clear()
        currentP1 = p1Fresh
        val freshRootWithoutDrafts = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw, p2Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        slot.store(slotKey, freshRootWithoutDrafts, true to null)
        controller.syncInitial(freshRootWithoutDrafts)
        controller.refreshIfNeeded(freshRootWithoutDrafts, current = true)

        assertEquals("only p1 should be fetched from server", listOf("p1"), fetchedBranches)
        assertEquals(listOf("p1", "draft-root", "p2"), controller.page.nodes.map { it.id })
        assertTrue("draft-root with unsent child draft must keep hasChildren", "draft-root" in controller.page.hasChildren)
        assertTrue("p2 with unsent child draft must keep hasChildren", "p2" in controller.page.hasChildren)
        assertEquals(listOf("draft-nested"), controller.tree["draft-root"]!!.page!!.nodes.map { it.id })
        assertEquals(listOf("c1", "draft-branch", "c2"), controller.tree["p1"]!!.page!!.nodes.map { it.id })
        assertNotNull("p2 branch with unsent draft must not be collapsed", controller.tree["p2"])
        assertEquals(listOf("draft-leaf"), controller.tree["p2"]!!.page!!.nodes.map { it.id })

        // タブを離れて戻った直後（新しい controller / OutlineSession、同じ InlineEdits ViewModel）の再取得でも
        // 非空の未送信下書きが消えないこと
        controller.onDispose()
        val returnedController = DocumentPageController(
            scope = this,
            client = client,
            edits = edits,
            project = null,
            initial = slot.read(slotKey)!!,
            pages = slot,
            pageState = pageState,
            isOffline = { false },
            browseBranch = { id, _ ->
                when (id) {
                    "p1" -> currentP1
                    else -> error("must not fetch childless or unsent draft branch after tab return: $id")
                }
            },
        )
        val freshRootAfterReturn = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw, p2Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        slot.store(slotKey, freshRootAfterReturn, true to null)
        returnedController.syncInitial(freshRootAfterReturn)
        returnedController.refreshIfNeeded(freshRootAfterReturn, current = true)

        assertEquals(listOf("p1", "draft-root", "p2"), returnedController.page.nodes.map { it.id })
        assertEquals(listOf("draft-nested"), returnedController.tree["draft-root"]!!.page!!.nodes.map { it.id })
        assertEquals(listOf("c1", "draft-branch", "c2"), returnedController.tree["p1"]!!.page!!.nodes.map { it.id })
        assertEquals(listOf("draft-leaf"), returnedController.tree["p2"]!!.page!!.nodes.map { it.id })

        // 2回目再取得: サーバー側に draft-root と draft-branch が既に載っていても二重にならない
        val draftRootServer = row("draft-root", "入力中ルート").put("parent_id", "page").put("sort_order", 1.5)
        val draftBranchServer = row("draft-branch", "入力中枝").put("parent_id", "p1").put("sort_order", 1.5)
        currentP1 = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw, draftBranchServer, c2Raw)))
                .put("has_children_ids", JSONArray()),
            "p1", null, false,
        )
        val freshRootWithDraft = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw, draftRootServer, p2Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        slot.store(slotKey, freshRootWithDraft, true to null)
        returnedController.syncInitial(freshRootWithDraft)
        returnedController.refreshIfNeeded(freshRootWithDraft, current = true)

        assertEquals(1, returnedController.page.nodes.count { it.id == "draft-root" })
        assertEquals(listOf("p1", "draft-root", "p2"), returnedController.page.nodes.map { it.id })
        assertEquals(1, returnedController.tree["p1"]!!.page!!.nodes.count { it.id == "draft-branch" })
        assertEquals(listOf("c1", "draft-branch", "c2"), returnedController.tree["p1"]!!.page!!.nodes.map { it.id })
    }

    @Test
    fun inlineTitleDispatchesTabTextAndImeEnterToNewRowBeforeRecomposition() = runBlocking {
        val dayRaw = row("day", "2026年12月30日")
        val p1Raw = row("p1", "R1L2").put("parent_id", "day").put("sort_order", 1.0)
        var rootPage = parsePage(
            JSONObject().put("parent", dayRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray()),
            "day", null, false,
        )
        val createdNodes = mutableListOf<Triple<String, String?, String>>()
        val client = fake { method, args ->
            assertEquals("send", method)
            val verb = args[0] as String
            val path = args[1] as String
            val req = args[2] as JSONObject
            when {
                verb == "POST" && path == "/api/docs/nodes" -> {
                    val id = req.getString("id")
                    val parent = req.optString("parent_id", "")
                    val title = req.getString("title")
                    createdNodes.add(Triple(id, parent.ifEmpty { null }, title))
                    JsonReply(JSONObject().put("node",
                        row(id, title).put("parent_id", parent).put("sort_order", req.optDouble("sort_order", 1.0))
                            .put("updated_at", "v-$id-1")))
                }
                verb == "PATCH" && path.startsWith("/api/docs/nodes/") -> {
                    val id = path.substringAfterLast('/')
                    val title = req.optString("title", id)
                    JsonReply(JSONObject().put("node",
                        row(id, title).put("parent_id", req.optString("parent_id", "day"))
                            .put("sort_order", req.optDouble("sort_order", 1.0))
                            .put("updated_at", "v-$id-2")))
                }
                else -> error("$verb $path")
            }
        }
        val edits = InlineEdits(client, this)
        val tree = DocTree(this) { _, _ -> error("should not fetch childless siblings") }
        var seq = 0
        val session = OutlineSession(
            scope = this, client = client, edits = edits, tree = tree,
            getRootPage = { rootPage }, setRootPage = { rootPage = it },
            loadRootNextPage = { it }, onFocusRequest = {},
            newIdProvider = { "r-${++seq}" },
        )

        val p1Row = tree.rows(rootPage).single()
        val p1Draft = edits.draft(p1Row.node).also { session.bindDraft(it) }
        session.onRowFocused("p1")
        var shadow: androidx.compose.ui.text.input.TextFieldValue? = null
        val onEnterP1: (InlineEdits.Draft) -> Unit = { d -> session.onEnter(p1Row, d) }
        val onIndentP1: (InlineEdits.Draft) -> Unit = { d -> session.indent(p1Row, d) }
        val onOutdentP1: (InlineEdits.Draft) -> Unit = { d -> session.outdent(p1Row, d) }

        // Enter on p1
        assertTrue(
            dispatchInlineTitleKeyEvent(
                handoff = session,
                nodeId = "p1",
                draft = p1Draft,
                handoffShadow = shadow,
                noMod = true,
                isTab = false,
                isShiftPressed = false,
                isEnter = true,
                onEnter = onEnterP1,
                onIndent = onIndentP1,
                onOutdent = onOutdentP1,
            ),
        )
        assertEquals("r-1", session.activeRowId)
        assertTrue(session.isRedirectingFrom("p1"))

        // Before recomposition: Tab arrives on p1 while handoffShadow is still null -> must indent r-1
        assertTrue(
            dispatchInlineTitleKeyEvent(
                handoff = session,
                nodeId = "p1",
                draft = p1Draft,
                handoffShadow = shadow,
                noMod = true,
                isTab = true,
                isShiftPressed = false,
                isEnter = false,
                onEnter = onEnterP1,
                onIndent = onIndentP1,
                onOutdent = onOutdentP1,
            ),
        )
        // Before recomposition: keystrokes arrive on p1 -> must go to r-1, leaving p1 unchanged
        dispatchInlineTitleValueChange(
            handoff = session,
            nodeId = "p1",
            draft = p1Draft,
            next = androidx.compose.ui.text.input.TextFieldValue("R1L2R1L3", androidx.compose.ui.text.TextRange(8)),
            offline = false,
            setShadow = { shadow = it },
            onEnter = onEnterP1,
        )
        assertEquals("R1L2", p1Draft.value)
        assertEquals("R1L3", edits.existing("r-1")!!.value)

        // Before recomposition: IME Enter arrives on p1 -> must create r-2 after r-1, not split p1
        dispatchInlineTitleImeEnter(
            handoff = session,
            nodeId = "p1",
            draft = p1Draft,
            handoffShadow = shadow,
            onEnter = onEnterP1,
        )
        assertEquals("r-2", session.activeRowId)

        dispatchInlineTitleValueChange(
            handoff = session,
            nodeId = "p1",
            draft = p1Draft,
            next = androidx.compose.ui.text.input.TextFieldValue("R1L2R1L3R1L4", androidx.compose.ui.text.TextRange(12)),
            offline = false,
            setShadow = { shadow = it },
            onEnter = onEnterP1,
        )
        repeat(15) { yield() }

        val rows = tree.rows(rootPage)
        assertEquals(listOf("p1", "r-1", "r-2"), rows.map { it.node.id })
        assertEquals(listOf(0, 1, 1), rows.map { it.depth })
        assertEquals(listOf("R1L2", "R1L3", "R1L4"), rows.map { it.node.title })
        assertEquals(listOf(Triple("r-1", "p1", "R1L3"), Triple("r-2", "p1", "R1L4")), createdNodes)
    }

    @Test
    fun documentPageControllerKeepsExpandedBranchesAcrossRefreshAndOnlineSwitch() = runBlocking {
        val pageRaw = row("page", "Root")
        val p1Raw = row("p1", "P1").put("parent_id", "page").put("sort_order", 1.0)
        val c1Raw = row("c1", "C1").put("parent_id", "p1").put("sort_order", 1.0)
        val g1Raw = row("g1", "G1").put("parent_id", "c1").put("sort_order", 1.0)

        val initialRoot = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        var currentP1 = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw)))
                .put("has_children_ids", JSONArray(listOf("c1"))),
            "p1", null, false,
        )
        var currentC1 = parsePage(
            JSONObject().put("parent", c1Raw)
                .put("nodes", JSONArray(listOf(g1Raw)))
                .put("has_children_ids", JSONArray()),
            "c1", null, false,
        )
        val client = fake { name, _ -> error("no network expected: $name") }
        val edits = InlineEdits(client, this)
        val slot = TabSlot<DocsBranch>()
        val pageState = DocsPageState()
        val slotKey = listOf("scope", 0L, listOf("page", null, null))
        slot.store(slotKey, initialRoot, true to null)

        val controller = DocumentPageController(
            scope = this,
            client = client,
            edits = edits,
            project = null,
            initial = initialRoot,
            pages = slot,
            pageState = pageState,
            isOffline = { false },
            browseBranch = { id, _ ->
                when (id) {
                    "p1" -> currentP1
                    "c1" -> currentC1
                    else -> error("unexpected branch $id")
                }
            },
        )
        controller.tree.toggle("p1")
        yield()
        controller.tree.toggle("c1")
        yield()
        assertEquals(listOf("p1", "c1", "g1"), controller.tree.rows(controller.page).map { it.node.id })

        // Pull-to-refresh delivers a new DocsBranch to the SAME controller (no recreation)
        val c2Raw = row("c2", "C2_ADDED").put("parent_id", "p1").put("sort_order", 2.0)
        val g1Renamed = row("g1", "G1_RENAMED").put("parent_id", "c1").put("sort_order", 1.0)
        currentP1 = parsePage(
            JSONObject().put("parent", p1Raw)
                .put("nodes", JSONArray(listOf(c1Raw, c2Raw)))
                .put("has_children_ids", JSONArray(listOf("c1"))),
            "p1", null, false,
        )
        currentC1 = parsePage(
            JSONObject().put("parent", c1Raw)
                .put("nodes", JSONArray(listOf(g1Renamed)))
                .put("has_children_ids", JSONArray()),
            "c1", null, false,
        )
        val refreshedRoot = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        slot.store(slotKey, refreshedRoot, true to null)
        controller.syncInitial(refreshedRoot)
        controller.refreshIfNeeded(refreshedRoot, current = true)

        assertEquals(listOf("p1", "c1", "g1", "c2"), controller.tree.rows(controller.page).map { it.node.id })
        assertEquals("G1_RENAMED", controller.tree.rows(controller.page).first { it.node.id == "g1" }.node.title)

        // Online toggle back from offline delivers another new DocsBranch; expansion stays intact
        val onlineRoot = parsePage(
            JSONObject().put("parent", pageRaw)
                .put("nodes", JSONArray(listOf(p1Raw)))
                .put("has_children_ids", JSONArray(listOf("p1"))),
            "page", null, false,
        )
        slot.store(slotKey, onlineRoot, true to null)
        controller.syncInitial(onlineRoot)
        controller.refreshIfNeeded(onlineRoot, current = true)
        assertEquals(listOf("p1", "c1", "g1", "c2"), controller.tree.rows(controller.page).map { it.node.id })

        // Subsequent tab switch away & back restores the refreshed expansion
        controller.onDispose()
        val returnedController = DocumentPageController(
            scope = this,
            client = client,
            edits = edits,
            project = null,
            initial = slot.read(slotKey)!!,
            pages = slot,
            pageState = pageState,
            isOffline = { false },
            browseBranch = { id, _ ->
                when (id) {
                    "p1" -> currentP1
                    "c1" -> currentC1
                    else -> error("unexpected branch $id")
                }
            },
        )
        assertEquals(listOf("p1", "c1", "g1", "c2"), returnedController.tree.rows(returnedController.page).map { it.node.id })
    }
}
