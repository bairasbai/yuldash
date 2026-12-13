package com.yuldash.app.data

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.OffsetDateTime

class DetourDutyApiTest {
    private val due = OffsetDateTime.parse("2026-12-13T19:30:00+05:00")
    private val response = """
        {
          "id": 42, "status": "under_review", "detour_revision": 6,
          "detour_followup": {
            "assigned": true, "responsible_name": "Азат",
            "next_review_at": "2026-12-13T14:30:00Z", "delay_reason": "Сверяем объяснения"
          },
          "detour_followup_admin": {
            "responsible_id": 7, "offered_to_id": 9, "can_claim": false, "can_update": true, "can_accept": false
          }
        }
    """.trimIndent()

    @Test fun scheduleUsesExplicitOffsetAndRecoversFromNewerUtcRead() {
        val command = DetourDutyCommand.Schedule("Сверяем объяснения", due)
        val sent = command.body(5)
        assertEquals("schedule", sent.getString("action"))
        assertEquals(5, sent.getInt("expected_detour_revision"))
        assertEquals(due, OffsetDateTime.parse(sent.getString("next_review_at")))
        assertFalse(sent.has("reserve_id"))

        val current = JSONObject(response).detourDutyUpdate(42)
        assertTrue(command.reflectedIn(current, 5))
        assertFalse(command.reflectedIn(current, 6))
        assertFalse(command.copy(reason = "Ждём ответа").reflectedIn(current, 5))
        assertFalse(command.copy(at = due.plusMinutes(1)).reflectedIn(current, 5))
    }

    @Test fun offerAndAcceptanceAreRecoveredOnlyFromTheExpectedHandoffState() {
        val current = JSONObject(response).detourDutyUpdate(42)
        val offer = DetourDutyCommand.Offer(9)
        assertEquals("offer_handoff", offer.body(5).getString("action"))
        assertEquals(9, offer.body(5).getInt("reserve_id"))
        assertTrue(offer.reflectedIn(current, 5))
        assertFalse(DetourDutyCommand.Offer(10).reflectedIn(current, 5))

        val waiting = current.copy(admin = current.admin.copy(canUpdate = false, canAccept = true))
        assertFalse(DetourDutyCommand.Accept.reflectedIn(waiting, 5))
        val accepted = current.copy(admin = current.admin.copy(responsibleId = 9, offeredToId = null))
        assertTrue(offer.reflectedIn(accepted, 5))
        assertTrue(DetourDutyCommand.Accept.reflectedIn(accepted, 5))
        assertEquals(2, DetourDutyCommand.Accept.body(5).length())
    }

    @Test fun recoveryRejectsAnotherCaseAndAnInvalidRevision() {
        assertTrue(runCatching { JSONObject(response).detourDutyUpdate(43) }.isFailure)
        val invalid = JSONObject(response).put("detour_revision", -1)
        assertTrue(runCatching { invalid.detourDutyUpdate(42) }.isFailure)
    }
}
