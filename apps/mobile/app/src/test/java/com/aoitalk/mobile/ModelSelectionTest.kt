package com.aoitalk.mobile

import com.aoitalk.mobile.settings.*
import java.io.IOException
import java.lang.reflect.Proxy
import kotlin.coroutines.Continuation
import kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ModelSelectionTest {
    private val version = 13L

    @Test fun localAssignmentUsesEngineLabelButKeepsTheRoutingKey() {
        val data = catalog()
        val provider = "openai_compatible_local"
        data.getJSONArray("options").put(option(provider, "q4", "local")
            .put("label", "Qwen4").put("server_label", "Basalt"))
        data.getJSONObject("project_automation").put("provider", provider).put("model", "q4")
        val parsed = ModelCatalog.parse(data)
        assertEquals("$provider/q4", parsed.project.choice?.key)
        assertEquals("ローカルLLM / Qwen4 (Basalt)", parsed.options.last().label)
        assertTrue(parsed.project.description(parsed).contains(parsed.options.last().label))
    }

    private fun option(provider: String, name: String, billing: String,
                       project: Boolean = true, route: Boolean = true, character: Boolean = false) =
        JSONObject().put("provider", provider).put("model", name).put("billing", billing)
            .put("label", name).put("automation", project).put("route", route).put("character", character)

    private fun catalog() = JSONObject()
        .put("revision", "a".repeat(64))
        .put("project_automation", JSONObject().put("mode", "dedicated")
            .put("provider", "device").put("model", "first").put("billing", "local")
            .put("provider_locked", false))
        .put("inherited", JSONObject().put("provider", "plan").put("model", "included").put("billing", "subscription"))
        .put("options", JSONArray(listOf(
            option("device", "first", "local", character = true),
            option("device", "excluded", "local", project = false),
            option("device", "second", "local", character = true),
            option("plan", "included", "subscription"),
            option("daily", "default", "free"),
            option("metered", "limited", "paid", route = false),
            option("metered", "direct", "paid"),
        )))

    private fun route(provider: String, model: String) = JSONObject().put("kind", "llm")
        .put("provider", provider).put("model", model).put("effort", JSONObject.NULL)

    private fun document() = JSONObject().put("version", 3)
        .put("roles", JSONObject()
            .put("research", JSONObject().put("routes", JSONArray(listOf(
                route("retired", "kept").put("effort", "high").put("billing", "paid"),
                JSONObject().put("kind", "pool").put("pool_id", "writers"),
                route("promotional", "sample").put("billing", "free").put("campaign", "active-offer"),
            ))))
            .put("summarize", JSONObject().put("routes", JSONArray(listOf(
                route("plan", "included"), route("legacy", "unsupported"), route("device", "first"),
            ))))
            .put("review", JSONObject().put("routes", JSONArray(listOf(route("daily", "default")))))
            .put("image_generation", JSONObject().put("primary", route("images", "preserve"))))
        .put("billing_classes", JSONObject().put("retired/kept#paid", "paid").put("pool/writers", "free")
            .put("promotional/sample", "free").put("plan/included", "subscription")
            .put("legacy/unsupported", "local").put("device/first", "local").put("device/second", "local")
            .put("daily/default", "free").put("images/preserve", "paid").put("metered/direct", "paid"))

    private fun parse(selection: JSONObject = catalog(), roles: JSONObject = document()) =
        ModelSettings(ModelCatalog.parse(selection), RoleDocument.parse(roles))

    private fun ModelSettings.choice(key: String) = catalog.options.single { it.choice.key == key }

    @Test fun projectOnlyUsesPermittedModelsAndNeverWritesOtherSettings() {
        val state = parse()
        val original = state.draft(ModelUse.Automation)
        assertFalse(state.choice("device/excluded") in state.choices(original))
        val chosen = state.pick(original, state.choice("metered/limited"))
        assertTrue(chosen.paid)
        val request = state.request(chosen)
        assertEquals(setOf("expected_revision", "mode", "provider", "model", "billing"), request.keys().asSequence().toSet())
        assertEquals("dedicated", request.text("mode"))
        assertEquals("paid", request.text("billing"))
        assertEquals("a".repeat(64), request.text("expected_revision"))
        assertEquals("metered", request.text("provider"))
        assertEquals("limited", request.text("model"))
        assertThrows(IllegalArgumentException::class.java) {
            state.request(ModelDraft(ModelUse.Automation,
                AutomationChoice(false, state.choice("metered/limited").choice.copy(price = ModelPrice.Free))))
        }
        val inherit = ModelDraft(ModelUse.Automation, requireNotNull(state.inherit()))
        val inheritRequest = state.request(inherit)
        assertEquals(setOf("mode", "expected_revision"), inheritRequest.keys().asSequence().toSet())
        assertEquals("inherit", inheritRequest.text("mode"))
        assertEquals(ModelPrice.Plan, inherit.project?.choice?.price)
    }

    @Test fun lockedProviderAndUnavailableInheritanceCannotBeSelectedOrForged() {
        val raw = catalog().apply { getJSONObject("project_automation").put("provider_locked", true) }
        val state = parse(raw)
        val draft = state.draft(ModelUse.Automation)
        assertEquals(setOf("device/first", "device/second"), state.choices(draft).map { it.choice.key }.toSet())
        assertNull(state.inherit())
        assertThrows(IllegalArgumentException::class.java) { state.pick(draft, state.choice("plan/included")) }
        assertThrows(IllegalArgumentException::class.java) {
            state.request(ModelDraft(ModelUse.Automation, parse().inherit()))
        }
        val missing = catalog().apply {
            remove("inherited")
            getJSONObject("project_automation").put("mode", "inherit")
        }
        for (sample in listOf(missing, JSONObject(missing.toString()).put("inherited", JSONObject.NULL))) {
            val original = parse(sample)
            assertNull(original.inherit())
            assertTrue(original.catalog.project.inherit)
            assertTrue(original.catalog.project.description(original.catalog).contains("device/first"))
        }
    }

    @Test fun inheritedProviderCannotHideTheServerApprovedDedicatedProvider() {
        val raw = catalog().apply {
            getJSONObject("project_automation").put("provider_locked", true).put("mode", "inherit")
                .put("provider", "plan").put("model", "included").put("billing", "subscription")
            getJSONArray("options").objects().forEach { option ->
                if (option.text("provider") != "device") option.put("automation", false)
            }
        }
        val state = parse(raw)
        val original = state.draft(ModelUse.Automation)
        val offered = state.choices(original)
        assertEquals(setOf("device/first", "device/second"), offered.map { it.choice.key }.toSet())
        val body = state.request(state.pick(original, offered.first()))
        assertEquals("device", body.text("provider"))
        assertEquals("dedicated", body.text("mode"))
        assertEquals("local", body.text("billing"))
        assertThrows(IllegalArgumentException::class.java) { state.pick(original, state.choice("plan/included")) }
    }

    @Test fun fullRoleReplacementPreservesUneditedKeysPoolCampaignBillingAndEffort() {
        val source = document()
        val state = parse(roles = source)
        val initial = state.draft(ModelUse.Research)
        assertEquals(3, initial.order.size)
        assertEquals(ModelPrice.Paid, initial.order.first().price)
        assertTrue(initial.order[1].pool)
        val edit = state.pick(initial.move(1, 0), state.choice("plan/included"))
        val request = state.request(edit)
        assertEquals(setOf("expected_version", "roles"), request.keys().asSequence().toSet())
        assertEquals(3L, request.getLong("expected_version"))
        val roles = request.getJSONObject("roles")
        val before = source.getJSONObject("roles")
        assertFalse(roles.has("chat"))
        val routes = roles.getJSONObject("research").getJSONArray("routes").objects()
        assertEquals("writers", routes[0].text("pool_id"))
        assertEquals("high", routes[1].text("effort"))
        assertEquals("paid", routes[1].text("billing"))
        assertEquals("active-offer", routes[2].text("campaign"))
        assertEquals(setOf("kind", "provider", "model", "effort"), routes[3].keys().asSequence().toSet())
        assertTrue(routes[3].isNull("effort"))
        assertEquals(ModelPrice.Plan, edit.order.last().price)
        assertFalse(roles.has("code"))
        for (section in listOf("summarize", "review", "image_generation")) {
            assertEquals(roleDigest(before.getJSONObject(section)), roleDigest(roles.getJSONObject(section)))
        }
        assertEquals(3, before.getJSONObject("research").getJSONArray("routes").length())
    }

    @Test fun roleLimitsAreSeparateFromTheProjectAndCannotBypassTheCatalog() {
        val state = parse()
        val first = state.draft(ModelUse.Research)
        val option = state.choice("device/second")
        val second = state.pick(first, option)
        assertThrows(IllegalArgumentException::class.java) { state.pick(second, option) }
        assertThrows(IllegalArgumentException::class.java) { state.pick(first, state.choice("metered/limited")) }
        assertThrows(IllegalArgumentException::class.java) { state.request(first) }
        assertThrows(IllegalArgumentException::class.java) {
            state.request(second.copy(order = second.order + second.order.last()))
        }
        val code = state.pick(state.draft(ModelUse.Code), state.choice("device/excluded"))
        val newRoles = state.request(code).getJSONObject("roles")
        assertEquals("excluded", newRoles.getJSONObject("code").getJSONArray("routes").getJSONObject(0).text("model"))
        assertFalse(newRoles.has("title"))
        assertFalse(newRoles.has("chat"))
    }

    @Test fun staleChatRoleIsNeverSentBackWithAChangeToAnotherRole() {
        val raw = document().apply { getJSONObject("roles").put("chat", JSONObject()) }
        val state = parse(roles = raw)
        assertTrue(ModelUse.entries.none { it.wire == "chat" })
        val change = state.draft(ModelUse.Summary).move(2, 0)
        assertFalse(state.request(change).getJSONObject("roles").has("chat"))
    }

    @Test fun analysisNeverSkipsTheFirstLocalLlmOrTreatsAPoolAsLocal() {
        val settings = parse()
        val initial = settings.draft(ModelUse.Summary)
        assertEquals(1, initial.firstLocal)
        val note = analysisDescription(settings, initial)
        assertTrue(note.contains("legacy/unsupported") && !note.contains("device/first") && note.contains("確認できません"))
        val ordered = initial.move(2, 0)
        assertTrue(analysisDescription(settings, ordered).contains("1 番目の device/first"))
        assertTrue(analysisDescription(settings, initial.remove(1).remove(1)).contains("利用できません"))
        assertEquals(-1, settings.draft(ModelUse.Research).firstLocal)
    }

    /** Real client contract with intercepted in-memory GET/PUT and no network stack. */
    private inner class Fixture {
        var serverRoles = document()
        var inventory = catalog()
        val online = MutableStateFlow(true)
        val epoch = MutableStateFlow(0L)
        var permission = "admin"
        var actor = "person"
        var accountRole = "admin"
        var accessVersion = version
        var origin = "signed"
        var responseLost = false
        var persist = true
        var rejection: Int? = null
        var offlineReply: String? = null
        var onCatalog: () -> Unit = {}
        var afterWrite: () -> Unit = {}
        val audit = mutableListOf<String>()
        val receipts = mutableMapOf<String, String>()
        val requests = mutableListOf<JSONObject>()
        val client: MobileClient = Proxy.newProxyInstance(
            MobileClient::class.java.classLoader, arrayOf(MobileClient::class.java)
        ) { _, method, args ->
            when (method.name) {
                "getScope" -> "account"
                "getServer" -> origin
                "getUserId" -> "person"
                "getRole" -> permission
                "getOnline" -> online
                "getPermissionRevision" -> epoch
                "readLocal" -> receipts[args[0]]?.let { JSONObject(it) }
                "writeLocal" -> {
                    val slot = args[0] as String
                    if (args[1] == null) receipts.remove(slot) else receipts[slot] = args[1].toString()
                    Unit
                }
                "get" -> {
                    val path = args[0] as String
                    assertEquals(false, args[2])
                    audit += path
                    val value = when (path) {
                        "/api/v2/session" -> JSONObject().put("authenticated", true).put("user", JSONObject()
                            .put("id", actor).put("role", accountRole).put("session_version", accessVersion)
                            .put("password_reset_required", false))
                        SELECTION_ENDPOINT -> inventory.also { onCatalog() }
                        ROLES_ENDPOINT -> serverRoles
                        else -> error("Unexpected read")
                    }
                    JsonReply(JSONObject(value.toString()), offline = offlineReply == path)
                }
                "send" -> {
                    assertEquals("PUT", args[0])
                    val path = args[1] as String
                    val body = args[2] as JSONObject
                    requests += body
                    audit += "PUT $path"
                    // A Java proxy wraps checked exceptions thrown synchronously.
                    // Complete the suspend call like the actual HTTP implementation.
                    fun fail(error: Exception): Any {
                        (args.last() as Continuation<*>).resumeWithException(error)
                        return COROUTINE_SUSPENDED
                    }
                    rejection?.let { return@newProxyInstance fail(RequestError(it)) }
                    val result = when (path) {
                        ROLES_ENDPOINT -> {
                            assertEquals(serverRoles.getLong("version"), body.getLong("expected_version"))
                            if (persist) {
                                serverRoles = JSONObject(serverRoles.toString())
                                    .put("version", body.getLong("expected_version") + 1)
                                    .put("roles", body.getJSONObject("roles"))
                            }
                            serverRoles
                        }
                        SELECTION_ENDPOINT -> {
                            assertEquals(inventory.text("revision"), body.text("expected_revision"))
                            if (persist) {
                                val effective = if (body.text("mode") == "inherit") {
                                    inventory.getJSONObject("inherited")
                                } else body
                                val selection = JSONObject().put("mode", body.text("mode"))
                                    .put("provider", effective.text("provider")).put("model", effective.text("model"))
                                    .put("billing", effective.text("billing")).put("provider_locked", false)
                                inventory = JSONObject(inventory.toString()).put("revision", "b".repeat(64))
                                    .put("project_automation", selection)
                            }
                            inventory
                        }
                        else -> error("Unexpected store")
                    }
                    afterWrite()
                    if (responseLost) return@newProxyInstance fail(IOException("no receipt"))
                    JsonReply(JSONObject(result.toString()))
                }
                else -> error("Unexpected client method " + method.name)
            }
        } as MobileClient
        fun open() = ModelAccess(client, version)
    }

    private fun checkAsync(body: suspend Fixture.() -> Unit) = runBlocking { body(Fixture()) }

    @Test fun nonAdminsCannotReadAndRevokedSessionsCannotSave() = checkAsync {
        permission = "user"
        val impostor = open()
        assertEquals(403, (runCatching { impostor.read() }.exceptionOrNull() as RequestError).status)
        assertTrue(audit.isEmpty())
        permission = "admin"
        accountRole = "user"
        val admin = open()
        assertEquals(403, (runCatching { admin.read() }.exceptionOrNull() as RequestError).status)
        assertEquals(listOf("/api/v2/session"), audit)
        accountRole = "admin"
        val display = admin.read().settings
        val change = display.draft(ModelUse.Research).move(1, 0)
        audit.clear()
        accessVersion++
        assertEquals(403, (runCatching { admin.save(display, change) }.exceptionOrNull() as RequestError).status)
        assertEquals(listOf("/api/v2/session"), audit)
        accessVersion = version
        onCatalog = { accountRole = "user" }
        assertEquals(403, (runCatching { admin.save(display, change) }.exceptionOrNull() as RequestError).status)
        assertTrue(receipts.isEmpty())
        assertTrue(requests.isEmpty())
    }

    @Test fun offlineDataCannotSupplyAdminAuthorityOrChoices() = checkAsync {
        val access = open()
        online.value = false
        assertTrue(runCatching { access.read() }.exceptionOrNull() is IOException)
        assertTrue(audit.isEmpty())
        online.value = true
        for (path in listOf("/api/v2/session", SELECTION_ENDPOINT, ROLES_ENDPOINT)) {
            offlineReply = path
            assertTrue(runCatching { access.read() }.exceptionOrNull() is IOException)
        }
        offlineReply = null
        actor = "other"
        assertEquals(403, (runCatching { access.read() }.exceptionOrNull() as RequestError).status)
        actor = "person"
        onCatalog = { epoch.value++ }
        assertEquals(403, (runCatching { access.read() }.exceptionOrNull() as RequestError).status)
        assertTrue(requests.isEmpty())
    }

    @Test fun concurrentRoleChangesCannotOverwriteOtherUses() = checkAsync {
        val access = open()
        val display = access.read().settings
        val change = display.draft(ModelUse.Summary).move(2, 0)
        serverRoles.put("version", 4)
        assertEquals(409, (runCatching { access.save(display, change) }.exceptionOrNull() as RequestError).status)
        serverRoles.put("version", 3)
        serverRoles.getJSONObject("roles").getJSONObject("review").put("routes", JSONArray())
        assertEquals(409, (runCatching { access.save(display, change) }.exceptionOrNull() as RequestError).status)
        assertTrue(requests.isEmpty())
        serverRoles = document()
        rejection = 409
        assertEquals(409, (runCatching { access.save(display, change) }.exceptionOrNull() as RequestError).status)
        assertTrue(receipts.isEmpty())
        assertEquals(1, requests.size)
        assertEquals("device/first", change.order.first().key)
    }

    @Test fun lostResponseIsMatchedAfterRestartWithoutASecondWrite() = checkAsync {
        val access = open()
        val display = access.read().settings
        val change = display.pick(display.draft(ModelUse.Review), display.choice("metered/direct"))
        responseLost = true
        assertTrue(runCatching { access.save(display, change) }.exceptionOrNull() is SaveUnconfirmed)
        assertEquals(1, requests.size)
        val marker = receipts.values.single()
        assertFalse(marker.contains("metered") || marker.contains("direct") || marker.contains("promotional"))
        val resumed = open().read()
        assertEquals(ModelUse.Review, resumed.reconciled)
        assertTrue(receipts.isEmpty())
        assertEquals(1, requests.size)
        assertEquals(ModelPrice.Paid, resumed.settings.draft(ModelUse.Review).order.last().price)
    }

    @Test fun unknownOutcomeIsScopedAndNeedsExplicitResolution() = checkAsync {
        val access = open()
        val state = access.read().settings
        val change = ModelDraft(ModelUse.Automation, state.inherit())
        responseLost = true
        persist = false
        assertTrue(runCatching { access.save(state, change) }.exceptionOrNull() is SaveUnconfirmed)
        assertTrue(runCatching { open().save(state, change) }.exceptionOrNull() is SaveUnconfirmed)
        assertEquals(1, requests.size)
        assertEquals(ModelUse.Automation, open().read().pending)
        origin = "other"
        assertNull(open().read().pending)
        assertEquals(403, (runCatching { access.read() }.exceptionOrNull() as RequestError).status)
        origin = "signed"
        assertNull(open().read(acceptLatest = true).pending)
        assertTrue(receipts.isEmpty())
        assertEquals(1, requests.size)
    }

    @Test fun projectRevisionAndBillingMustMatchBeforeAndAfterSave() = checkAsync {
        val access = open()
        val state = access.read().settings
        val change = ModelDraft(ModelUse.Automation, state.inherit())
        inventory.getJSONObject("inherited").put("billing", "paid")
        assertEquals(409, (runCatching { access.save(state, change) }.exceptionOrNull() as RequestError).status)
        inventory = catalog().put("revision", "f".repeat(64))
        assertEquals(409, (runCatching { access.save(state, change) }.exceptionOrNull() as RequestError).status)
        assertTrue(requests.isEmpty())
        inventory = catalog()
        val saved = access.save(state, change)
        assertEquals(change.project, saved.catalog.project)
        assertEquals("b".repeat(64), saved.catalog.revision)
        assertEquals(1, requests.size)
        assertTrue(receipts.isEmpty())
        assertEquals("/api/v2/session", audit.last())
    }

    @Test fun aSuccessStatusWithAnUnchangedRevisionOrUnexpectedPriceIsNotAcceptance() = checkAsync {
        val access = open()
        val state = access.read().settings
        val change = state.pick(state.draft(ModelUse.Review), state.choice("device/second"))
        persist = false
        assertTrue(runCatching { access.save(state, change) }.exceptionOrNull() is SaveUnconfirmed)
        assertEquals(ModelUse.Review, access.read().pending)
        access.read(acceptLatest = true)
        persist = true
        afterWrite = { serverRoles.getJSONObject("billing_classes").put("device/second", "paid") }
        assertTrue(runCatching { access.save(state, change) }.exceptionOrNull() is SaveUnconfirmed)
        assertEquals(ModelUse.Review, access.read().pending)
        assertEquals(2, requests.size)
    }
}
