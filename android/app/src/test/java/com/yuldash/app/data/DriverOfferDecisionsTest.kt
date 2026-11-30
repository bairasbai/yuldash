package com.yuldash.app.data

import com.yuldash.app.DriverOfferForeground
import java.time.Instant
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = android.app.Application::class)
class DriverOfferDecisionsTest {
    private class MemoryStorage : DriverAcceptAttemptStorage {
        var row: DriverAcceptPending? = null
        override suspend fun pending() = row
        override fun ownsOnWire(item: DriverAcceptPending) = row == item
        override suspend fun reserve(item: DriverAcceptPending): Boolean {
            if (row != null) return false
            row = item
            return true
        }
        override suspend fun release(attempt: String): Boolean {
            if (row?.attempt != attempt) return false
            row = null
            return true
        }
    }

    private val now = Instant.parse("2026-11-28T10:00:20Z").toEpochMilli()
    private val deadline = "2026-11-28T13:00:21.654321+03:00"
    private val oldRevision = "a".repeat(64)
    private val newRevision = "b".repeat(64)
    private val proof = "0".repeat(64)
    private val old = fixtureOffer(oldRevision)
    private val revised = fixtureOffer(newRevision).copy(paymentMethod = "sbp")
    private val receipt = "7.${"c".repeat(64)}.${"d".repeat(64)}"

    private fun fixtureOffer(revision: String) = InstantOrderDto(
        id = 42, status = "offered", role = "driver",
        fromLat = 1.0, fromLng = 2.0, toLat = 3.0, toLng = 4.0,
        fromText = "А", toText = "Б", category = "standard", paymentMethod = "cash",
        priceEstimate = 300, priceFinal = null, distanceKm = 1.0, etaMin = 2.0,
        driverId = 7, passengerId = null, offerExpiresAt = deadline,
        cancelBy = "", cancelReason = "", surgeK = 1.0,
        waitingStartedAt = null, waitingFeeKop = 0, cancelFeeKop = 0, noShow = false,
        waitFreeMin = 0, waitFeeRubPerMin = 0, noShowAt = null, cancelFeeNowKop = 0,
        passengerRating = null, passengerTrips = 0, driverVerified = false, driverRating = 0.0,
        driverName = "", driverCar = "", driverPhone = "", passengerName = "", passengerPhone = "",
        acceptOfferRevision = revision, acceptOfferProof = proof,
    )

    @Test fun foregroundUpdatesSameDeadlineDoesNotCloseLaterRevision() {
        val oldBinding = checkNotNull(ShownDriverOffer.from(old))
        val newBinding = checkNotNull(ShownDriverOffer.from(revised))
        val first = DriverOfferForeground().observed(Result.success(DriverOfferStateDto(old)), now)
        assertTrue(first.canAct(oldBinding, now))
        assertEquals(first, first.observed(Result.failure(Exception("transient")), now))
        val next = first.observed(Result.success(DriverOfferStateDto(revised)), now)
        assertEquals("sbp", next.shown?.paymentMethod)
        assertFalse(next.canAct(oldBinding, now))
        assertTrue(next.canAct(newBinding, now))
        assertEquals(next, next.closeExact(oldBinding))
        assertNull(next.closeExact(newBinding).observed(Result.success(DriverOfferStateDto(revised)), now).shown)
        assertNull(next.observed(Result.success(DriverOfferStateDto()), now).shown)
    }

    @Test fun revisedTapNeedsExactRetirementAndNeverReplaysPreviousMutation() = runBlocking {
        val calls = mutableListOf<Pair<String, String>>()
        val storage = MemoryStorage()
        var canRetire = false
        var live = true
        fun create() = DriverOfferDecisions(7, { live }, storage, { method, path, body, permit ->
            assertTrue(permit())
            calls += method to path
            when {
                path.endsWith("/accept/v3") && body?.optString("offer_revision") == oldRevision ->
                    Result.failure(ApiException(409, "changed", "taxi_offer_changed"))
                path.startsWith("/instant/driver/accept-status/v2?") -> {
                    assertTrue(path.contains("offer_revision=$oldRevision"))
                    Result.success(JSONObject("""{"state":"unknown"}"""))
                }
                path.endsWith("/accept-retirement/v3") -> {
                    assertEquals(oldRevision, body?.getString("offer_revision"))
                    assertEquals(proof, body?.getString("offer_proof"))
                    Result.success(JSONObject().put("state", if (canRetire) "retired" else "unknown"))
                }
                path.endsWith("/accept/v3") && body?.optString("offer_revision") == newRevision ->
                    Result.success(JSONObject())
                else -> error("Unexpected route $path")
            }
        }, { revised.copy(status = "accepted") })
        val first = create()
        assertEquals(DriverOfferTap.Changed, first.accept(old))
        assertEquals(oldRevision, storage.row?.offerRevision)
        val recreated = create()
        assertEquals(DriverOfferEvidence.Pending, recreated.resolve(explicit = false))
        assertEquals(DriverOfferTap.Pending, recreated.accept(revised))
        assertEquals(1, calls.count { it.first == "POST" })
        canRetire = true
        assertEquals(DriverOfferEvidence.Retired, recreated.resolve(explicit = true))
        assertNull(storage.row)
        assertTrue(recreated.accept(revised) is DriverOfferTap.Applied)
        live = false
        assertEquals(DriverOfferTap.SessionChanged, recreated.accept(revised))
        assertEquals(listOf("POST", "GET", "GET", "POST", "POST"), calls.map { it.first })
    }

    @Test fun skipHasNoLegacyFallbackAndReasonUsesReceiptOnly() = runBlocking {
        val calls = mutableListOf<String>()
        val storage = MemoryStorage()
        var supportsV3 = false
        val api = DriverOfferDecisions(7, { true }, storage, { method, path, body, permit ->
            assertEquals("POST", method)
            assertTrue(permit())
            calls += path
            when (path) {
                "/instant/orders/42/decline/v3" -> {
                    assertEquals(deadline, body?.getString("offer_expires_at"))
                    assertEquals(newRevision, body?.getString("offer_revision"))
                    if (!supportsV3) Result.failure(ApiException(404, "unsupported"))
                    else Result.success(JSONObject().put("order_id", 42).put("released", true).put("feedback_receipt", receipt))
                }
                "/instant/orders/42/decline-feedback/v1" -> {
                    assertEquals(receipt, body?.getString("receipt"))
                    assertEquals("far", body?.getString("reason"))
                    Result.success(JSONObject())
                }
                else -> error("Unexpected route $path")
            }
        }, { error("Skip never parses trips") })
        assertEquals(DriverSkipTap.Unavailable, api.skip(revised.copy(acceptOfferRevision = null)))
        assertTrue(calls.isEmpty())
        assertEquals(DriverSkipTap.Unavailable, api.skip(revised))
        assertEquals(listOf("/instant/orders/42/decline/v3"), calls)
        supportsV3 = true
        val released = api.skip(revised) as DriverSkipTap.Released
        api.feedback(checkNotNull(released.feedback), "far")
        assertEquals(
            listOf("/instant/orders/42/decline/v3", "/instant/orders/42/decline/v3", "/instant/orders/42/decline-feedback/v1"),
            calls,
        )
    }
}
