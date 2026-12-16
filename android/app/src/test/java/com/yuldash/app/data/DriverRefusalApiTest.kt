package com.yuldash.app.data

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class DriverRefusalApiTest {
    private val refusalId = "1af7da5e-f49c-4018-8472-cc44b395abb7"
    private val termsKey = "a".repeat(64)
    private val junctionKey = "b".repeat(64)

    private fun target() = JSONObject()
        .put("kind", "pickup")
        .put("agreement_id", "agreement-1")
        .put("agreement_version", 0)
        .put("base_price_rubles", 400)
        .put("junction_stop", "Развилка")
        .put("terms_key", termsKey)

    private fun pending(junction: Boolean = true) = target()
        .put("refusal_id", refusalId)
        .put("revision", 1)
        .put("junction_stop", if (junction) "Развилка" else JSONObject.NULL)
        .put("junction_terms_key", if (junction) junctionKey else JSONObject.NULL)
        .put("choices", JSONArray(if (junction) listOf("junction", "cancel_without_penalty") else listOf("cancel_without_penalty")))

    private fun state(revision: Int, pending: Any = JSONObject.NULL, canChoose: Boolean = false, vararg targets: JSONObject) =
        JSONObject().put("revision", revision).put("pending", pending)
            .put("can_choose", canChoose).put("targets", JSONArray(targets.toList()))

    @Test
    fun driverCommandCanOnlyRepeatWithSameRevisionAndAgreement() {
        val fresh = parseDriverRefusalState(state(0, targets = arrayOf(target())))
        val source = fresh.targets.single()
        val original = source.refuse(refusalId, fresh.revision)
        val recovered = parseSavedDriverRefusalCommand(JSONObject(original.stored().toString()))
        assertEquals(FallbackActor.Driver, recovered.actor)
        assertEquals(original, recovered)
        assertEquals(original.body().toString(), recovered.body().toString())
        assertEquals(0, recovered.body().getInt("expected_revision"))
        assertTrue(recovered.permitted(fresh))
        assertFalse(recovered.permitted(fresh.copy(revision = 1)))
        assertFalse(recovered.permitted(fresh.copy(targets = listOf(source.copy(agreementVersion = 1)))))
        assertFalse(recovered.permitted(fresh.copy(targets = listOf(source.copy(termsKey = junctionKey)))))
        assertFalse(recovered.permitted(null))
    }

    @Test
    fun passengerJunctionRetryRequiresTheSameProofAndPendingRefusal() {
        val fresh = parseDriverRefusalState(state(1, pending(), true))
        val current = requireNotNull(fresh.pending)
        val original = current.answer(DriverRefusalDecision.Junction)
        val recovered = parseSavedDriverRefusalCommand(JSONObject(original.stored().toString()))
        assertEquals(FallbackActor.Passenger, recovered.actor)
        assertEquals(original.body().toString(), recovered.body().toString())
        assertEquals(junctionKey, recovered.body().getString("junction_terms_key"))
        assertFalse(recovered.body().has("kind"))
        assertTrue(recovered.permitted(fresh))
        assertFalse(recovered.permitted(fresh.copy(canChoose = false)))
        assertFalse(recovered.permitted(fresh.copy(pending = current.copy(junctionTermsKey = termsKey))))
        assertFalse(recovered.permitted(fresh.copy(pending = current.copy(id = "another-refusal"))))
        assertFalse(recovered.permitted(parseDriverRefusalState(state(1, pending(junction = false), true))))
    }

    @Test
    fun passengerCancellationSurvivesUnavailableJunction() {
        val fresh = parseDriverRefusalState(state(1, pending(), true))
        val command = requireNotNull(fresh.pending).answer(DriverRefusalDecision.Cancel)
        val recovered = parseSavedDriverRefusalCommand(JSONObject(command.stored().toString()))
        assertFalse(recovered.body().has("junction_terms_key"))
        assertTrue(recovered.permitted(parseDriverRefusalState(state(1, pending(junction = false), true))))
        assertFalse(recovered.permitted(parseDriverRefusalState(state(1, pending(junction = false)
            .put("choices", JSONArray()), false))))
    }

    @Test
    fun receiptHasTheOriginalRefusalRevisionAndAnExplicitDecision() {
        val raw = pending(junction = false).put("decision", JSONObject.NULL)
        val notice = parseDriverRefusalReceipt(raw, refusalId)
        assertNull(notice.decision)
        val command = requireNotNull(parseDriverRefusalState(state(1, pending(), true)).pending)
            .answer(DriverRefusalDecision.Cancel)
        assertTrue(command.matches(notice))
        assertTrue(command.matches(parseDriverRefusalReceipt(raw.put("decision", "cancel_without_penalty"), refusalId)))
        assertFalse(command.matches(notice.copy(revision = 2)))
        assertThrows(Exception::class.java) { parseDriverRefusalReceipt(raw.put("decision", "junction"), refusalId) }
        assertThrows(Exception::class.java) { parseDriverRefusalReceipt(raw, "other-refusal") }
    }

    @Test
    fun missingSignalAndUnverifiedJunctionNeverOfferACommand() {
        assertFalse(parseDetourState(JSONObject()).driverRefusalEnabled)
        assertFalse(parseDetourState(JSONObject().put("driver_refusal_enabled", "true")).driverRefusalEnabled)
        assertTrue(parseDetourState(JSONObject().put("driver_refusal_enabled", true)).driverRefusalEnabled)
        assertThrows(Exception::class.java) {
            parseDriverRefusalState(state(1, pending().put("junction_terms_key", JSONObject.NULL), true))
        }
        assertThrows(Exception::class.java) {
            parseDriverRefusalState(state(0, targets = arrayOf(target().put("terms_key", "bad"))))
        }
    }
}
