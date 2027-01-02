package com.aoitalk.mobile.work

internal data class Who(val id: String, val handle: String, val lead: Boolean = false, val stopped: Boolean = false) {
    constructor(member: ChatMember) : this(member.id, member.handle, member.lead, member.state == "stopped")
}

internal data class Reading(val now: List<String>, val later: List<String>, val unknown: List<String>)

internal object Rules {
    private val ignored = listOf(
        Regex("(?ms)^([ \\t]*)(`{3,}|~{3,}).*?(?:^[ \\t]*\\2[`~]*[ \\t]*$|\\z)"),
        Regex("(?s)(`+)(?!`).*?(?<!`)\\1(?!`)"),
        Regex("(?m)^[ \\t]*>.*$"),
    )
    private val at = Regex("(?<![A-Za-z0-9_@./:+-])[@＠]")
    private val unknownName = Regex("[A-Za-z0-9_-]{2,64}")
    private val continuation = Regex("[A-Za-z0-9_]")

    fun readers(sender: String, text: String, members: List<Who>, to: List<String> = emptyList(),
        replyTo: String? = null, makers: List<String> = emptyList()): Reading {
        val people = members.associateBy { it.id }
        val handles = (members.map { it.handle } + "全員").filter(String::isNotEmpty).distinct().sortedByDescending { it.length }
        val plain = ignored.fold(text) { s, part -> part.replace(s) { " ".repeat(it.value.length) } }
        val unknown = linkedSetOf<String>()
        val named = linkedSetOf<String>()
        for (mark in at.findAll(plain)) {
            val start = mark.range.last + 1
            val name = handles.firstOrNull {
                plain.regionMatches(start, it, 0, it.length, ignoreCase = true) &&
                    !continuation.matchesAt(plain, start + it.length)
            }
            if (name != null) named += name else unknownName.matchAt(plain, start)?.let { unknown += it.value }
        }
        val chosen = named.flatMap { name -> members.filter { it.handle == name }.map { it.id } }.toMutableSet()
        if (sender == "owner" && "全員" in named) chosen += people.keys
        chosen += (to + listOfNotNull(replyTo)).filter { it in people }
        if (chosen.isEmpty() && sender == "owner") {
            chosen += makers.filter { it in people }.ifEmpty { members.filter { it.lead }.map { it.id } }
        }
        val now = chosen.filter { it != sender && (sender == "owner" || !people.getValue(it).stopped) }
        return Reading(now, people.keys.filter { it != sender && it !in now }, unknown.toList())
    }
}
