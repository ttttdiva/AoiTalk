package com.aoitalk.mobile.notifications

import com.aoitalk.mobile.*
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.Assert.*
import org.junit.Test
import java.util.UUID

class CalendarCallbackTest {
    private val id = UUID.randomUUID().toString()

    @Test fun scopedOperationsAndCalendarCallbacksSelectOnlyReadScreens() {
        assertEquals("work/$id", deepRoute("aoitalk://operations/kanban/$id"))
        assertEquals("operations/crowdworks/$id", deepRoute("aoitalk:///operations/crowdworks/$id"))
        assertEquals("preferences/calendar", deepRoute("aoitalk://settings/connection?google_calendar=connected"))
        assertEquals("preferences/calendar", deepRoute("aoitalk:///settings/connection?google_calendar=error&message=access_denied"))
        assertNull(deepRoute("aoitalk:/operations/kanban/$id"))
        for (link in listOf("operations/kanban/$id/", "operations/kanban/$id/stop", "operations//kanban/$id", "operations/crowdworks/forged",
            "operations/kanban/$id?start=true", "settings/connection?google_calendar=connected&token=forged",
            "settings/connection?google_calendar=connected&google_calendar=error",
            "settings/connection?google_calendar=error&message=x&authorization=x",
            "settings/connection?google_calendar=error&message=%0a",
            "settings/connection?google_calendar=connected#code=x", "other/connection?google_calendar=connected",
            "settings/connection?google_calendar=error&message=https://outside.test")) {
            assertNull(link, deepRoute("aoitalk://$link"))
        }
    }

    @Test fun googleConsentRejectsChangedOriginScopeAndCallback() {
        val url = "https://accounts.google.com/o/oauth2/v2/auth".toHttpUrl().newBuilder()
            .addQueryParameter("client_id", "fixture")
            .addQueryParameter("state", "fixture")
            .addQueryParameter("response_type", "code")
            .addQueryParameter("redirect_uri", "$SERVICE/api/google-calendar/oauth/callback")
            .addQueryParameter("access_type", "offline")
            .addQueryParameter("prompt", "consent")
            .addQueryParameter("include_granted_scopes", "true")
            .addQueryParameter("scope", "https://www.googleapis.com/auth/calendar.events openid email")
            .build()
        assertEquals(url.toString(), authorizedCalendarUrl(url.toString(), SERVICE))
        for (input in listOf(url.newBuilder().host("outside.test").build(),
            url.newBuilder().addQueryParameter("state", "replaced").build(),
            url.newBuilder().setQueryParameter("scope", "openid profile email").build(),
            url.newBuilder().setQueryParameter("redirect_uri", "https://outside.test/callback").build())) {
            assertTrue(runCatching { authorizedCalendarUrl(input.toString(), SERVICE) }.isFailure)
        }
    }
}
