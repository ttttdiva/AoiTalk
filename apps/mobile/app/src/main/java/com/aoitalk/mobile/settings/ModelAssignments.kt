package com.aoitalk.mobile.settings

import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.chat.LOCAL_LLM
import com.aoitalk.mobile.chat.localLabel
import com.aoitalk.mobile.modelDisabled
import com.aoitalk.mobile.modelLabel
import com.aoitalk.mobile.objects
import com.aoitalk.mobile.sha256
import org.json.JSONArray
import org.json.JSONObject

internal enum class ModelUse(val wire: String, val label: String) {
    Automation("project_automation", "プロジェクトの自動化"),
    Summary("summarize", "要約"),
    Code("code", "コード"),
    Review("review", "レビュー"),
    Research("research", "調査"),
    Title("title", "タイトル"),
}

internal enum class ModelPrice(val wire: String, val label: String) {
    Free("free", "無料枠"), Paid("paid", "従量課金"), Plan("subscription", "契約内"), Local("local", "ローカル");

    companion object {
        fun read(value: Any?): ModelPrice = entries.firstOrNull { it.wire == value } ?: throw ProtocolError()
    }
}

private fun JSONObject.flag(name: String) = opt(name) as? Boolean ?: throw ProtocolError()
private fun JSONObject.name(name: String): String = (opt(name) as? String)
    ?.takeIf { it.isNotBlank() && it == it.trim() && it.none(Char::isISOControl) && "://" !in it }
    ?: throw ProtocolError()

internal fun JSONObject.modelVersion(name: String): Long {
    val value = opt(name)
    if (value !is Long && value !is Int) throw ProtocolError()
    return (value as Number).toLong().also { if (it < 0 || it == Long.MAX_VALUE) throw ProtocolError() }
}

/** Never confuse the display price of a model with an explicit provider billing override. */
internal data class ModelChoice(val provider: String, val model: String, val price: ModelPrice) {
    val key get() = "$provider/$model"
    fun description(catalog: ModelCatalog) = catalog.title(key) + "　" + price.label
}

internal data class ModelOption(
    val choice: ModelChoice, val label: String, val automation: Boolean, val route: Boolean, val character: Boolean,
    val disabled: Boolean,
)

internal data class AutomationChoice(val inherit: Boolean, val choice: ModelChoice?) {
    fun description(catalog: ModelCatalog) = (if (inherit) "継承" else "専用") + "　" +
        (choice?.description(catalog) ?: "現在のモデルを確認できません")
}

internal data class ModelCatalog(
    val revision: String,
    val project: AutomationChoice,
    val locked: Boolean,
    val inherited: ModelChoice?,
    val options: List<ModelOption>,
) {
    private val byKey = options.associateBy { it.choice.key }
    fun disabled(key: String) = byKey[key]?.disabled == true
    fun title(key: String) = (byKey[key]?.takeIf { it.choice.provider == LOCAL_LLM }?.label ?: key)
        .modelLabel(disabled(key))

    // In inherit mode the effective provider need not be the provider pinned
    // to the inactive dedicated credentials. The server knows that binding.
    fun providerAllowed(choice: ModelChoice) = project.inherit || !locked || choice.provider == project.choice?.provider

    companion object {
        fun parse(data: JSONObject): ModelCatalog {
            val current = data.getJSONObject("project_automation")
            val inherit = when (current.opt("mode")) {
                "inherit" -> true
                "dedicated" -> false
                else -> throw ProtocolError()
            }
            fun read(row: JSONObject) = ModelChoice(row.name("provider"), row.name("model"), ModelPrice.read(row.opt("billing")))
            val effective = if (current.opt("model") == "" && current.opt("provider") == "") null else read(current)
            val inherited = if (data.isNull("inherited")) null else read(data.getJSONObject("inherited"))
            val options = data.getJSONArray("options").objects().map { row ->
                val choice = read(row)
                val title = row.name("label")
                val label = if (choice.provider == LOCAL_LLM) localLabel(title, row) else title
                ModelOption(choice, label, row.flag("automation"), row.flag("route"), row.flag("character"), row.modelDisabled)
            }
            if (options.distinctBy { it.choice.key }.size != options.size) throw ProtocolError()
            return ModelCatalog(data.name("revision"), AutomationChoice(inherit, effective),
                current.flag("provider_locked"), inherited, options)
        }
    }
}

/** Keep the exact saved route, including effort, campaign and any explicit billing marker.
 * New records are constructed only from an eligible catalogue choice. */
@ConsistentCopyVisibility
internal data class RoleRoute private constructor(
    val key: String,
    val price: ModelPrice,
    val pool: Boolean,
    val effort: String?,
    val campaign: String?,
    private val source: String,
) {
    fun description(catalog: ModelCatalog) = buildString {
        append(if (pool) ("プール " + key.removePrefix("routing-profile/")).modelLabel(catalog.disabled(key))
            else catalog.title(key))
        append("　").append(price.label)
        effort?.let { append("　推論 ").append(it) }
        campaign?.let { append("　キャンペーン ").append(it) }
    }

    fun wire() = JSONObject(source)

    companion object {
        fun read(row: JSONObject, prices: JSONObject): RoleRoute {
            if (row.opt("kind") == "pool") {
                val id = row.name("pool_id")
                return RoleRoute("routing-profile/$id", ModelPrice.read(prices.opt("pool/$id")), true, null, null, canonical(row))
            }
            if (row.opt("kind") != "llm") throw ProtocolError()
            val key = row.name("provider") + "/" + row.name("model")
            val tag = if (row.isNull("billing")) null else row.name("billing")
            if (tag != null && tag !in setOf("paid", "free")) throw ProtocolError()
            val price = ModelPrice.read(prices.opt(key + if (tag == "paid") "#paid" else ""))
            if (tag != null && tag != price.wire) throw ProtocolError()
            return RoleRoute(key, price, false,
                if (row.isNull("effort")) null else row.name("effort"),
                if (row.isNull("campaign")) null else row.name("campaign"), canonical(row))
        }

        fun added(option: ModelOption): RoleRoute {
            require(option.route && !option.disabled)
            val target = option.choice
            if (target.provider == "routing-profile" && target.model != "free-team") {
                val row = JSONObject().put("kind", "pool").put("pool_id", target.model)
                return RoleRoute(target.key, target.price, true, null, null, canonical(row))
            }
            val row = JSONObject().put("kind", "llm").put("provider", target.provider)
                .put("model", target.model).put("effort", JSONObject.NULL)
            return RoleRoute(target.key, target.price, false, null, null, canonical(row))
        }
    }
}

internal class RoleDocument private constructor(
    val version: Long,
    private val roles: String,
    val lists: Map<ModelUse, List<RoleRoute>>,
) {
    fun body(draft: ModelDraft): JSONObject {
        require(draft.use != ModelUse.Automation)
        val copy = JSONObject(roles)
        val block = copy.optJSONObject(draft.use.wire) ?: JSONObject()
        block.put("routes", JSONArray(draft.order.map { it.wire() }))
        copy.put(draft.use.wire, block)
        return JSONObject().put("expected_version", version).put("roles", copy)
    }

    fun fingerprint() = roleDigest(JSONObject(roles))

    companion object {
        fun parse(data: JSONObject): RoleDocument {
            val roles = JSONObject(data.getJSONObject("roles").toString()).apply { remove("chat") }
            val image = roles.getJSONObject("image_generation")
            if (!image.has("primary") || !image.isNull("primary") && image.optJSONObject("primary") == null) {
                throw ProtocolError()
            }
            val prices = data.getJSONObject("billing_classes")
            val lists = ModelUse.entries.filter { it != ModelUse.Automation }.associateWith { use ->
                if (!roles.has(use.wire)) emptyList() else {
                    val rows = roles.getJSONObject(use.wire).getJSONArray("routes").objects()
                    rows.map { RoleRoute.read(it, prices) }
                }
            }
            return RoleDocument(data.modelVersion("version"), roles.toString(), lists)
        }
    }
}

internal data class ModelDraft(
    val use: ModelUse,
    val project: AutomationChoice? = null,
    val order: List<RoleRoute> = emptyList(),
) {
    val firstLocal get() = order.indexOfFirst { !it.pool && it.price == ModelPrice.Local }
    val paid get() = project?.choice?.price == ModelPrice.Paid || order.any { it.price == ModelPrice.Paid }

    fun move(index: Int, to: Int): ModelDraft {
        require(index in order.indices && to in order.indices)
        return copy(order = order.toMutableList().apply { add(to, removeAt(index)) })
    }

    fun remove(index: Int): ModelDraft = copy(order = order.toMutableList().apply { removeAt(index) })
}

internal data class ModelSettings(val catalog: ModelCatalog, val roles: RoleDocument) {
    fun draft(use: ModelUse) = if (use == ModelUse.Automation) ModelDraft(use, catalog.project)
        else ModelDraft(use, order = roles.lists.getValue(use))

    fun routeAllowed(option: ModelOption) = !option.disabled && option.route

    fun choices(draft: ModelDraft): List<ModelOption> {
        return catalog.options.filter { item ->
            if (draft.use == ModelUse.Automation) !item.disabled && item.automation && catalog.providerAllowed(item.choice)
            else routeAllowed(item) && draft.order.none { it.key == item.choice.key }
        }
    }

    fun inherit(): AutomationChoice? = catalog.inherited?.takeUnless { catalog.disabled(it.key) }?.takeIf(catalog::providerAllowed)
        ?.let { AutomationChoice(true, it) }

    fun pick(draft: ModelDraft, item: ModelOption): ModelDraft {
        require(item in choices(draft))
        return if (draft.use == ModelUse.Automation) ModelDraft(draft.use, AutomationChoice(false, item.choice))
        else draft.copy(order = draft.order + RoleRoute.added(item))
    }

    fun request(draft: ModelDraft): JSONObject {
        val before = this.draft(draft.use)
        require(before != draft)
        if (draft.use == ModelUse.Automation) {
            require(draft.order.isEmpty())
            val current = requireNotNull(draft.project)
            val body = JSONObject().put("expected_revision", catalog.revision)
            if (current.inherit) {
                require(current == inherit())
                return body.put("mode", "inherit")
            }
            val choice = requireNotNull(current.choice)
            require(choices(draft).any { it.choice == choice })
            return body.put("mode", "dedicated").put("provider", choice.provider)
                .put("model", choice.model).put("billing", choice.price.wire)
        }
        require(draft.project == null)
        val existing = before.order.toMutableList()
        val added = mutableSetOf<String>()
        val options = catalog.options.filter { routeAllowed(it) }.associateBy { it.choice.key }
        for (route in draft.order) {
            if (existing.remove(route)) continue
            val option = requireNotNull(options[route.key])
            require(route == RoleRoute.added(option) && added.add(route.key))
            require(draft.order.count { it.key == route.key } == 1)
        }
        return roles.body(draft)
    }
}

private fun canonical(value: Any): String = when (value) {
    is JSONObject -> value.keys().asSequence().toList().sorted().joinToString(",", "{", "}") {
        JSONObject.quote(it) + ":" + canonical(value.get(it))
    }
    is JSONArray -> (0 until value.length()).joinToString(",", "[", "]") { canonical(value.get(it)) }
    is String -> JSONObject.quote(value)
    else -> value.toString()
}

internal fun roleDigest(value: JSONObject): String = sha256(canonical(value).toByteArray())
