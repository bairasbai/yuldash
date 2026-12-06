package com.yuldash.app.data

import android.content.Context
import android.content.SharedPreferences
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class RidePublicationApiTest {
    private lateinit var server: MockWebServer
    private lateinit var crypto: JvmAndroidKeyStoreFixture
    private val depart = "2030-01-02T10:00:00+05:00"
    private val body = JSONObject().put("from_city", "Сибай").put("to_city", "Акъяр").put("depart_at", depart)
        .put("recurrence", "weekly").put("waypoints", "Ургаза (Баймакский р-н)").put("pickup", "Test pickup")
    private val draft = RidePublicationIntent.Draft("a".repeat(64), depart, "ru")

    @Before fun setup() {
        ApiClient.resetForTest()
        crypto = JvmAndroidKeyStoreFixture.install()
        server = MockWebServer().apply { start() }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 2000
        startBookingCommandSession(server)
    }

    @After fun cleanup() {
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
        if (::crypto.isInitialized) crypto.close()
    }

    private fun request() = checkNotNull(server.takeRequest(3, TimeUnit.SECONDS))
    private fun generation() = ApiClient.queueSessionGeneration()
    private suspend fun saved() = checkNotNull(RidePublicationApi.saved(generation()).getOrThrow())

    // These transport tests use the authenticated publication fixture, not a new
    // login immediately after the guest suite starts asynchronous logout cleanup.
    private suspend fun publishThroughTransport(response: MockResponse): Result<JSONObject> {
        assertEquals(7, ApiClient.me().getOrThrow().getInt("id"))
        assertEquals("/me", request().path)
        server.enqueue(response)
        val key = "cmd1_11111111-1111-1111-1111-111111111111"
        val json = body.toString()
        val result = ApiClient.ridePublicationRequest(
            "POST", "/rides/commands/v1", json, generation(), ApiClient.apiBase(), key,
        )
        val sent = request()
        assertEquals("POST", sent.method)
        assertEquals("/rides/commands/v1", sent.path)
        assertEquals("Bearer $COMMAND_TEST_TOKEN", sent.getHeader("Authorization"))
        assertEquals(key, sent.getHeader("Idempotency-Key"))
        assertEquals(json, sent.body.readUtf8())
        assertEquals(2, server.requestCount)
        return result
    }

    @Test fun publishRide_disconnectAfterRequest_returnsFailureWithoutReplay() = runBlocking {
        val result = publishThroughTransport(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(result.isFailure)
        assertTrue(result.exceptionOrNull() is java.io.IOException)
    }

    @Test fun publishRide_serverError500_failureWithStatus() = runBlocking {
        val failure = publishThroughTransport(MockResponse().setResponseCode(500)).exceptionOrNull()
        assertTrue("expected ApiException, got $failure", failure is ApiException)
        assertEquals(500, (failure as ApiException).status)
    }

    @Test fun startupMovesTheMatchingLegacyBodyBeforeAnyNetworkRequest() = runBlocking {
        val intent = RideSeriesIntent.create(body, listOf(depart))
        val date = intent.dates.single()
        val row = JSONObject().put("depart_at", date.departureUtc).put("command_key", date.commandKey)
            .put("hash", date.payloadHash).put("state", "Unknown").put("already", false)
        val legacy = JSONObject().put("key", intent.baseKey).put("created", System.currentTimeMillis())
            .put("ride", intent.rideBody).put("dates", JSONArray(listOf(row))).toString()
        val base = server.url("/").toString().trimEnd('/')
        val account = CommandIntent.account(base, 7, "2026-01-01T00:00:00Z")
        val legacyKey = RideSeriesStore.prefKey(account)
        val otherAccount = CommandIntent.account(base, 8, "2026-01-01T00:00:00Z")
        val otherKey = RideSeriesStore.prefKey(otherAccount)
        val context = RuntimeEnvironment.getApplication()
        val settings = context.getSharedPreferences("yuldash_booking_commands", Context.MODE_PRIVATE)
        val corruptKey = RideSeriesStore.prefKey(CommandIntent.account(base, 9, "2026-01-01T00:00:00Z"))
        assertTrue(settings.edit().putString(legacyKey, legacy).putString(otherKey, legacy)
            .putString(corruptKey, "{\"ride\":\"Test pickup\",").commit())

        ApiClient.init(context)
        assertEquals(0, server.requestCount)
        assertFalse(JSONObject(settings.getString(legacyKey, null)!!).has("ride"))
        assertFalse(JSONObject(settings.getString(otherKey, null)!!).has("ride"))
        assertEquals("""{"unreadable":true}""", settings.getString(corruptKey, null))
        assertNull(withRidePublicationDraft(generation()) { owner -> series(owner, otherAccount) }.getOrThrow())
        val recovered = RidePublicationApi.savedSeries(generation()).getOrThrow()!!
        assertEquals("/me", request().path)
        assertEquals(intent.rideBody, recovered.rideBody)
        assertEquals(date, recovered.pending.single().date)
    }

    @Test fun oldPublicationCallbacksCannotWriteIntoTheNewLogin() = runBlocking {
        val draft = RidePublicationDraftStore.Editor("""{"comment":"first synthetic account"}""", null)
        val original = generation()
        assertTrue(withRidePublicationDraft(original) { owner -> saveEditor(owner, draft) }.isSuccess)
        ApiClient.saveToken("test.eyJzdWIiOiI5In0.signature")
        assertTrue(withRidePublicationDraft(original) { owner -> saveEditor(owner, draft) }.isFailure)
        assertNull(withRidePublicationDraft(generation()) { owner -> editor(owner) }.getOrThrow())
        assertEquals(0, server.requestCount)
    }

    @Test fun aFailedLegacyCleanupBlocksNewPublicationUntilTheWriteSucceeds() = runBlocking {
        val settings = RuntimeEnvironment.getApplication().getSharedPreferences("yuldash_booking_commands", Context.MODE_PRIVATE)
        val key = RideSeriesStore.prefKey("old-test-account")
        assertTrue(settings.edit().putString(key, "{\"ride\":\"synthetic route\",").commit())
        val failing = object : SharedPreferences by settings {
            override fun edit(): SharedPreferences.Editor {
                val editor = settings.edit()
                return object : SharedPreferences.Editor by editor {
                    override fun commit() = false
                }
            }
        }
        RidePublicationApi.init(failing)
        try {
            assertFalse(RidePublicationApi.pruneDrafts(generation()))
            val rejected = RidePublicationApi.publish(generation(), body, draft, null, retry = false)
            assertEquals(CommandIntent.Problem.Storage,
                (rejected.exceptionOrNull() as RidePublicationIntent.Failure).problem)
            assertEquals("/me", request().path)
            assertEquals(1, server.requestCount)
        } finally {
            RidePublicationApi.init(settings)
        }
        assertTrue(RidePublicationApi.pruneDrafts(generation()))
        assertEquals("""{"unreadable":true}""", settings.getString(key, null))
    }

    @Test fun lostSeriesReplyCanRecoverOneReceiptAndRepeatOnlyTheOtherDate() = runBlocking {
        val series = RideSeriesIntent.create(JSONObject(body.toString()).put("recurrence", "none"),
            listOf(depart, "2030-01-03T10:00:00+05:00"))
        val slot = RidePublicationApi.reserveSeries(generation(), series).getOrThrow()
        assertEquals("/me", request().path)
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(RidePublicationApi.sendSeries(generation(), slot.key).isFailure)
        val sent = request()
        assertEquals("/rides/series", sent.path)
        assertEquals(slot.key, sent.getHeader("Idempotency-Key"))
        assertEquals(2, JSONObject(sent.body.readUtf8()).getJSONArray("departures").length())
        val commandSettings = RuntimeEnvironment.getApplication().getSharedPreferences("yuldash_booking_commands", Context.MODE_PRIVATE)
        val metadata = commandSettings.all.entries.single { it.key.startsWith(RideSeriesStore.prefKey("")) }.value as String
        assertFalse(JSONObject(metadata).has("ride"))
        assertFalse(metadata.contains("Test pickup"))
        assertTrue(RidePublicationApi.publish(generation(), body, draft, null, false).isFailure)
        assertEquals(2, server.requestCount)
        ApiClient.init(RuntimeEnvironment.getApplication())
        enqueueBookingCommandProfile(server)
        assertEquals(slot, RidePublicationApi.savedSeries(generation()).getOrThrow())
        assertEquals("/me", request().path)
        val (first, second) = series.dates
        server.enqueue(MockResponse().setBody("""{"scope":"ride.create","state":"applied","ref_kind":"ride","ref_id":42,"result_code":"idempotency_result_gone","current":null}"""))
        server.enqueue(MockResponse().setBody("""{"scope":null,"state":"unseen","ref_id":null,"current":null}"""))
        val found = RidePublicationApi.checkSeries(generation(), slot.key).getOrThrow()
        assertEquals(listOf(second), found.pending.map { it.date })
        assertEquals(42, found.rows.first().result.rideId)
        assertEquals("/command-intents/" + first.commandKey, request().path)
        assertEquals("/command-intents/" + second.commandKey, request().path)
        server.enqueue(MockResponse().setBody("""{"published":1,"failed":0,"unresolved":0,"items":[{"depart_at":"${second.departureUtc}","outcome":"applied","ride_id":43,"already":false}]}"""))
        val applied = RidePublicationApi.sendSeries(generation(), slot.key).getOrThrow()
        val retry = request()
        assertEquals(slot.key, retry.getHeader("Idempotency-Key"))
        assertEquals("/rides/series", retry.path)
        val dates = JSONObject(retry.body.readUtf8()).getJSONArray("departures")
        assertEquals(1, dates.length())
        assertEquals(second.departureUtc, dates.getString(0))
        assertEquals(listOf(42, 43), applied.rows.map { it.result.rideId })
        RidePublicationApi.releaseSeries(generation(), slot.key).getOrThrow()
        assertNull(RidePublicationApi.savedSeries(generation()).getOrThrow())
    }

    @Test fun lostResponseAndReopenedSessionRepeatExactKeyAndWireBody() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(RidePublicationApi.publish(generation(), body, draft, null, retry = false).isFailure)
        assertEquals("/me", request().path)
        val first = request()
        val originalBytes = first.body.readUtf8()
        val slot = saved()
        assertEquals(slot.key, first.getHeader("Idempotency-Key"))
        assertEquals(CommandFingerprint.create("ride.create", null, body).payloadHash, slot.hash)
        ApiClient.init(RuntimeEnvironment.getApplication())
        enqueueBookingCommandProfile(server)
        assertEquals(slot, saved())
        assertEquals("/me", request().path)
        assertEquals(originalBytes, RidePublicationApi.preparedBody(generation(), slot).getOrThrow())

        val edited = JSONObject(body.toString()).put("recurrence", "none")
        val changed = RidePublicationApi.publish(generation(), edited, draft, slot.key, retry = true)
        assertEquals(CommandIntent.Problem.Changed, (changed.exceptionOrNull() as RidePublicationIntent.Failure).problem)
        assertEquals(3, server.requestCount)

        server.enqueue(MockResponse().setBody("""{"id":42,"driver_id":7,"status":"cancelled"}"""))
        val repeated = RidePublicationApi.publish(generation(), body, slot.draft, slot.key, retry = true).getOrThrow()
        assertEquals("cancelled", repeated.outcome.ride?.status)
        val replay = request()
        assertEquals("/rides/commands/v1", replay.path)
        assertEquals(slot.key, replay.getHeader("Idempotency-Key"))
        assertEquals(originalBytes, replay.body.readUtf8())
        assertEquals(CommandIntent.State.Applied, saved().state)
    }

    @Test fun lostPilotRefusalKeepsBothLanguagesOnReopen() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(RidePublicationApi.publish(generation(), body, draft, null, retry = false).isFailure)
        assertEquals("/me", request().path)
        val submitted = request()
        val slot = saved()
        assertEquals("/rides/commands/v1", submitted.path)
        assertEquals(slot.key, submitted.getHeader("Idempotency-Key"))

        startBookingCommandSession(server)
        assertEquals(slot, saved())
        assertEquals("/me", request().path)
        val receipt = """{"scope":"ride.create","state":"rejected","current":null,
            "result_code":"pilot_route_unavailable","ru":"Этот маршрут пока не открыт в Попутке.",
            "ba":"Был маршрут Попуткала әлегә асылмаған."}"""
        server.enqueue(MockResponse().setBody(receipt))
        val unknown = saved()
        assertTrue(unknown.shouldReadOnOpen { error("The unknown command does not require the draft") })
        val refusal = RidePublicationApi.check(generation(), unknown, close = false).getOrThrow()
        val read = request()
        assertEquals("GET", read.method)
        assertEquals("/command-intents/" + slot.key, read.path)
        assertEquals(CommandIntent.State.Rejected, refusal.state)
        assertEquals("Этот маршрут пока не открыт в Попутке.", refusal.rejectionReason?.ru)
        assertEquals("Был маршрут Попуткала әлегә асылмаған.", refusal.rejectionReason?.ba)
        startBookingCommandSession(server)
        val rejected = saved()
        assertEquals("/me", request().path)
        assertEquals(CommandIntent.State.Rejected, rejected.state)
        assertTrue(rejected.shouldReadOnOpen { error("The rejected receipt explains the previous command") })
        server.enqueue(MockResponse().setResponseCode(503))
        assertTrue(RidePublicationApi.check(generation(), rejected, close = false).isFailure)
        assertEquals("/command-intents/" + slot.key, request().path)
        assertEquals(rejected, saved())
        server.enqueue(MockResponse().setBody(receipt))
        assertEquals(refusal, RidePublicationApi.check(generation(), rejected, close = false).getOrThrow())
        assertEquals("/command-intents/" + slot.key, request().path)
        assertEquals(7, server.requestCount)
    }

    @Test fun oldServerNeverFallsBackAndCloseUsesNullTargetAndStoredHash() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(404))
        assertTrue(RidePublicationApi.publish(generation(), body, draft, null, retry = false).isFailure)
        assertEquals("/me", request().path)
        assertEquals("/rides/commands/v1", request().path)
        assertEquals(2, server.requestCount)
        val slot = saved()
        server.enqueue(MockResponse().setBody("""{"scope":"ride.create","state":"closed_no_effect","current":null}"""))
        assertEquals(CommandIntent.State.Closed, RidePublicationApi.check(generation(), slot, close = true).getOrThrow().state)
        val close = request()
        val sent = JSONObject(close.body.readUtf8())
        assertEquals("/command-intents/" + slot.key + "/close", close.path)
        assertEquals("ride.create", sent.getString("scope"))
        assertTrue(sent.has("target_id") && sent.isNull("target_id"))
        assertEquals(slot.hash, sent.getString("payload_hash"))
    }

    @Test fun restoredSeriesRefusalRetainsBothLanguages() = runBlocking {
        val intent = RideSeriesIntent.create(JSONObject(body.toString()).put("recurrence", "none"), listOf(depart))
        val slot = RidePublicationApi.reserveSeries(generation(), intent).getOrThrow()
        assertEquals("/me", request().path)
        server.enqueue(MockResponse().setBody("""{"scope":"ride.create","state":"rejected","current":null,
            "result_code":"time_passed","ru":"Время выезда уже прошло","ba":"Сығыу ваҡыты үтеп киткән"}"""))
        val verified = RidePublicationApi.checkSeries(generation(), slot.key).getOrThrow()
        assertEquals("/command-intents/" + intent.dates.single().commandKey, request().path)
        val refusal = verified.rows.single().result
        assertEquals(CommandIntent.State.Rejected, refusal.state)
        assertEquals("Время выезда уже прошло", refusal.ru)
        assertEquals("Сығыу ваҡыты үтеп киткән", refusal.ba)
        assertEquals(verified, RidePublicationApi.savedSeries(generation()).getOrThrow())
    }

    @Test fun latePublishResponseCannotOverwriteCloseOutcome() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"id":42,"driver_id":7,"status":"active"}""")
            .setBodyDelay(550, TimeUnit.MILLISECONDS))
        val pending = async(Dispatchers.IO) { RidePublicationApi.publish(generation(), body, draft, null, retry = false) }
        assertEquals("/me", request().path)
        val sent = request()
        val slot = saved()
        assertEquals(slot.key, sent.getHeader("Idempotency-Key"))
        server.enqueue(MockResponse().setBody("""{"scope":"ride.create","state":"closed_no_effect","current":null}"""))
        assertEquals(CommandIntent.State.Closed, RidePublicationApi.check(generation(), slot, close = true).getOrThrow().state)
        assertTrue(request().path!!.endsWith("/close"))
        val failure = pending.await().exceptionOrNull() as RidePublicationIntent.Failure
        assertEquals(CommandIntent.Problem.Superseded, failure.problem)
        assertEquals(CommandIntent.State.Closed, saved().state)
    }

    @Test fun deletionPurgesOriginalPublicationWithoutUsingTheReplacementAccount() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(404))
        assertTrue(RidePublicationApi.publish(generation(), body, draft, null, retry = false).isFailure)
        request()
        request()
        val originalSlot = saved()
        val originalGeneration = generation()
        server.enqueue(MockResponse().setBody("""{"ok":true}""").setBodyDelay(400, TimeUnit.MILLISECONDS))
        val deleting = async(Dispatchers.IO) { ApiClient.deleteAccount(originalGeneration) }
        assertEquals("/me/delete", request().path)
        ApiClient.saveToken("test.eyJzdWIiOiI5In0.signature")
        assertTrue(RidePublicationApi.publish(originalGeneration, body, draft, originalSlot.key, retry = true).isFailure)
        assertTrue(deleting.await().isFailure)
        startBookingCommandSession(server)
        assertNull(RidePublicationApi.saved(generation()).getOrThrow())
        assertEquals("/me", request().path)
        assertEquals(4, server.requestCount)
    }

    @Test fun confirmedRefusalKeepsServerExplanation() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(400)
            .setBody("""{"detail":{"ru":"Время выезда уже прошло","ba":"Сығыу ваҡыты үткән"}}"""))
        server.enqueue(MockResponse().setBody("""{"scope":"ride.create","state":"rejected","current":null}"""))
        val result = RidePublicationApi.publish(generation(), body, draft, null, retry = false).getOrThrow().outcome
        assertEquals(CommandIntent.State.Rejected, result.state)
        assertEquals("Время выезда уже прошло", result.rejectionMessage)
        assertEquals(CommandIntent.State.Rejected, saved().state)
    }

    @Test fun receiptRejectsWrongOwnerAndReferenceAndRecognizesGoneResult() {
        val receipt = JSONObject("""{"scope":"ride.create","state":"applied","ref_kind":"ride","ref_id":42,
            "current":{"id":42,"driver_id":8,"status":"done"}}""")
        assertTrue(runCatching { RidePublicationOutcome.fromReceipt(receipt, 7, false) }.isFailure)
        assertEquals("done", RidePublicationOutcome.fromReceipt(receipt, 8, false).ride?.status)
        receipt.put("ref_id", 43)
        assertTrue(runCatching { RidePublicationOutcome.fromReceipt(receipt, 8, false) }.isFailure)
        receipt.put("current", JSONObject.NULL).put("result_code", "idempotency_result_gone")
        val gone = RidePublicationOutcome.fromReceipt(receipt, 8, false)
        assertEquals(CommandIntent.State.Applied, gone.state)
        assertNull(gone.ride)
    }
}
