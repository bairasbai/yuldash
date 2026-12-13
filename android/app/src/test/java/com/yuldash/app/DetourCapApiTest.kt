package com.yuldash.app

import com.yuldash.app.data.DetourCapConsent
import com.yuldash.app.data.DetourCapMode
import com.yuldash.app.data.DetourCapReceipt
import com.yuldash.app.data.DetourCapScope
import com.yuldash.app.data.parseDetourCapOffer
import com.yuldash.app.data.parseDetourCapReceipt
import com.yuldash.app.data.parseDetourState
import java.time.Instant
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DetourCapApiTest {
    private val scope = DetourCapScope("proposal-49", 4)
    private val consent = DetourCapConsent("a".repeat(24), 0)

    private fun offerBody(): JSONObject = JSONObject()
        .put("offer_id", consent.offerId)
        .put("maximum_rubles", consent.maximumRubles)
        .put("proposal_version", scope.baseVersion)
        .put("expires_at", "2026-12-09T17:45:56.123456")
        .put("passenger_confirmed", false)

    private fun receiptBody(): JSONObject = JSONObject()
        .put("offer_id", consent.offerId)
        .put("maximum_rubles", consent.maximumRubles)
        .put("proposal_version", scope.baseVersion)
        .put("kind", "dropoff")

    @Test
    fun offersUseExactIntegerRublesAndServerUtc() {
        val wire = offerBody()
        val offer = parseDetourCapOffer(wire, scope)
        assertEquals(consent, offer.consent)
        assertEquals(Instant.parse("2026-12-09T17:45:56.123456Z"), offer.expiresAt)
        assertFalse(offer.passengerConfirmed)
        assertEquals(Int.MAX_VALUE,
            parseDetourCapOffer(wire.put("maximum_rubles", Int.MAX_VALUE), scope).maximumRubles)
        assertTrue(parseDetourCapOffer(wire.put("passenger_confirmed", true), scope).passengerConfirmed)
    }

    @Test
    fun aPositiveMaximumRequiresAnExplicitBooleanToShowPossibleReduction() {
        val body = offerBody().put("maximum_rubles", 50)
        val original = parseDetourCapOffer(body, scope)
        assertFalse(original.mayDecrease)
        for (value in listOf(false, "true", 1, JSONObject.NULL, JSONObject())) {
            assertFalse(parseDetourCapOffer(body.put("may_decrease", value), scope).mayDecrease)
        }
        val withHint = parseDetourCapOffer(body.put("may_decrease", true), scope)
        assertTrue(withHint.mayDecrease)
        assertEquals(original.consent, withHint.consent)
        assertFalse(parseDetourCapOffer(body.put("maximum_rubles", 0), scope).mayDecrease)
    }

    @Test
    fun malformedOrStaleOfferDoesNotBecomeConsent() {
        val invalid = listOf(
            "offer_id" to "а".repeat(24),
            "offer_id" to "a".repeat(23),
            "maximum_rubles" to "0",
            "maximum_rubles" to -1,
            "maximum_rubles" to 0.0,
            "maximum_rubles" to (Int.MAX_VALUE.toLong() + 1),
            "proposal_version" to 5,
            "proposal_version" to "4",
            "expires_at" to "2026-12-09T17:45:56+03:00",
            "expires_at" to "2026-12-09T24:00:00",
            "expires_at" to "2026-02-30T17:45:56",
            "passenger_confirmed" to "true",
        )
        for ((key, value) in invalid) {
            assertTrue(key, runCatching { parseDetourCapOffer(offerBody().put(key, value), scope) }.isFailure)
        }
    }

    @Test
    fun consentBodiesRetainTheSameOfferAndExactVersion() {
        val passenger = consent.passengerBody(scope)
        assertEquals(setOf("proposal_id", "base_version", "offer_id", "maximum_rubles"),
            passenger.keys().asSequence().toSet())
        assertEquals(scope.proposalId, passenger.get("proposal_id"))
        assertEquals(scope.baseVersion, passenger.get("base_version"))
        assertEquals(consent.offerId, passenger.get("offer_id"))
        assertEquals(consent.maximumRubles, passenger.get("maximum_rubles"))

        val driver = consent.driverBody(scope)
        assertEquals(setOf("proposal_id", "base_version", "accept", "confirm_detour", "cap_offer_id", "cap_maximum_rubles"),
            driver.keys().asSequence().toSet())
        assertEquals(scope.proposalId, driver.get("proposal_id"))
        assertEquals(scope.baseVersion, driver.get("base_version"))
        assertEquals(consent.offerId, driver.get("cap_offer_id"))
        assertEquals(consent.maximumRubles, driver.get("cap_maximum_rubles"))
        assertTrue(driver.getBoolean("accept"))
        assertTrue(driver.getBoolean("confirm_detour"))
        assertEquals(driver.toString(), consent.driverBody(scope).toString())
    }

    @Test
    fun onlyAnExactReceiptProvesTheSubmittedDriverAnswer() {
        val receipt = parseDetourCapReceipt(receiptBody(), scope, consent, "dropoff")
        assertEquals(DetourCapReceipt(consent.offerId, 0, scope.baseVersion, "dropoff"), receipt)
        val mismatches = listOf(
            "offer_id" to "b".repeat(24),
            "maximum_rubles" to 1,
            "proposal_version" to 5,
            "kind" to "pickup",
        )
        for ((key, value) in mismatches) {
            val body = receiptBody().put(key, value)
            assertTrue(key, runCatching { parseDetourCapReceipt(body, scope, consent, "dropoff") }.isFailure)
        }
    }

    @Test
    fun onlyAnAbsentModeMeansLegacyOff() {
        val state = JSONObject()
            .put("fallbacks", JSONObject().put("pickup", "Ключи"))
            .put("agreements", JSONObject())
        assertEquals(DetourCapMode.Off, parseDetourState(state).capMode)
        assertEquals(DetourCapMode.Required, parseDetourState(state.put("cap_mode", "required")).capMode)
        for (value in listOf("unavailable", "off", "new_mode", JSONObject.NULL, false)) {
            assertEquals(DetourCapMode.Unavailable, parseDetourState(state.put("cap_mode", value)).capMode)
        }
    }
}
