package com.yuldash.app.data

import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class DriverBookingDecisionApiTest {
    private lateinit var server: MockWebServer
    private val terms = "a".repeat(64)

    @Before fun setup() {
        ApiClient.resetForTest()
        server = MockWebServer().apply { start() }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 2000
        startBookingCommandSession(server)
    }

    @After fun cleanup() {
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    private fun request() = checkNotNull(server.takeRequest(3, TimeUnit.SECONDS))
    private fun generation() = ApiClient.queueSessionGeneration()
    private suspend fun pending() = BookingDecisionApi.pending(generation()).getOrThrow()
    private fun json(body: String, code: Int = 200) = MockResponse().setBody(body).setResponseCode(code)
    private fun preview(status: String) = json(JSONObject().put("booking_status", status).put("terms_key", terms).toString())
    private fun role(role: String = "driver") = json(JSONObject().put("role", role).toString())

    @Test fun confirmLostReplyReopensWithNoBodyAndCannotBecomeADifferentAction() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Confirm).isFailure)
        assertEquals("/me", request().path)
        val first = request()
        assertEquals("/bookings/21/commands/v1/confirm", first.path)
        assertEquals(0L, first.bodySize)
        val saved = pending().single()
        assertEquals(saved.key, first.getHeader("Idempotency-Key"))

        startBookingCommandSession(server)
        assertEquals(saved, pending().single())
        assertEquals("/me", request().path)
        server.enqueue(json("""{"state":"unseen","scope":null,"ref_id":null,"current":null}"""))
        assertEquals(CommandIntent.State.Unknown, BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Decline).getOrThrow().state)
        assertEquals("GET", request().method)
        server.enqueue(json("""{"id":21,"ride_id":4,"passenger_id":8,"status":"cancelled"}"""))
        val applied = BookingDecisionApi.repeat(generation(), saved).getOrThrow()
        assertEquals("cancelled", applied.bookingStatus)
        val repeat = request()
        assertEquals(first.path, repeat.path)
        assertEquals(saved.key, repeat.getHeader("Idempotency-Key"))
        assertEquals(0L, repeat.bodySize)
        assertTrue(pending().isEmpty())
    }

    @Test fun assistedConfirmationReplaysTheAcknowledgementAfterRestart() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.ConfirmAssisted).isFailure)
        assertEquals("/me", request().path)
        val first = request()
        val body = first.body.readUtf8()
        assertEquals("/bookings/21/commands/v1/confirm-boarding-assistance", first.path)
        assertTrue(JSONObject(body).getBoolean("boarding_assistance_seen"))
        val saved = pending().single()
        assertEquals(BookingDecisionAction.ConfirmAssisted, saved.action)
        assertEquals(saved.key, first.getHeader("Idempotency-Key"))

        startBookingCommandSession(server)
        assertEquals(saved, pending().single())
        assertEquals("/me", request().path)
        server.enqueue(json("""{"id":21,"ride_id":4,"passenger_id":8,"status":"confirmed"}"""))
        assertEquals("confirmed", BookingDecisionApi.repeat(generation(), saved).getOrThrow().bookingStatus)
        val repeated = request()
        assertEquals(first.path, repeated.path)
        assertEquals(saved.key, repeated.getHeader("Idempotency-Key"))
        assertEquals(body, repeated.body.readUtf8())
        assertTrue(pending().isEmpty())
    }

    @Test fun driverEquipmentConfirmationKeepsVersionAndExplicitHelpOnExactReplay() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        val acknowledgement = ChildRestraintConfirmation(47, assisted = true)
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.ConfirmChildRestraint, childRestraint = acknowledgement).isFailure)
        assertEquals("/me", request().path)
        val first = request()
        val wire = first.body.readUtf8()
        val body = JSONObject(wire)
        assertEquals("/bookings/21/commands/v1/confirm-child-restraint", first.path)
        assertEquals(47L, body.getLong("expected_terms_version"))
        assertTrue(body.getBoolean("child_restraint_confirmed"))
        assertTrue(body.getBoolean("boarding_assistance_seen"))
        val saved = pending().single()
        assertEquals(acknowledgement, saved.childRestraint)
        assertFalse(ChildRestraintConfirmation(47, assisted = false).toJson().has("boarding_assistance_seen"))

        ApiClient.saveToken("test.eyJzdWIiOiI4In0.signature")
        server.enqueue(json("""{"id":8,"created_at":"2026-01-01T00:00:00Z"}"""))
        assertTrue(BookingDecisionApi.repeat(generation(), saved).isFailure)
        assertEquals("/me", request().path)
        assertEquals(3, server.requestCount)

        startBookingCommandSession(server)
        assertEquals(saved, pending().single())
        assertEquals("/me", request().path)
        server.enqueue(json("""{"id":21,"ride_id":4,"passenger_id":8,"status":"confirmed","child_restraint_confirmed":true,
            "child_restraint_mode":"driver","child_restraint_request":{"seats":1,"boosters":0}}"""))
        assertEquals("confirmed", BookingDecisionApi.repeat(generation(), saved).getOrThrow().bookingStatus)
        val repeated = request()
        assertEquals(first.path, repeated.path)
        assertEquals(first.getHeader("Idempotency-Key"), repeated.getHeader("Idempotency-Key"))
        assertEquals(wire, repeated.body.readUtf8())
        assertTrue(pending().isEmpty())
    }

    @Test fun updatesStockUsingTheVisibleVersionAndChecksTheReturnedStock() = runBlocking {
        val stock = ChildRestraintCount(2, 1)
        server.enqueue(json("""{"terms_version":48,"stock":{"seats":2,"boosters":1}}"""))
        assertTrue(updateRideChildRestraintStock(generation(), 4, 47, stock).isSuccess)
        assertEquals("/me", request().path)
        val sent = request()
        assertEquals("POST", sent.method)
        assertEquals("/rides/4/child-restraint-stock", sent.path)
        val body = JSONObject(sent.body.readUtf8())
        assertEquals(47L, body.getLong("expected_terms_version"))
        assertEquals(stock, readChildRestraintCount(body.getJSONObject("stock")))

        server.enqueue(json("""{"terms_version":49,"stock":{"seats":1,"boosters":1}}"""))
        assertTrue(updateRideChildRestraintStock(generation(), 4, 48, stock).isFailure)
        assertEquals("/rides/4/child-restraint-stock", request().path)
    }

    private fun noShowBooking() = """{"id":21,"ride_id":4,"passenger_id":8,"status":"cancelled","no_show":true}"""

    @Test fun appliedConfirmationAllowsBodylessNoShowAndTheSameKeySurvivesTwoLostReplies() = runBlocking {
        server.enqueue(json("""{"id":21,"ride_id":4,"passenger_id":8,"status":"confirmed"}"""))
        assertEquals("confirmed", BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Confirm).getOrThrow().bookingStatus)
        assertEquals("/me", request().path)
        val confirmKey = request().getHeader("Idempotency-Key")

        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.NoShow).isFailure)
        val first = request()
        val saved = pending().single()
        assertEquals(BookingDecisionAction.NoShow, saved.action)
        assertNull(saved.termsKey)
        assertEquals("/bookings/21/commands/v1/no-show", first.path)
        assertEquals(0L, first.bodySize)
        assertNotEquals(confirmKey, saved.key)
        assertEquals(saved.key, first.getHeader("Idempotency-Key"))

        startBookingCommandSession(server)
        OfflineTripSnapshots.activate(7, null, generation())
        assertEquals(saved, pending().single())
        assertEquals("/me", request().path)
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.repeat(generation(), saved).isFailure)
        val repeated = request()
        assertEquals(first.path, repeated.path)
        assertEquals(0L, repeated.bodySize)
        assertEquals(saved.key, repeated.getHeader("Idempotency-Key"))
        assertEquals(saved, pending().single())

        server.enqueue(json("""{"state":"applied","scope":"booking.no_show","ref_kind":"booking","ref_id":21,"current":${noShowBooking()}}"""))
        server.enqueue(json("""{"role":"driver","status":"cancelled"}"""))
        val result = BookingDecisionApi.check(generation(), saved, false).getOrThrow()
        assertTrue(result.noShow)
        assertEquals("cancelled", result.bookingStatus)
        val read = request()
        assertEquals("GET", read.method)
        assertEquals("/command-intents/${saved.key}", read.path)
        assertEquals("/bookings/21/role", request().path)
        assertEquals("driver", OfflineTripSnapshots.terminal(21)?.role)
        assertTrue(pending().isEmpty())
    }

    @Test fun unresolvedConfirmationPreventsNoShowAndClosureUsesTheSavedScope() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Confirm).isFailure)
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/commands/v1/confirm", request().path)
        val confirmation = pending().single()
        server.enqueue(json("""{"state":"unseen","scope":null,"ref_id":null,"current":null}"""))
        assertEquals(CommandIntent.State.Unknown, BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.NoShow).getOrThrow().state)
        assertEquals("/command-intents/${confirmation.key}", request().path)
        assertEquals(confirmation, pending().single())

        server.enqueue(json("""{"state":"closed_no_effect","scope":"booking.confirm","current":null}"""))
        assertEquals(CommandIntent.State.Closed, BookingDecisionApi.check(generation(), confirmation, true).getOrThrow().state)
        assertEquals("booking.confirm", JSONObject(request().body.readUtf8()).getString("scope"))
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.NoShow).isFailure)
        request()
        val saved = pending().single()
        server.enqueue(json("""{"state":"closed_no_effect","scope":"booking.no_show","current":null}"""))
        val closed = BookingDecisionApi.check(generation(), saved, true).getOrThrow()
        assertEquals(CommandIntent.State.Closed, closed.state)
        assertFalse(closed.noShow)
        val closedRequest = request()
        assertEquals("/command-intents/${saved.key}/close", closedRequest.path)
        val body = JSONObject(closedRequest.body.readUtf8())
        assertEquals("booking.no_show", body.getString("scope"))
        assertEquals(saved.hash, body.getString("payload_hash"))
        assertTrue(pending().isEmpty())
        assertNull(OfflineTripSnapshots.terminal(21))
    }

    @Test fun noShowRequiresFreshDriverCancellationBeforeClearingThePendingRequest() = runBlocking {
        OfflineTripSnapshots.activate(7, null, generation())
        server.enqueue(json(noShowBooking()))
        server.enqueue(json("""{"role":"passenger","status":"cancelled"}"""))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.NoShow).isFailure)
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/commands/v1/no-show", request().path)
        assertEquals("/bookings/21/role", request().path)
        val saved = pending().single()
        val readReceipt = """{"state":"applied","scope":"booking.no_show","ref_kind":"booking","ref_id":21,"current":${noShowBooking()}}"""
        for (response in listOf(json("""{"role":"driver","status":"onboard"}"""), json("{}", 503))) {
            server.enqueue(json(readReceipt))
            server.enqueue(response)
            assertTrue(BookingDecisionApi.check(generation(), saved, false).isFailure)
            assertEquals("/command-intents/${saved.key}", request().path)
            assertEquals("/bookings/21/role", request().path)
            assertEquals(saved, pending().single())
            assertNull(OfflineTripSnapshots.terminal(21))
        }
        server.enqueue(json("""{"state":"applied","scope":"booking.no_show","ref_kind":"booking","ref_id":21,"result_code":"idempotency_result_gone","current":null}"""))
        server.enqueue(json("{}", 404))
        val gone = BookingDecisionApi.check(generation(), saved, false).getOrThrow()
        assertEquals(CommandIntent.State.Applied, gone.state)
        assertFalse(gone.noShow)
        assertNull(gone.bookingStatus)
        assertEquals("/command-intents/${saved.key}", request().path)
        assertEquals("/bookings/21/role", request().path)
        assertTrue(pending().isEmpty())
        assertNull(OfflineTripSnapshots.terminal(21))
    }

    @Test fun boardingAndCompletionUseTheirOwnKeysAndTheCurrentDriverState() = runBlocking {
        OfflineTripSnapshots.activate(7, null, generation())
        server.enqueue(json("""{"id":21,"ride_id":4,"passenger_id":8,"status":"confirmed"}"""))
        BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Confirm).getOrThrow()
        assertEquals("/me", request().path)
        val confirm = request()

        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Boarded).isFailure)
        val posted = request()
        assertEquals("/bookings/21/commands/v1/driver-status", posted.path)
        val wire = posted.body.readUtf8()
        assertEquals("boarded", JSONObject(wire).getString("status"))
        val pending = pending().single()
        assertEquals(BookingDecisionAction.Boarded, pending.action)
        assertNotEquals(confirm.getHeader("Idempotency-Key"), pending.key)
        assertEquals(pending.key, posted.getHeader("Idempotency-Key"))

        server.enqueue(json("""{"state":"unseen","scope":null,"ref_id":null,"current":null}"""))
        assertEquals(CommandIntent.State.Unknown, BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.DriverDone).getOrThrow().state)
        assertEquals("/command-intents/${pending.key}", request().path)

        server.enqueue(json("""{"ok":true,"id":21,"ride_id":4,"passenger_id":8,"status":"onboard"}"""))
        server.enqueue(json("""{"role":"driver","status":"onboard","boarding_undo_sec":217,"onboard_at":"2026-11-28T00:04:00Z"}"""))
        val boarded = BookingDecisionApi.repeat(generation(), pending).getOrThrow()
        assertEquals("boarded", boarded.appliedDriverStatus)
        assertEquals(217, boarded.boarding?.undoSec)
        val repeat = request()
        assertEquals(posted.path, repeat.path)
        assertEquals(wire, repeat.body.readUtf8())
        assertEquals(pending.key, repeat.getHeader("Idempotency-Key"))
        assertEquals("/bookings/21/role", request().path)

        server.enqueue(json("""{"ok":true,"id":21,"ride_id":4,"passenger_id":8,"status":"done"}"""))
        server.enqueue(json("""{"role":"driver","status":"done"}"""))
        val done = BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.DriverDone).getOrThrow()
        val finish = request()
        assertEquals(posted.path, finish.path)
        assertEquals("done", JSONObject(finish.body.readUtf8()).getString("status"))
        assertNotEquals(pending.key, finish.getHeader("Idempotency-Key"))
        assertEquals("/bookings/21/role", request().path)
        assertEquals("done", done.appliedDriverStatus)
        assertEquals("done", OfflineTripSnapshots.terminal(21)?.status)
        assertTrue(pending().isEmpty())
    }

    @Test fun oldBoardingReceiptAfterCorrectionNeverReboardsUntilADistinctAction() = runBlocking {
        OfflineTripSnapshots.activate(7, null, generation())
        val corrected = """{"role":"driver","status":"confirmed","boarding_undo_confirmed_id":"correction",
            "boarding_undo_onboard_at":"2026-11-28T00:04:00Z"}"""
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Boarded).isFailure)
        assertEquals("/me", request().path)
        val first = request()
        val key = requireNotNull(first.getHeader("Idempotency-Key"))
        val saved = pending().single()
        server.enqueue(json("""{"state":"applied","scope":"booking.driver_status","ref_kind":"booking","ref_id":21,
            "current":{"id":21,"ride_id":4,"passenger_id":8,"status":"confirmed"}}"""))
        server.enqueue(json(corrected))
        val read = BookingDecisionApi.check(generation(), saved, false).getOrThrow()
        assertEquals("confirmed", read.bookingStatus)
        assertEquals("correction", read.boarding?.undo?.confirmedId)
        assertEquals("/command-intents/$key", request().path)
        assertEquals("/bookings/21/role", request().path)
        assertEquals(4, server.requestCount)

        server.enqueue(json(corrected))
        server.enqueue(json("""{"ok":true,"id":21,"ride_id":4,"passenger_id":8,"status":"onboard"}"""))
        server.enqueue(json("""{"role":"driver","status":"onboard","boarding_undo_sec":300,"onboard_at":"2026-11-28T00:06:00Z"}"""))
        assertEquals("onboard", BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Boarded).getOrThrow().bookingStatus)
        assertEquals("/bookings/21/role", request().path)
        val second = request()
        assertEquals(first.path, second.path)
        assertNotEquals(key, second.getHeader("Idempotency-Key"))
        assertEquals("/bookings/21/role", request().path)
    }

    @Test fun declineRequiresPendingTermsAndDoesNotRetryWithNewTerms() = runBlocking {
        server.enqueue(role())
        server.enqueue(preview("pending"))
        server.enqueue(json("""{"detail":{"ru":"Условия отмены изменились.","code":"cancel_terms_changed"}}""", 409))
        server.enqueue(json("""{"state":"rejected","scope":"booking.cancel","current":null}"""))
        val outcome = BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Decline).getOrThrow()
        assertEquals(CommandIntent.State.Rejected, outcome.state)
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/role", request().path)
        assertEquals("/bookings/21/cancel-preview", request().path)
        val sent = request()
        assertEquals("/bookings/21/commands/v1/cancel", sent.path)
        val input = JSONObject(sent.body.readUtf8())
        assertEquals(terms, input.getString("expected_terms_key"))
        assertEquals("", input.getString("reason"))
        assertEquals("GET", request().method)
        server.enqueue(role())
        server.enqueue(preview("confirmed"))
        val failure = BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Decline).exceptionOrNull() as BookingDecisionFailure
        assertEquals(CommandIntent.Problem.Changed, failure.problem)
        assertEquals("/bookings/21/role", request().path)
        assertEquals("/bookings/21/cancel-preview", request().path)
        server.enqueue(role("passenger"))
        val passengerFailure = BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Decline)
            .exceptionOrNull() as BookingDecisionFailure
        assertEquals(CommandIntent.Problem.Changed, passengerFailure.problem)
        assertEquals("/bookings/21/role", request().path)
        assertEquals(8, server.requestCount)
    }

    @Test fun declineLostReplyRepeatsSameKeyAndTermsAfterRestart() = runBlocking {
        server.enqueue(role())
        server.enqueue(preview("pending"))
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Decline).isFailure)
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/role", request().path)
        assertEquals("/bookings/21/cancel-preview", request().path)
        val first = request()
        val saved = pending().single()
        startBookingCommandSession(server)
        assertEquals(saved, pending().single())
        assertEquals("/me", request().path)
        server.enqueue(json("""{"id":21,"ride_id":4,"passenger_id":8,"status":"cancelled","declined":true}"""))
        assertTrue(BookingDecisionApi.repeat(generation(), saved).getOrThrow().declined)
        val repeat = request()
        assertEquals(first.path, repeat.path)
        assertEquals(first.getHeader("Idempotency-Key"), repeat.getHeader("Idempotency-Key"))
        assertEquals(first.body.readUtf8(), repeat.body.readUtf8())
    }

    @Test fun oldServerDoesNotFallBackAndClosingSealsExactDecision() = runBlocking {
        server.enqueue(json("{}", 404))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Confirm).isFailure)
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/commands/v1/confirm", request().path)
        val saved = pending().single()
        server.enqueue(json("""{"state":"closed_no_effect","scope":"booking.confirm","current":null}"""))
        assertEquals(CommandIntent.State.Closed, BookingDecisionApi.check(generation(), saved, true).getOrThrow().state)
        val close = request()
        val input = JSONObject(close.body.readUtf8())
        assertEquals("booking.confirm", input.getString("scope"))
        assertEquals(21, input.getInt("target_id"))
        assertEquals(saved.hash, input.getString("payload_hash"))
        assertTrue(BookingDecisionApi.repeat(generation(), saved).isFailure)
        assertEquals(3, server.requestCount)
    }

    @Test fun passengerConsentPrecedesPostAndReplaysExactReasonAfterRestart() = runBlocking {
        server.enqueue(role("passenger"))
        server.enqueue(json("""{"booking_status":"confirmed","consequence":"late","terms_key":"$terms"}"""))
        val shown = BookingDecisionApi.preparePassengerCancellation(generation(), 21, "confirmed").getOrThrow()
        assertEquals("late", shown.consequence)
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/role", request().path)
        assertEquals("/bookings/21/cancel-preview", request().path)
        assertEquals(3, server.requestCount)
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.cancelPassenger(generation(), shown, "found_other").isFailure)
        val first = request()
        val saved = BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single()
        assertEquals("found_other", saved.reason)
        assertTrue(pending().isEmpty())
        val firstWire = first.body.readUtf8()
        assertEquals("found_other", JSONObject(firstWire).getString("reason"))
        assertEquals(terms, JSONObject(firstWire).getString("expected_terms_key"))

        startBookingCommandSession(server)
        OfflineTripSnapshots.activate(7, null, generation())
        assertEquals(saved, BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single())
        assertEquals("/me", request().path)
        assertTrue(BookingDecisionApi.cancelPassenger(generation(), shown, "").isFailure)
        server.enqueue(json("""{"id":21,"ride_id":4,"passenger_id":7,"status":"cancelled","contact_then_cancel":true}"""))
        val result = BookingDecisionApi.repeat(generation(), saved).getOrThrow()
        val repeat = request()
        assertEquals("/bookings/21/commands/v1/cancel", repeat.path)
        assertEquals(first.getHeader("Idempotency-Key"), repeat.getHeader("Idempotency-Key"))
        assertEquals(firstWire, repeat.body.readUtf8())
        assertEquals("cancelled", result.bookingStatus)
        assertTrue(result.contactThenCancel)
        assertEquals("passenger", OfflineTripSnapshots.terminal(21)?.role)
        assertTrue(BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().isEmpty())
    }

    @Test fun shortfallCancellationReplaysTheExactCommandAfterRestart() = runBlocking {
        val meta = MemoryDiskPreferences()
        val secure = MemoryDiskPreferences()
        val stableScope = "fb735358-4190-4db1-baae-bdf9654829ca"
        OfflineTripSnapshots.installForTest(SnapshotPreferencesDisk(meta, secure)) { null }
        OfflineTripSnapshots.activate(7, stableScope, generation())
        server.enqueue(json("""{"role":"passenger","status":"confirmed"}"""))
        server.enqueue(json("""{"consequence":"no_penalty","terms_key":"$terms"}"""))
        val shown = BookingDecisionApi.preparePassengerCancellation(generation(), 21, "confirmed", shortfall = true).getOrThrow()
        assertEquals(BookingDecisionAction.PassengerCancelShortfall, shown.action)
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/role", request().path)
        assertEquals("/bookings/21/detour/shortfall/cancel-preview", request().path)

        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.cancelPassenger(generation(), shown, "").isFailure)
        val first = request()
        val body = first.body.readUtf8()
        assertEquals("""{"terms_key":"$terms"}""", body)
        val saved = BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single()
        assertNull(saved.reason)
        assertTrue(pending().isEmpty())
        assertTrue(OfflineTripSnapshots.coldPassport.privateCommandHeld(requireNotNull(OfflineTripSnapshots.currentOwner()), 21))

        startBookingCommandSession(server)
        OfflineTripSnapshots.installForTest(SnapshotPreferencesDisk(meta.restarted(), secure.restarted())) { null }
        OfflineTripSnapshots.activate(7, stableScope, generation())
        assertTrue(OfflineTripSnapshots.coldPassport.privateCommandHeld(requireNotNull(OfflineTripSnapshots.currentOwner()), 21))
        assertEquals(saved, BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single())
        assertEquals("/me", request().path)
        server.enqueue(json("""{"state":"unseen","scope":null,"ref_id":null,"current":null}"""))
        assertEquals(CommandIntent.State.Unknown, BookingDecisionApi.check(generation(), saved, false).getOrThrow().state)
        assertEquals("/command-intents/" + saved.key, request().path)
        server.enqueue(json("""{"id":21,"ride_id":4,"passenger_id":7,"status":"cancelled","cancel_reason":"detour_shortfall","contact_then_cancel":true}"""))
        val result = BookingDecisionApi.repeat(generation(), saved).getOrThrow()
        val repeat = request()
        assertEquals("/bookings/21/commands/v1/cancel-detour-shortfall", repeat.path)
        assertEquals(first.path, repeat.path)
        assertEquals(first.getHeader("Idempotency-Key"), repeat.getHeader("Idempotency-Key"))
        assertEquals(body, repeat.body.readUtf8())
        assertEquals("cancelled", result.bookingStatus)
        assertFalse(result.contactThenCancel)
        assertEquals("passenger", OfflineTripSnapshots.terminal(21)?.role)
        assertTrue(BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().isEmpty())
    }

    @Test fun shortfallCancellationPreservesTheHeldIntentWhenNavigationChangesBeforeTransport() = runBlocking {
        val stableScope = "fb735358-4190-4db1-baae-bdf9654829ca"
        OfflineTripSnapshots.installForTest(SnapshotPreferencesDisk(MemoryDiskPreferences(), MemoryDiskPreferences())) { null }
        OfflineTripSnapshots.activate(7, stableScope, generation())
        server.enqueue(json("""{"role":"passenger","status":"confirmed"}"""))
        server.enqueue(json("""{"consequence":"no_penalty","terms_key":"$terms"}"""))
        val shown = BookingDecisionApi.preparePassengerCancellation(generation(), 21, "confirmed", shortfall = true).getOrThrow()
        val owner = requireNotNull(OfflineTripSnapshots.currentOwner())
        val refusal = BookingDecisionApi.cancelPassenger(generation(), shown, "") {
            assertTrue(OfflineTripSnapshots.coldPassport.privateCommandHeld(owner, 21))
            false
        }.exceptionOrNull() as BookingDecisionFailure

        assertEquals(CommandIntent.Problem.Superseded, refusal.problem)
        val saved = BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single()
        assertEquals(BookingDecisionAction.PassengerCancelShortfall, saved.action)
        val repeatRefusal = BookingDecisionApi.repeat(generation(), saved) { false }.exceptionOrNull() as BookingDecisionFailure
        assertEquals(CommandIntent.Problem.Superseded, repeatRefusal.problem)
        assertEquals(saved, BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single())
        assertTrue(OfflineTripSnapshots.coldPassport.privateCommandHeld(owner, 21))
        repeat(3) { assertEquals("GET", request().method) }
        assertEquals(3, server.requestCount)
    }

    @Test fun junctionRecoveryRequiresTheExactReceiptAndFreshMeetingVersion() = runBlocking {
        verifyJunctionRecovery(side = null)
    }

    @Test fun explicitJunctionRejectsAnotherSideAndRepeatsTheSameBodyAfterRestart() = runBlocking {
        verifyJunctionRecovery(side = "dropoff")
    }

    private suspend fun verifyJunctionRecovery(side: String?) {
        val meta = MemoryDiskPreferences()
        val secure = MemoryDiskPreferences()
        val stableScope = "fb735358-4190-4db1-baae-bdf9654829ca"
        OfflineTripSnapshots.installForTest(SnapshotPreferencesDisk(meta, secure)) { null }
        OfflineTripSnapshots.activate(7, stableScope, generation())
        val previewPath = "/bookings/21/detour/shortfall/junction-preview" + side?.let { "?side=$it" }.orEmpty()
        if (side != null) {
            server.enqueue(json("""{"stop":"Alpha","side":"pickup","meeting_version":2,"terms_key":"$terms"}"""))
            assertTrue(BookingDecisionApi.previewShortfallJunction(generation(), 21, side).isFailure)
            assertEquals("/me", request().path)
            assertEquals(previewPath, request().path)
        }
        val returnedSide = side ?: "pickup"
        server.enqueue(json("""{"stop":"Alpha","side":"$returnedSide","meeting_version":2,"terms_key":"$terms"}"""))
        val shown = requireNotNull(BookingDecisionApi.previewShortfallJunction(generation(), 21, side).getOrThrow())
        assertEquals(2, shown.meetingVersion)
        if (side == null) assertEquals("/me", request().path)
        assertEquals(previewPath, request().path)

        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.chooseShortfallJunction(generation(), shown) { true }.isFailure)
        val posted = request()
        assertEquals("/bookings/21/commands/v1/choose-detour-shortfall-junction", posted.path)
        val postedBody = posted.body.readUtf8()
        val expected = if (side == null) """{"terms_key":"$terms"}""" else """{"side":"$side","terms_key":"$terms"}"""
        assertEquals(expected, postedBody)
        val saved = BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single()
        assertEquals(saved.key, posted.getHeader("Idempotency-Key"))
        assertEquals(BookingDecisionAction.PassengerShortfallJunction, saved.action)
        assertEquals(side, saved.junctionSide)
        assertTrue(pending().isEmpty())

        startBookingCommandSession(server)
        OfflineTripSnapshots.installForTest(SnapshotPreferencesDisk(meta.restarted(), secure.restarted())) { null }
        OfflineTripSnapshots.activate(7, stableScope, generation())
        val owner = requireNotNull(OfflineTripSnapshots.currentOwner())
        assertTrue(OfflineTripSnapshots.coldPassport.privateCommandHeld(owner, 21))
        assertEquals(saved, BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single())
        assertEquals("/me", request().path)
        if (side != null) {
            server.enqueue(json("{}", code = 500))
            assertTrue(BookingDecisionApi.repeat(generation(), saved).isFailure)
            val repeated = request()
            assertEquals(posted.path, repeated.path)
            assertEquals(saved.key, repeated.getHeader("Idempotency-Key"))
            assertEquals(postedBody, repeated.body.readUtf8())
        }
        val applied = """{"state":"applied","scope":"booking.detour_shortfall_junction","target_id":21,
            "ref_kind":"booking","ref_id":21,"payload_hash":"{fingerprint}","current":
            {"id":21,"ride_id":4,"passenger_id":7,"status":"confirmed","meeting_version":3}}"""
        fun receipt(hash: String) = json(applied.replace("{fingerprint}", hash))
        server.enqueue(receipt("0".repeat(64)))
        assertTrue(BookingDecisionApi.check(generation(), saved, false).isFailure)
        assertEquals("/command-intents/" + saved.key, request().path)
        assertTrue(OfflineTripSnapshots.coldPassport.privateCommandHeld(owner, 21))

        server.enqueue(receipt(saved.hash))
        server.enqueue(json("""{"booking_id":21,"role":"passenger","status":"confirmed","meeting_version":2}"""))
        assertTrue(BookingDecisionApi.check(generation(), saved, false).isFailure)
        assertEquals("GET", request().method)
        assertEquals("/bookings/21/details", request().path)
        assertTrue(OfflineTripSnapshots.coldPassport.privateCommandHeld(owner, 21))

        server.enqueue(receipt(saved.hash))
        server.enqueue(json("""{"booking_id":21,"role":"passenger","status":"confirmed","meeting_version":3}"""))
        val verified = BookingDecisionApi.check(generation(), saved, false).getOrThrow()
        assertEquals(CommandIntent.State.Applied, verified.state)
        assertEquals("confirmed", verified.bookingStatus)
        assertEquals("GET", request().method)
        assertEquals("/bookings/21/details", request().path)
        assertFalse(OfflineTripSnapshots.coldPassport.privateCommandHeld(owner, 21))
        assertTrue(BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().isEmpty())
    }

    @Test fun shortfallCancellationDoesNotPostInProcessOnlyMode() = runBlocking {
        OfflineTripSnapshots.activate(7, null, generation())
        server.enqueue(json("""{"role":"passenger","status":"confirmed"}"""))
        server.enqueue(json("""{"consequence":"no_penalty","terms_key":"$terms"}"""))
        val shown = BookingDecisionApi.preparePassengerCancellation(generation(), 21, "confirmed", shortfall = true).getOrThrow()
        val refusal = BookingDecisionApi.cancelPassenger(generation(), shown, "").exceptionOrNull() as BookingDecisionFailure
        assertEquals(CommandIntent.Problem.Storage, refusal.problem)
        repeat(3) { assertEquals("GET", request().method) }
        assertEquals(3, server.requestCount)
        assertEquals(BookingDecisionAction.PassengerCancelShortfall,
            BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single().action)
    }

    @Test fun shortfallOptionNeedsAnExplicitBoolean() {
        assertFalse(parseDetourState(JSONObject()).shortfallCancelAvailable)
        assertFalse(parseDetourState(JSONObject().put("shortfall_cancel_available", "true")).shortfallCancelAvailable)
        assertTrue(parseDetourState(JSONObject().put("shortfall_cancel_available", true)).shortfallCancelAvailable)
    }

    @Test fun changedPassengerStageNeverSendsCancellation() = runBlocking {
        server.enqueue(role("passenger"))
        server.enqueue(json("""{"booking_status":"onboard","consequence":"onboard_no_cancel","terms_key":"$terms"}"""))
        val failure = BookingDecisionApi.preparePassengerCancellation(generation(), 21, "confirmed")
            .exceptionOrNull() as BookingDecisionFailure
        assertEquals(CommandIntent.Problem.Changed, failure.problem)
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/role", request().path)
        assertEquals("/bookings/21/cancel-preview", request().path)
        assertEquals(3, server.requestCount)
    }

    @Test fun changedTermsAfterConsentRejectTheOriginalRequestWithoutTakingNewTerms() = runBlocking {
        server.enqueue(role("passenger"))
        server.enqueue(json("""{"booking_status":"pending","consequence":"early","terms_key":"$terms"}"""))
        val shown = BookingDecisionApi.preparePassengerCancellation(generation(), 21, "pending").getOrThrow()
        server.enqueue(json("""{"detail":{"code":"cancel_terms_changed","ru":"Условия отмены изменились."}}""", 409))
        server.enqueue(json("""{"state":"rejected","scope":"booking.cancel","ref_kind":null,"ref_id":null,"current":null,"result_code":"cancel_terms_changed"}"""))
        val result = BookingDecisionApi.cancelPassenger(generation(), shown, "").getOrThrow()
        assertEquals(CommandIntent.State.Rejected, result.state)
        assertEquals("cancel_terms_changed", result.rejectionCode)
        repeat(3) { assertEquals("GET", request().method) }
        val posted = request()
        assertEquals("/bookings/21/commands/v1/cancel", posted.path)
        assertEquals(terms, JSONObject(posted.body.readUtf8()).getString("expected_terms_key"))
        assertEquals("/command-intents/" + posted.getHeader("Idempotency-Key"), request().path)
        assertEquals(5, server.requestCount)
    }

    @Test fun gonePassengerResultSealsOfflinePassportBeforeClearingSavedRequest() = runBlocking {
        OfflineTripSnapshots.activate(7, null, generation())
        val initialEpoch = requireNotNull(OfflineTripSnapshots.gate.beginRead(21, SnapshotAuthorityKind.DETAILS)).epoch
        server.enqueue(role("passenger"))
        server.enqueue(json("""{"booking_status":"confirmed","consequence":"early","terms_key":"$terms"}"""))
        val shown = BookingDecisionApi.preparePassengerCancellation(generation(), 21, "confirmed").getOrThrow()
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.cancelPassenger(generation(), shown, "").isFailure)
        val saved = BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single()
        server.enqueue(json("""{"state":"applied","scope":"booking.cancel","ref_kind":"booking","ref_id":21,"current":null,"result_code":"idempotency_result_gone"}"""))
        val recovered = BookingDecisionApi.check(generation(), saved, false).getOrThrow()
        assertEquals(CommandIntent.State.Applied, recovered.state)
        assertNull(recovered.bookingStatus)
        assertTrue(requireNotNull(OfflineTripSnapshots.gate.beginRead(21, SnapshotAuthorityKind.DETAILS)).epoch > initialEpoch)
        assertTrue(BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().isEmpty())
    }

    @Test fun promisedRestraintRefusalReplaysOriginalMeetingAndTermsAfterRestart() = runBlocking {
        server.enqueue(json("""{"role":"passenger","status":"confirmed"}"""))
        server.enqueue(json("""{"booking_status":"confirmed","consequence":"driver_departed","terms_key":"$terms",
            "promised_child_restraint_refusal_available":true,"meeting_version":7}"""))
        val shown = BookingDecisionApi.preparePassengerCancellation(generation(), 21, "confirmed").getOrThrow()
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/role", request().path)
        assertEquals("/bookings/21/cancel-preview", request().path)
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.cancelPassenger(generation(), shown, PROMISED_RESTRAINT_REFUSAL_REASON).isFailure)
        val first = request()
        assertEquals("/bookings/21/commands/v1/cancel", first.path)
        val firstWire = first.body.readUtf8()
        val body = JSONObject(firstWire)
        assertEquals("child_restraint_missing", body.getString("reason"))
        assertEquals(terms, body.getString("expected_terms_key"))
        assertEquals(7, body.getInt("expected_meet_version"))
        val saved = BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single()
        assertTrue(pending().isEmpty())

        startBookingCommandSession(server)
        OfflineTripSnapshots.activate(7, null, generation())
        assertEquals(saved, BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().single())
        assertEquals("/me", request().path)
        server.enqueue(json("""{"id":21,"ride_id":4,"passenger_id":7,"status":"cancelled","cancel_reason":"child_restraint_missing",
            "no_show":false,"contact_then_cancel":true}"""))
        val result = BookingDecisionApi.repeat(generation(), saved).getOrThrow()
        val repeat = request()
        assertEquals("/bookings/21/commands/v1/cancel", repeat.path)
        assertEquals(first.getHeader("Idempotency-Key"), repeat.getHeader("Idempotency-Key"))
        assertEquals(firstWire, repeat.body.readUtf8())
        assertEquals("cancelled", result.bookingStatus)
        assertTrue(result.childRestraintRefusal)
        assertEquals("passenger", OfflineTripSnapshots.terminal(21)?.role)
        assertTrue(BookingDecisionApi.pending(generation(), passenger = true).getOrThrow().isEmpty())
    }

    @Test fun childRefusalReplaysOriginalMeetingVersionAfterRestartAndClosesOfflinePass() = runBlocking {
        server.enqueue(json("""{"role":"driver","status":"confirmed","child_restraint_refusal_available":true}"""))
        server.enqueue(json("""{"booking_status":"confirmed","meeting_version":7,"child_restraint_refusal_available":true}"""))
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.ChildRestraintRefusal).isFailure)
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/role", request().path)
        assertEquals("/bookings/21/cancel-preview", request().path)
        val first = request()
        val wire = first.body.readUtf8()
        assertEquals("/bookings/21/commands/v1/cancel", first.path)
        assertEquals("child_restraint_missing", JSONObject(wire).getString("reason"))
        assertEquals(7, JSONObject(wire).getInt("expected_meet_version"))
        val saved = pending().single()
        assertEquals(7, saved.restraintMeetingVersion)

        startBookingCommandSession(server)
        OfflineTripSnapshots.activate(7, null, generation())
        assertEquals(saved, pending().single())
        assertEquals("/me", request().path)
        server.enqueue(json("""{"state":"unseen","scope":null,"ref_id":null,"current":null}"""))
        assertEquals(CommandIntent.State.Unknown,
            BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.Boarded).getOrThrow().state)
        assertEquals("/command-intents/${saved.key}", request().path)
        server.enqueue(json("""{"id":21,"ride_id":4,"passenger_id":8,"status":"cancelled","cancel_reason":"child_restraint_missing","no_show":false}"""))
        server.enqueue(json("""{"role":"driver","status":"cancelled"}"""))
        val applied = BookingDecisionApi.repeat(generation(), saved).getOrThrow()
        val repeated = request()
        assertEquals(wire, repeated.body.readUtf8())
        assertEquals(first.getHeader("Idempotency-Key"), repeated.getHeader("Idempotency-Key"))
        assertEquals("/bookings/21/role", request().path)
        assertTrue(applied.childRestraintRefusal)
        assertFalse(applied.noShow)
        assertEquals("driver", OfflineTripSnapshots.terminal(21)?.role)
        assertTrue(pending().isEmpty())
    }

    @Test fun childRefusalCannotUseAnOldOrClosedServerCapability() = runBlocking {
        for (capability in listOf<Any?>(null, false, "true")) {
            val actor = JSONObject().put("role", "driver").put("status", "confirmed")
            if (capability != null) actor.put("child_restraint_refusal_available", capability)
            server.enqueue(json(actor.toString()))
            val failure = BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.ChildRestraintRefusal).exceptionOrNull()
            assertEquals(CommandIntent.Problem.Changed, (failure as BookingDecisionFailure).problem)
        }
        assertEquals("/me", request().path)
        repeat(3) { assertEquals("/bookings/21/role", request().path) }
        assertTrue(pending().isEmpty())
        assertEquals(4, server.requestCount)
    }

    @Test fun childRefusalRequiresAnExactVersionFromFreshPreview() = runBlocking {
        server.enqueue(json("""{"role":"driver","status":"confirmed","child_restraint_refusal_available":true}"""))
        server.enqueue(json("""{"booking_status":"confirmed","meeting_version":"7","child_restraint_refusal_available":true}"""))
        val result = BookingDecisionApi.decide(generation(), 21, BookingDecisionAction.ChildRestraintRefusal)
        assertEquals(CommandIntent.Problem.Changed, (result.exceptionOrNull() as BookingDecisionFailure).problem)
        assertEquals("/me", request().path)
        assertEquals("/bookings/21/role", request().path)
        assertEquals("/bookings/21/cancel-preview", request().path)
        assertTrue(pending().isEmpty())
        assertEquals(3, server.requestCount)
    }

}
