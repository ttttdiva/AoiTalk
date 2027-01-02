package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.time.Instant

internal data class Person(
    val id: String,
    val name: String,
    val avatarUrl: String?,
    val nameColor: String?,
    val nameFont: String?,
)

internal fun Person.avatarColor(): Int {
    var hash = 0
    for (c in id) hash = 31 * hash + c.code
    hash = Math.abs(hash)
    val hues = intArrayOf(
        0xFFE57373.toInt(), 0xFFF06292.toInt(), 0xFFBA68C8.toInt(), 0xFF9575CD.toInt(),
        0xFF7986CB.toInt(), 0xFF64B5F6.toInt(), 0xFF4FC3F7.toInt(), 0xFF4DD0E1.toInt(),
        0xFF4DB6AC.toInt(), 0xFF81C784.toInt(), 0xFFAED581.toInt(), 0xFFDCE775.toInt(),
        0xFFFFF176.toInt(), 0xFFFFD54F.toInt(), 0xFFFFB74D.toInt(), 0xFFFF8A65.toInt(),
    )
    return hues[hash % hues.size]
}

internal data class PeopleResponse(
    val people: List<Person>,
)

internal object PeopleApi {
    private const val LIMIT = 200

    suspend fun fetch(client: MobileClient, sessionId: String): PeopleResponse {
        val all = mutableListOf<Person>()
        var offset = 0
        while (true) {
            val query = mapOf("limit" to LIMIT.toString(), "offset" to offset.toString())
            val data = client.get("/api/conversations/" + sessionId + "/people", query).obj().checked()
            val part = data.objList("people")
            if (part.isEmpty()) break
            all += part.map { decodePerson(it) }
            if (part.size < LIMIT) break
            offset += LIMIT
        }
        return PeopleResponse(all.distinctBy { it.id })
    }

    fun decodePerson(obj: JSONObject): Person {
        return Person(
            id = obj.requiredStr("id"),
            name = obj.requiredStr("name"),
            avatarUrl = obj.stringOrNull("avatar_url"),
            nameColor = obj.stringOrNull("name_color"),
            nameFont = obj.stringOrNull("name_font"),
        )
    }
}

internal class PeopleStore(
    private val client: MobileClient,
    private val scope: CoroutineScope,
) {
    private val _state = MutableStateFlow<PeopleState>(PeopleState())
    val state = _state.asStateFlow()

    fun load(sessionId: String) {
        scope.launch {
            try {
                val response = PeopleApi.fetch(client, sessionId)
                _state.value = _state.value.copy(people = response.people, error = null, loading = false)
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                _state.value = _state.value.copy(error = "参加者を読み込めませんでした", loading = false)
            }
        }
    }

    fun applyPersonUpdate(person: Person) {
        _state.value = _state.value.copy(
            people = _state.value.people.map { if (it.id == person.id) person else it }
        )
    }

    fun person(id: String): Person? = _state.value.people.find { it.id == id }
}

internal data class PeopleState(
    val people: List<Person> = emptyList(),
    val loading: Boolean = false,
    val error: String? = null,
)