package com.droiddeck.launcher.session

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33], manifest = Config.NONE)
class LabThreadHintsTest {
    @Test fun separateSocPolicy() {
        assertTrue(LabThreadHints.supported("QTI SM8850P"))
        assertTrue(LabThreadHints.supported("SM8850"))
        assertFalse(LabThreadHints.supported("SM8750"))
        assertFalse(GameThreadHints.supported("SM8850P"))
    }

    @Test fun onlyUniqueFocusedGame() {
        val json = JSONObject("""{"focusedApp":42,"focusedWindow":1,"focusableWindows":[
            {"appId":42,"window":1,"pid":99},{"appId":42,"window":2,"pid":98}]}""")
        assertEquals(99, LabThreadHints.focusedPid(json))
        assertNull(LabThreadHints.focusedPid(null))
        assertNull(LabThreadHints.focusedPid(json.put("focusedApp", 769)))
        assertNull(LabThreadHints.focusedPid(json.put("focusedApp", 12)))
        json.put("focusedApp", 42).getJSONArray("focusableWindows").getJSONObject(1).put("window", 1)
        assertNull(LabThreadHints.focusedPid(json))
    }

    @Test fun mainAndOnlyEstablishedActiveQueues() {
        val before = (1..6).associateWith { 10L }
        val after = mapOf(1 to 99L, 2 to 10L, 3 to 11L, 4 to 11L, 5 to 14L, 6 to 8L, 7 to 99L)
        assertEquals(listOf(1, 5, 3), LabThreadHints.select(1, before, after))
        assertEquals(listOf(1), LabThreadHints.select(1, before, before))
    }

    @Test fun skipStaleOrMissingFrameIntervals() {
        assertEquals(34_000_000L, LabThreadHints.interval(68_000_000L, 2))
        assertNull(LabThreadHints.interval(123, 0))
        assertNull(LabThreadHints.interval(0, 1))
        assertNull(LabThreadHints.interval(300_000_000, 1))
    }
}
