package com.aoitalk.mobile.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AuthorLabelTest {
    @Test fun userNameIsHiddenInOneToOneChat() {
        assertFalse(showAuthorLabel("user", group = false))
    }

    @Test fun userNameIsShownInGroupChat() {
        assertTrue(showAuthorLabel("user", group = true))
    }

    @Test fun characterAndSystemNamesStayVisible() {
        assertTrue(showAuthorLabel("assistant", group = false))
        assertTrue(showAuthorLabel("assistant", group = true))
        assertTrue(showAuthorLabel("system", group = false))
    }

    @Test fun peopleChatDistinguishesOwnAndOtherUsers() {
        val oneToOne = Thread("s1", "会話", "hime", "me", group = false)
        val characterGroup = Thread("s2", "会議", "", "me", group = true, groupCharacters = listOf("hime", "koto"))
        val peopleGroup = Thread("s3", "雑談", "", "owner", group = true)
        val mixedGroup = Thread("s4", "共同", "", "owner", group = true, groupCharacters = listOf("hime"), sharedWithPeople = true)

        assertFalse(oneToOne.isPeopleChat())
        assertFalse(characterGroup.isPeopleChat())
        assertTrue(peopleGroup.isPeopleChat())
        assertTrue(mixedGroup.isPeopleChat())

        val mine = Line("m1", "user", "自分", "", senderId = "me")
        val other = Line("m2", "user", "相手", "", senderId = "owner")
        val legacy = Line("m3", "user", "旧", "", senderId = null)
        val assistant = Line("m4", "assistant", "返事", "")

        assertTrue(isOwnMessage(mine, "me", peopleChat = true))
        assertFalse(isOwnMessage(other, "me", peopleChat = true))
        assertFalse(isOwnMessage(other, "", peopleChat = true))
        assertTrue(isOwnMessage(legacy, "me", peopleChat = true))
        assertFalse(isOwnMessage(assistant, "me", peopleChat = true))
        assertTrue(isOwnMessage(other, "me", peopleChat = false))
    }

    @Test fun retryTargetOnlyUsesOwnMessageInPeopleChat() {
        val mine = Line("m1", "user", "自分の質問", "", senderId = "me")
        val other = Line("m2", "user", "他人の質問", "", senderId = "owner")
        val failed = Line("m3", "assistant", "失敗", "", failed = true, parent = "m2")

        assertEquals(mine, retryTargetUserMessage(listOf(mine, other, failed), "m3", actor = "me", peopleChat = true))
        assertNull(retryTargetUserMessage(listOf(other, failed), "m3", actor = "me", peopleChat = true))
        assertEquals(other, retryTargetUserMessage(listOf(other, failed), "m3", actor = "me", peopleChat = false))
    }
}
