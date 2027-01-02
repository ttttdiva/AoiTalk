package com.aoitalk.mobile

import org.json.JSONObject

/** Read the signed predecessor's encrypted SDK record once. Never export its credentials. */
internal class GatewayMigration(
    val grant: JSONObject?,
    val exchange: JSONObject?,
    val revocation: JSONObject?,
)

private val sdkBinding = mapOf(
    "portalOrigin" to PORTAL, "serviceOrigin" to PORTAL, "servicePath" to SERVICE,
    "expectedApiBasePrefix" to "/at", "clientId" to CLIENT_ID, "serviceId" to "at",
    "redirectUri" to CALLBACK, "issuer" to PORTAL,
)

private fun JSONObject.checkBinding() {
    val binding = getJSONObject("binding")
    require(sdkBinding.all { (key, expected) -> binding.opt(key) == expected })
}

private fun JSONObject.record(key: String): JSONObject? =
    if (isNull(key)) null else getJSONObject(key).also { it.checkBinding() }

private fun JSONObject.alias(key: String, other: String): String? {
    val first = if (isNull(key)) null else text(key)
    val second = if (isNull(other)) null else text(other)
    require(first == null || second == null || first == second)
    return (first ?: second)?.also { require(gatewayIdentifier.matches(it)) }
}

private fun JSONObject.requestId(key: String): String = requireNotNull(alias(key, "request_id"))

private fun JSONObject.millis(key: String): Long {
    val value = get(key)
    require(value is Int || value is Long)
    return (value as Number).toLong().also { require(it > 0) }
}

private fun JSONObject.savedGrant(now: Long): JSONObject? {
    require(text("serviceId") == "at" && text("apiBaseUrl") == SERVICE)
    require(text("tokenType").equals("Bearer", true) && text("deviceId").isNotBlank())
    val expiry = millis("expiresAtMs") / 1000
    val renewBy = millis("refreshExpiresAtMs") / 1000
    val ends = millis("grantExpiresAtMs") / 1000
    if (renewBy <= now) return null
    require(expiry <= now + 86400 && renewBy <= ends && ends <= now + 366L * 86400)
    val access = text("accessToken")
    val refresh = text("refreshToken")
    require(gatewayIdentifier.matches(access) && gatewayIdentifier.matches(refresh))
    // A fifteen-minute access token can already be unusable at upgrade. Do
    // not retain those bytes or extend its lifetime. The refresh is separate.
    return JSONObject().put("refresh", refresh).put("expires", expiry)
        .put("renewBy", renewBy).put("ends", ends).apply {
            if (expiry > now) put("access", access)
        }
}

private fun JSONObject.savedExchange(now: Long): JSONObject? {
    val created = millis("createdAt")
    val deadline = millis("expiresAt")
    if (deadline / 1000 <= now) return null
    require(created / 1000 <= now && deadline - created in 1..PENDING_TTL * 1000)
    require(text("redirectUri") == CALLBACK && text("clientId") == CLIENT_ID)
    val verifier = text("codeVerifier")
    require(Regex("[a-zA-Z0-9._~-]{43,128}").matches(verifier))
    require(text("codeChallenge") == gatewayChallenge(verifier))
    val state = text("state").also { require(gatewayIdentifier.matches(it)) }
    return JSONObject().put("state", state).put("verifier", verifier)
        .put("deadline", deadline / 1000).put("request", requestId("exchangeRequestId")).apply {
            // The SDK persisted no exchange-sent time. The authorization start
            // is the earliest possible send, a conservative bound for retries.
            this@savedExchange.alias("exchangeCode", "code")?.let {
                put("code", it).put("requestAt", created / 1000)
            }
        }
}

internal fun previousGateway(state: JSONObject, now: Long, restoreSession: Boolean = true): GatewayMigration {
    require(state.opt("version") == 1)
    state.checkBinding()
    val revocation = state.record("revocation")?.let { old ->
        val token = old.text("refreshToken")
        require(gatewayIdentifier.matches(token))
        JSONObject().put("client_id", CLIENT_ID).put("refresh_token", token)
            .put("request_id", old.requestId("requestId"))
    }
    // Signing out retires application credentials but does not withdraw a user's
    // request to revoke an earlier device grant.
    if (!restoreSession) return GatewayMigration(null, null, revocation)
    val grant = state.record("credential")?.savedGrant(now)?.takeUnless {
        it.text("refresh") == revocation?.text("refresh_token")
    }
    val operation = state.record("pending")
    val exchange = when (operation?.text("kind")) {
        "exchange" -> operation.savedExchange(now)
        "refresh" -> {
            if (grant != null) {
                require(operation.text("refreshToken") == grant.text("refresh"))
                grant.put("request", operation.requestId("refreshRequestId"))
                    .put("requestAt", operation.millis("createdAt") / 1000)
            }
            null
        }
        null -> null
        else -> throw ProtocolError()
    }
    // lastExchange is a duplicate receipt, never an outstanding request.
    return GatewayMigration(grant, exchange, revocation)
}
