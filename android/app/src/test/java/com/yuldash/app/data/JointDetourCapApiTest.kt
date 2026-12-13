package com.yuldash.app.data

import android.app.Application
import java.net.InetAddress
import java.time.Instant
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

private val scope = JointDetourCapScope(DetourCapScope("pickup /?&", 4), DetourCapScope("dropoff-43", 7))
private val consent = JointDetourCapConsent("a".repeat(24), 0)

private fun receiptBody() = JSONObject()
    .put("offer_id", consent.offerId)
    .put("maximum_rubles", consent.maximumRubles)
    .put("pickup_proposal_version", scope.pickup.baseVersion)
    .put("dropoff_proposal_version", scope.dropoff.baseVersion)

private fun offerBody(agreed: Boolean = false) = receiptBody()
    .put("passenger_confirmed", agreed)
    .put("expires_at", "2026-12-10T10:52:03.123456Z")

class JointDetourCapApiTest {
    @Test
    fun readsAllFourStatesAndKeepsWholeRublesAndUtc() {
        assertEquals(
            JointDetourCapState.Available,
            parseJointDetourCapState(JSONObject().put("state", "available"), scope),
        )
        assertEquals(
            JointDetourCapState.WaitingPassenger,
            parseJointDetourCapState(JSONObject().put("state", "waiting_passenger"), scope),
        )
        val pending = parseJointDetourCapState(
            JSONObject().put("state", "offered").put("offer", offerBody()), scope,
        ) as JointDetourCapState.Offered
        assertEquals(consent, pending.offer.consent)
        assertEquals(scope, pending.offer.scope)
        assertEquals(Instant.parse("2026-12-10T10:52:03.123456Z"), pending.offer.expiresAt)
        assertFalse(pending.offer.passengerConfirmed)
        assertEquals(
            Int.MAX_VALUE,
            parseJointDetourCapOffer(offerBody(true).put("maximum_rubles", Int.MAX_VALUE), scope)
                .consent.maximumRubles,
        )
        assertEquals(
            JointDetourCapState.Confirmed(JointDetourCapReceipt(consent, scope)),
            parseJointDetourCapState(JSONObject().put("state", "confirmed").put("receipt", receiptBody()), scope),
        )
    }

    @Test
    fun aJointOfferRequiresAnExplicitBooleanToShowPossibleReduction() {
        val body = offerBody().put("maximum_rubles", 50)
        val original = parseJointDetourCapOffer(body, scope)
        assertFalse(original.mayDecrease)
        for (value in listOf(false, "true", 1, JSONObject.NULL, JSONObject())) {
            assertFalse(parseJointDetourCapOffer(body.put("may_decrease", value), scope).mayDecrease)
        }
        val wrapped = JSONObject().put("state", "offered").put("offer", body.put("may_decrease", true))
        val withHint = (parseJointDetourCapState(wrapped, scope) as JointDetourCapState.Offered).offer
        assertTrue(withHint.mayDecrease)
        assertEquals(original.consent, withHint.consent)
        assertFalse(parseJointDetourCapOffer(body.put("maximum_rubles", 0), scope).mayDecrease)
    }

    @Test
    fun rejectsMalformedAmountsDatesAndEitherStaleVersion() {
        val invalid = listOf(
            "offer_id" to "а".repeat(24),
            "maximum_rubles" to "0",
            "maximum_rubles" to 0.0,
            "maximum_rubles" to -1,
            "maximum_rubles" to (Int.MAX_VALUE.toLong() + 1),
            "pickup_proposal_version" to "4",
            "pickup_proposal_version" to 7,
            "dropoff_proposal_version" to 4,
            "dropoff_proposal_version" to (Int.MAX_VALUE.toLong() + 1),
            "expires_at" to "2026-12-10T10:52:03.123456",
            "expires_at" to "2026-12-10T10:52:03+03:00",
            "expires_at" to "2026-02-30T10:52:03Z",
            "passenger_confirmed" to "true",
        )
        for ((key, value) in invalid) {
            assertTrue(key, runCatching { parseJointDetourCapOffer(offerBody().put(key, value), scope) }.isFailure)
        }
        assertTrue(runCatching {
            parseJointDetourCapState(JSONObject().put("state", "new_unknown_state"), scope)
        }.isFailure)
    }

    @Test
    fun exactReceiptChecksBothConsentFieldsAndVersions() {
        assertEquals(JointDetourCapReceipt(consent, scope), parseJointDetourCapReceipt(receiptBody(), scope, consent))
        val different = listOf(
            "offer_id" to "b".repeat(24),
            "maximum_rubles" to 1,
            "pickup_proposal_version" to 5,
            "dropoff_proposal_version" to 8,
        )
        for ((key, value) in different) {
            assertTrue(key, runCatching { parseJointDetourCapReceipt(receiptBody().put(key, value), scope, consent) }.isFailure)
        }
    }

    @Test
    fun olderDetourModesRemainCompatibleAndJointScopeRequiresTwoStrictVersions() {
        fun agreement(side: DetourCapScope) = JSONObject()
            .put("proposal_id", side.proposalId)
            .put("proposal_version", side.baseVersion)
            .put("fallback", "Остановка")
            .put("confirmed_at", "2026-12-10T09:00:00Z")

        val pickup = agreement(scope.pickup)
        val dropoff = agreement(scope.dropoff)
        val agreements = JSONObject().put("pickup", pickup).put("dropoff", dropoff)
        val body = JSONObject().put("agreements", agreements).put("cap_mode", "required")
        assertEquals(DetourCapMode.Required, parseDetourState(body).capMode)
        assertFalse(parseDetourState(body).jointCapEnabled)
        for (value in listOf(false, "true", 1, JSONObject.NULL)) {
            val parsed = parseDetourState(body.put("joint_cap_enabled", value))
            assertFalse(parsed.jointCapEnabled)
            assertNull(parsed.jointCapScope)
        }
        val enabled = parseDetourState(body.put("joint_cap_enabled", true))
        assertTrue(enabled.jointCapEnabled)
        assertEquals(scope, enabled.jointCapScope)
        pickup.put("proposal_version", "4")
        val malformed = parseDetourState(body)
        assertEquals(4, malformed.agreements.getValue("pickup").proposalVersion)
        assertNull(malformed.jointCapScope)
        pickup.put("proposal_version", scope.dropoff.baseVersion)
        assertNull(parseDetourState(body).jointCapScope)
        agreements.remove("dropoff")
        assertNull(parseDetourState(body).jointCapScope)
    }
}

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class JointDetourCapHttpTest {
    private lateinit var server: MockWebServer
    private val path = "/bookings/42/detour/joint-cap"

    @Before
    fun setup() {
        ApiClient.resetForTest()
        server = MockWebServer().apply { start(InetAddress.getByName("127.0.0.1"), 0) }
        val address = "http://127.0.0.1:${server.port}"
        ApiClient.testBaseUrl = address
        assertEquals(address, ApiClient.apiBase())
        ApiClient.testTimeoutMs = null
        ApiClient.testRetryTimeoutMs = 1_500
        ApiClient.init(RuntimeEnvironment.getApplication())
        ApiClient.saveToken(COMMAND_TEST_TOKEN)
    }

    @After
    fun cleanup() {
        ApiClient.resetForTest()
        ApiClient.testRetryTimeoutMs = null
        if (::server.isInitialized) server.shutdown()
    }

    private fun takeRequest() = checkNotNull(server.takeRequest(3, TimeUnit.SECONDS))

    private fun response(body: JSONObject, code: Int = 200) =
        MockResponse().setResponseCode(code).setBody(body.toString())

    private fun unavailable(code: Int) =
        MockResponse().setResponseCode(code).setBody("""{"detail":{"code":"detour_cap_unavailable"}}""")

    @Test
    fun readsByBothEscapedAgreementsWithFreshAuthenticatedRequest() = runBlocking {
        server.enqueue(response(JSONObject().put("state", "waiting_passenger")))
        val owner = ApiClient.queueSessionGeneration()
        assertEquals(JointDetourCapState.WaitingPassenger, JointDetourCapApi.read(42, owner, scope).getOrThrow())
        val request = takeRequest()
        assertEquals("GET", request.method)
        assertEquals("Bearer $COMMAND_TEST_TOKEN", request.getHeader("Authorization"))
        assertEquals("no-cache, no-store", request.getHeader("Cache-Control"))
        val url = requireNotNull(request.requestUrl)
        assertEquals(path, url.encodedPath)
        assertEquals(scope.pickup.proposalId, url.queryParameter("pickup_proposal_id"))
        assertEquals("4", url.queryParameter("pickup_proposal_version"))
        assertEquals(scope.dropoff.proposalId, url.queryParameter("dropoff_proposal_id"))
        assertEquals("7", url.queryParameter("dropoff_proposal_version"))
    }

    @Test
    fun driverAndPassengerSubmitTheSameExactJointConsent() = runBlocking {
        val owner = ApiClient.queueSessionGeneration()
        server.enqueue(response(offerBody()))
        server.enqueue(response(offerBody(agreed = true)))
        server.enqueue(response(receiptBody()))
        assertEquals(consent, JointDetourCapApi.quote(42, owner, scope).getOrThrow().consent)
        assertTrue(JointDetourCapApi.accept(42, owner, scope, consent).getOrThrow().passengerConfirmed)
        assertEquals(JointDetourCapReceipt(consent, scope), JointDetourCapApi.confirm(42, owner, scope, consent).getOrThrow())

        val quote = takeRequest()
        val accept = takeRequest()
        val confirm = takeRequest()
        assertEquals(listOf("$path/quote", "$path/accept", "$path/confirm"), listOf(quote.path, accept.path, confirm.path))
        assertTrue(listOf(quote, accept, confirm).all { it.method == "POST" })
        assertEquals(scope.body().toString(), quote.body.readUtf8())
        val acceptedBody = accept.body.readUtf8()
        assertEquals(consent.body(scope).toString(), acceptedBody)
        assertEquals(acceptedBody, confirm.body.readUtf8())
        assertEquals(3, server.requestCount)
    }

    @Test
    fun currentUnavailabilityAndExactReceiptAbsenceAreSeparateFromTransportFailure() = runBlocking {
        val owner = ApiClient.queueSessionGeneration()
        server.enqueue(unavailable(404))
        server.enqueue(unavailable(409))
        repeat(2) {
            assertEquals(JointDetourCapState.Unavailable, JointDetourCapApi.read(42, owner, scope).getOrThrow())
            assertEquals("GET", takeRequest().method)
        }
        server.enqueue(unavailable(404))
        assertNull(JointDetourCapApi.receipt(42, owner, scope, consent).getOrThrow())
        assertEquals("$path/receipts/${consent.offerId}", takeRequest().path)

        server.enqueue(unavailable(409))
        assertEquals(409, (JointDetourCapApi.receipt(42, owner, scope, consent).exceptionOrNull() as? ApiException)?.status)
        takeRequest()
        server.enqueue(response(JSONObject(), 404))
        assertEquals(404, (JointDetourCapApi.receipt(42, owner, scope, consent).exceptionOrNull() as? ApiException)?.status)
        takeRequest()
        server.enqueue(response(JSONObject(), 503))
        assertEquals(503, (JointDetourCapApi.read(42, owner, scope).exceptionOrNull() as? ApiException)?.status)
        takeRequest()
        server.enqueue(response(receiptBody()))
        assertEquals(JointDetourCapReceipt(consent, scope), JointDetourCapApi.receipt(42, owner, scope, consent).getOrThrow())
        val exact = takeRequest()
        assertEquals("$path/receipts/${consent.offerId}", exact.path)
        assertEquals("no-cache, no-store", exact.getHeader("Cache-Control"))
    }

    @Test
    fun lostReplyRedirectAnd401NeverRepeatAWrite() = runBlocking {
        val owner = ApiClient.queueSessionGeneration()
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        assertTrue(JointDetourCapApi.confirm(42, owner, scope, consent).isFailure)
        assertEquals("$path/confirm", takeRequest().path)
        assertEquals(1, server.requestCount)

        server.enqueue(MockResponse().setResponseCode(307).addHeader("Location", server.url("$path/accept").toString()))
        assertEquals(307, (JointDetourCapApi.accept(42, owner, scope, consent).exceptionOrNull() as? ApiException)?.status)
        assertEquals("$path/accept", takeRequest().path)
        assertEquals(2, server.requestCount)

        server.enqueue(MockResponse().setResponseCode(401))
        assertEquals(401, (JointDetourCapApi.quote(42, owner, scope).exceptionOrNull() as? ApiException)?.status)
        assertEquals("$path/quote", takeRequest().path)
        assertEquals(3, server.requestCount)
        assertEquals(owner, ApiClient.queueSessionGeneration())
    }

    @Test
    fun accountChangePreventsSendingOldOwnerConsent() = runBlocking {
        val oldOwner = ApiClient.queueSessionGeneration()
        ApiClient.saveToken("test.eyJzdWIiOiI4In0.signature")
        assertTrue(JointDetourCapApi.confirm(42, oldOwner, scope, consent).isFailure)
        assertTrue(JointDetourCapApi.receipt(42, oldOwner, scope, consent).isFailure)
        assertEquals(0, server.requestCount)
    }
}
