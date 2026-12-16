package com.yuldash.app.data

import java.time.Instant
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class ShortfallCoverApiTest {
    private val key = "f".repeat(64)
    private val now = System.currentTimeMillis()

    private fun preview(vararg sides: String, total: Any = 7, maximum: Int = 10) =
        JSONObject().put("terms_key", key).put("sides", JSONArray(sides.toList()))
            .put("total_rubles", total).put("maximum_rubles", maximum)

    @Test
    fun `preview accepts agreed sides and a zero or large integral contribution`() {
        assertEquals(0, parseShortfallCoverPreview(preview("pickup", total = 0)).totalRubles)
        assertEquals(listOf("dropoff"), parseShortfallCoverPreview(preview("dropoff")).sides)
        val joint = parseShortfallCoverPreview(preview("pickup", "dropoff", total = Int.MAX_VALUE, maximum = Int.MAX_VALUE))
        assertEquals(listOf("pickup", "dropoff"), joint.sides)
        assertEquals(Int.MAX_VALUE, joint.totalRubles)
    }

    @Test
    fun `preview rejects bad amounts keys and side combinations`() {
        val rejected = listOf(
            preview(), preview("dropoff", "pickup"), preview("pickup", "pickup"), preview("other"),
            preview("pickup", total = -1), preview("pickup", total = 11),
            preview("pickup", total = "7"), preview("pickup", total = 7.0),
            preview("pickup").put("terms_key", "F".repeat(64)),
        )
        rejected.forEach { body -> assertThrows(Exception::class.java) { parseShortfallCoverPreview(body) } }
    }

    @Test
    fun `receipt accepts explicit UTC and validates data again`() {
        val body = preview("pickup").put("accepted_at", "2026-12-13T12:35:00.123456Z")
        assertEquals(Instant.parse("2026-12-13T12:35:00.123456Z"), parseShortfallCoverReceipt(body).acceptedAt)
        assertThrows(Exception::class.java) {
            parseShortfallCoverReceipt(body.put("accepted_at", "2026-12-13T12:35:00"))
        }
        assertThrows(Exception::class.java) {
            parseShortfallCoverReceipt(body.put("accepted_at", "2026-12-13T12:35:00Z").put("total_rubles", -1))
        }
    }

    @Test
    fun `after restart exact retry uses original key and refuses other terms`() {
        var persisted: String? = null
        fun store() = CommandIntent({ persisted }, { _, data -> persisted = data; true }, { now })
        val offer = parseShortfallCoverPreview(preview("pickup"))
        val command = offer.command(5)
        val original = store().prepare("owner", 5, command.payloadHash, null, retry = false,
            detourCoverTermsKey = key)
        val recovered = SavedShortfallCover(store().list("owner").single())
        assertEquals(original, recovered.slot)
        assertTrue(recovered.canRetry(offer))
        assertFalse(recovered.canRetry(offer.copy(totalRubles = 8)))
        assertFalse(recovered.canRetry(offer.copy(termsKey = "a".repeat(64))))
        assertEquals(original, store().prepare("owner", 5, command.payloadHash, original.key, retry = true,
            detourCoverTermsKey = key))
        assertThrows(CommandIntent.Failure::class.java) {
            store().prepare("owner", 5, command.payloadHash, original.key, retry = true,
                detourCoverTermsKey = "a".repeat(64))
        }
        assertFalse(persisted.orEmpty().contains("total_rubles"))
        assertTrue(store().settle("owner", original, CommandIntent.State.Applied))
        assertFalse(SavedShortfallCover(store().list("owner").single()).canRetry(offer))
    }

    @Test
    fun `common receipt binds terminal outcome to original booking and hash`() {
        val offer = parseShortfallCoverPreview(preview("pickup"))
        val saved = SavedShortfallCover(CommandIntent.Slot(
            5, "cmd1_12345678-1234-1234-1234-123456789abc", offer.command(5).payloadHash,
            now, CommandIntent.State.Unknown, detourCoverTermsKey = key,
        ))
        val body = JSONObject().put("state", "unseen").put("scope", JSONObject.NULL)
            .put("ref_kind", JSONObject.NULL).put("ref_id", JSONObject.NULL)
            .put("current", JSONObject.NULL).put("result_code", JSONObject.NULL)
        assertEquals(ShortfallCoverResult.Unseen, parseShortfallCoverIntent(body, saved))
        body.put("state", "closed_no_effect").put("scope", ShortfallCoverApi.SCOPE)
            .put("target_id", 5).put("payload_hash", saved.slot.hash).put("result_code", "intent_closed")
        assertEquals(ShortfallCoverResult.Refused(CommandIntent.State.Closed), parseShortfallCoverIntent(body, saved))
        assertThrows(IllegalArgumentException::class.java) { parseShortfallCoverIntent(body.put("target_id", 4), saved) }
    }
}
