package com.yuldash.app

import android.app.Application
import com.yuldash.app.data.DetourReportAccess
import com.yuldash.app.data.DetourReportReference
import com.yuldash.app.data.parseDetourReportOptions
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class AgreedDetourReportStateTest {
    private val first = DetourReportReference("pickup", "original", 1)
    private val revised = DetourReportReference("pickup", "revised", 2)

    @Test
    fun holdsTheExactUncertainAttemptAcrossTheWindowAndRejectsAnOlderRead() {
        val form = AgreedDetourReportState(47, 1)
        form.accept(DetourReportAccess(10, 19, listOf(first)))
        form.open()
        form.choice = first
        form.description = "  Объяснение  "
        val attempt = requireNotNull(form.attempt())
        form.uncertain = attempt
        form.accept(DetourReportAccess(12, 19, emptyList()))
        form.accept(DetourReportAccess(11, 19, listOf(revised)))

        assertTrue(form.open)
        assertTrue(form.options.isEmpty())
        assertEquals(attempt, form.attempt())
        assertEquals("Объяснение", attempt.description)
    }

    @Test
    fun replacementTermsNeedExplicitSelectionAndChangingParticipantClearsTheDraft() {
        val form = AgreedDetourReportState(47, 1)
        form.accept(DetourReportAccess(10, 19, listOf(first)))
        form.open()
        form.choice = first
        form.description = "Описание"
        form.accept(DetourReportAccess(11, 19, listOf(revised)))

        assertTrue(form.mustRefresh)
        assertNull(form.attempt())
        assertEquals("Описание", form.description)
        form.accept(DetourReportAccess(12, 21, listOf(revised)))

        assertFalse(form.open)
        assertEquals("", form.description)
        assertNull(form.attempt())
    }

    @Test
    fun optionsArePassengerOnlyAndContainOnlyValidReferences() {
        val role = JSONObject("""
            {"role":"passenger","peer_id":19,"detour_report_options":[
               {"kind":"pickup","proposal_id":"original","proposal_version":1,"lat":17},
               {"kind":"dropoff","proposal_id":"bad","proposal_version":"shared"}
            ]}
        """.trimIndent())
        assertEquals(listOf(first), parseDetourReportOptions(role))
        assertEquals(emptyList<DetourReportReference>(), parseDetourReportOptions(role.put("role", "driver")))
    }
}
