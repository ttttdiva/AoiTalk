package com.aoitalk.mobile

import org.junit.Assert.*
import org.junit.Test

class PullStateTest {
    @Test fun spinnerStopsWhenTheTriggeredReloadFinishes() {
        val pull = PullState()
        assertTrue(pull.start())
        assertFalse(pull.start())
        pull.loadBusy(false)
        assertTrue(pull.refreshing)
        pull.loadBusy(true)
        assertTrue(pull.refreshing)
        pull.loadBusy(false)
        assertFalse(pull.refreshing)
    }

    @Test fun spinnerStopsWhenReloadWasAlreadyRunning() {
        val pull = PullState()
        assertTrue(pull.start(busyAlready = true))
        pull.loadBusy(false)
        assertFalse(pull.refreshing)
    }

    @Test fun busyReportsWithoutAPullDoNothing() {
        val pull = PullState()
        pull.loadBusy(true)
        pull.loadBusy(false)
        assertFalse(pull.refreshing)
        assertTrue(pull.start())
        pull.stop()
        assertFalse(pull.refreshing)
    }
}
