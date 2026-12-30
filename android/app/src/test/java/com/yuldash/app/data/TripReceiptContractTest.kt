package com.yuldash.app.data

import android.app.Application
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.receiptPersonalSegment
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk=[34],application=Application::class)
class TripReceiptContractTest {
    private lateinit var server:MockWebServer
    @Before fun setup() {
        ApiClient.resetForTest();ApiClient.init(ApplicationProvider.getApplicationContext<Application>())
        ApiClient.saveToken("synthetic-receipt-contract-a")
        server=MockWebServer().apply{start()};ApiClient.testBaseUrl=server.url("/").toString().trimEnd('/')
    }
    @After fun cleanup(){ApiClient.resetForTest();server.shutdown()}
    private fun raw(pickup:Any?=JSONObject.NULL,dropoff:Any?=JSONObject.NULL)=JSONObject()
        .put("booking_id",42).put("role","passenger").put("from_city","Сибай").put("to_city","Акъяр")
        .put("pickup_stop",pickup).put("dropoff_stop",dropoff)

    @Test fun parserPreservesMissingNullEmptyAndPublishedStopsWithoutLegacyGuessing() {
        val missing=parseTripReceiptDto(JSONObject());assertNull(missing.pickupStop);assertNull(missing.dropoffStop)
        for(value in listOf(JSONObject.NULL,"","Ургаза")) {
            val dto=parseTripReceiptDto(raw(value,value))
            val expected=if(value===JSONObject.NULL)null else value
            assertEquals(expected,dto.pickupStop);assertEquals(expected,dto.dropoffStop)
        }
    }
    @Test fun personalSegmentNeedsBothKnownAndOnlyEmptyStringResolvesParentEndpoint() {
        assertNull(receiptPersonalSegment(parseTripReceiptDto(raw())))
        assertNull(receiptPersonalSegment(parseTripReceiptDto(raw("Ургаза",JSONObject.NULL))))
        assertNull(receiptPersonalSegment(parseTripReceiptDto(raw(JSONObject.NULL,"Бурибай"))))
        assertEquals("Сибай → Акъяр",receiptPersonalSegment(parseTripReceiptDto(raw("",""))))
        assertEquals("Ургаза → Акъяр",receiptPersonalSegment(parseTripReceiptDto(raw("Ургаза",""))))
        assertEquals("Ургаза → Бурибай",receiptPersonalSegment(parseTripReceiptDto(raw("Ургаза","Бурибай"))))
        assertNull(receiptPersonalSegment(parseTripReceiptDto(raw(" ","Бурибай"))))
    }
    @Test fun driverSegmentClosesAtTheServerDeadlineMeasuredFromRequestStart() {
        val body = raw("Ургаза", "Бурибай").put("role", "driver").put("completed_contact_remaining_ms", 3_000)
        val receipt = parseTripReceiptDto(body, startedElapsedMs = 1_000L)

        assertEquals(4_000L, receipt.completedContactDeadlineElapsedMs)
        assertEquals("Ургаза → Бурибай", receiptPersonalSegment(receipt, nowElapsedMs = 3_999L))
        assertNull(receiptPersonalSegment(receipt, nowElapsedMs = 4_000L))
        assertNull(receiptPersonalSegment(receipt, nowElapsedMs = 4_020L))
        assertNotEquals(receiptFingerprint(receipt), receiptFingerprint(receipt.copy(completedContactDeadlineElapsedMs = 4_001L)))
    }
    @Test fun missingOrInvalidDeadlineHidesOnlyTheDriverSegment() {
        for (remaining in listOf(JSONObject.NULL, 0, -1, "3000", 3.5, Long.MAX_VALUE)) {
            val body = raw("Ургаза", "Бурибай").put("role", "driver").put("completed_contact_remaining_ms", remaining)
            val receipt = parseTripReceiptDto(body, startedElapsedMs = 1_000L)
            assertNull(receipt.completedContactDeadlineElapsedMs)
            assertNull(receiptPersonalSegment(receipt, nowElapsedMs = 1_000L))
            assertEquals("Сибай", receipt.fromCity)
        }
        val legacyDriver = parseTripReceiptDto(raw("Ургаза", "Бурибай").put("role", "driver"), startedElapsedMs = 1_000L)
        assertNull(receiptPersonalSegment(legacyDriver, nowElapsedMs = 1_000L))
        val passenger = parseTripReceiptDto(raw("Ургаза", "Бурибай"), startedElapsedMs = 1_000L)
        assertEquals("Ургаза → Бурибай", receiptPersonalSegment(passenger, nowElapsedMs = 9_999L))
    }
    @Test fun actualApiParsesRawPrivateStopsAndKeepsExistingOwnRatingAndAmount()=runBlocking<Unit> {
        val body=raw("Ургаза","Бурибай").put("ride_id",7).put("amount",300).put("pay_method","cash").put("my_stars",5).put("driver_verified",true)
        server.enqueue(MockResponse().setBody(body.toString()))
        val dto=ApiClient.getTripReceipt(42,ApiClient.queueSessionGeneration()).getOrThrow()
        assertEquals("Ургаза",dto.pickupStop);assertEquals("Бурибай",dto.dropoffStop)
        assertEquals(5,dto.myStars);assertEquals(300,dto.amount);assertEquals("cash",dto.payMethod);assertTrue(dto.driverVerified)
        val request=server.takeRequest();assertEquals("GET",request.method);assertEquals("/trips/42/receipt",request.path)
        assertEquals("Bearer synthetic-receipt-contract-a",request.getHeader("Authorization"))
    }
    @Test fun completedPhoneIsRequestedExplicitlyAndExpiresAtTheMonotonicDeadline() = runBlocking<Unit> {
        val generation = ApiClient.queueSessionGeneration()
        val response = raw()
            .put("phone", "+79000000004")
            .put("can_send_message", true)
            .put("completed_contact_remaining_ms", 3_000)
        server.enqueue(MockResponse().setBody(response.toString()))
        val metadata = ApiClient.getCompletedBookingContact(42, "passenger", generation).getOrThrow()
        assertEquals("/bookings/42/completed-contact", server.takeRequest().path)
        assertTrue(metadata.canSendMessage)
        assertNull(metadata.currentPhone(nowElapsedMs = 0L))

        server.enqueue(MockResponse().setBody(response.toString()))
        val contact = ApiClient.getCompletedBookingContact(42, "passenger", generation, includePhone = true).getOrThrow()
        val request = server.takeRequest()
        assertEquals("/bookings/42/completed-contact?include_phone=true", request.path)
        assertEquals("Bearer synthetic-receipt-contract-a", request.getHeader("Authorization"))
        assertEquals("no-cache, no-store", request.getHeader("Cache-Control"))
        val deadline = requireNotNull(contact.deadlineElapsedMs)
        assertEquals("+79000000004", contact.currentPhone(deadline - 1))
        assertNull(contact.currentPhone(deadline))
    }

    @Test fun completedPhoneRejectsOtherBookingRolesAndIneligibleNumberFormats() = runBlocking<Unit> {
        val generation = ApiClient.queueSessionGeneration()
        val response = raw()
            .put("phone", "released:+79000000004:42")
            .put("can_send_message", true)
            .put("completed_contact_remaining_ms", 3_000)
        server.enqueue(MockResponse().setBody(response.toString()))
        val legacy = ApiClient.getCompletedBookingContact(42, "passenger", generation, includePhone = true)
        assertNull(legacy.getOrThrow().currentPhone(0L))

        val closed = raw()
            .put("phone", "+79000000004")
            .put("can_send_message", false)
            .put("completed_contact_remaining_ms", 3_000)
        server.enqueue(MockResponse().setBody(closed.toString()))
        val forbidden = ApiClient.getCompletedBookingContact(42, "passenger", generation, includePhone = true)
        assertNull(forbidden.getOrThrow().currentPhone(0L))

        server.enqueue(MockResponse().setBody(response.put("role", "driver").toString()))
        assertTrue(ApiClient.getCompletedBookingContact(42, "passenger", generation).isFailure)

        val otherBooking = response.put("role", "passenger").put("booking_id", 43)
        server.enqueue(MockResponse().setBody(otherBooking.toString()))
        assertTrue(ApiClient.getCompletedBookingContact(42, "passenger", generation).isFailure)
    }

    @Test fun completedChatUsesBoundOwnerAndRequestKeyWithoutQueuing() = runBlocking<Unit> {
        val jwt = "test.eyJzdWIiOiI3In0.test"
        ApiClient.saveToken(jwt)
        val owner = ApiClient.queueSessionGeneration()
        assertTrue(ApiClient.sendCompletedBookingMessage(42, "Забыл сумку", "archive-message-1", owner) { false }.isFailure)
        assertEquals(0, server.requestCount)

        server.enqueue(MockResponse().setBody("""{"id":9,"booking_id":42,"sender_id":7,"text":"Забыл сумку"}"""))
        ApiClient.sendCompletedBookingMessage(42, "Забыл сумку", "archive-message-1", owner) { true }.getOrThrow()
        val request = server.takeRequest()
        assertEquals("/bookings/42/messages", request.path)
        assertEquals("POST", request.method)
        assertEquals("archive-message-1", request.getHeader("Idempotency-Key"))
        assertEquals("Bearer $jwt", request.getHeader("Authorization"))
        assertEquals("Забыл сумку", JSONObject(request.body.readUtf8()).optString("text"))

        ApiClient.saveToken("closed-owner")
        assertTrue(ApiClient.sendCompletedBookingMessage(42, "Забыл сумку", "archive-message-1", owner) { true }.isFailure)
        assertEquals(1, server.requestCount)
    }

    @Test fun repeatedLostItemKeepsOriginalExpiryAndRespectsFreshAuthority() {
        val nowWall = java.time.Instant.parse("2026-12-31T10:00:00Z").toEpochMilli()
        val nowElapsed = 10_000L
        val fiveMinutesLater = "2026-12-31T10:05:00"
        assertEquals(310_000L, lostItemDisplayDeadline(fiveMinutesLater, 600_000L, nowElapsed, nowWall))
        assertEquals(40_000L, lostItemDisplayDeadline(fiveMinutesLater, 40_000L, nowElapsed, nowWall))
        assertNull(lostItemDisplayDeadline("2026-12-31T10:00:00", 600_000L, nowElapsed, nowWall))
        assertNull(lostItemDisplayDeadline(fiveMinutesLater, nowElapsed, nowElapsed, nowWall))
        assertNull(lostItemDisplayDeadline("invalid", 600_000L, nowElapsed, nowWall))
    }

    @Test fun completedChatHistoryDoesNotReplayMissingHistoryThroughLegacyApi() = runBlocking<Unit> {
        val owner = ApiClient.queueSessionGeneration()
        server.enqueue(MockResponse().setResponseCode(404).setBody("{}"))
        assertTrue(ApiClient.getBookingChatMessagePage(42, null, owner, freshRead = true).isFailure)
        val request = server.takeRequest()
        assertEquals("/bookings/42/message-page?limit=100", request.path)
        assertEquals("no-cache, no-store", request.getHeader("Cache-Control"))
        assertEquals(1, server.requestCount)
    }

    @Test fun allReceiptActionsRejectCapturedGenerationBeforeAnyHttp()=runBlocking<Unit> {
        val old=ApiClient.queueSessionGeneration();ApiClient.saveToken("synthetic-receipt-contract-b")
        assertTrue(ApiClient.getTripReceipt(42,old).isFailure)
        assertTrue(ApiClient.getCompletedBookingContact(42, "passenger", old, includePhone = true).isFailure)
        assertTrue(ApiClient.getBookingTipInfo(42,old).isFailure)
        assertTrue(ApiClient.bookingLostItem(42,old).isFailure)
        assertTrue(ApiClient.sayBookingThanks(42,old).isFailure)
        assertEquals("Stale receipt owner must not start HTTP",0,server.requestCount)
    }
    @Test fun currentWarmActionsKeepOriginalPathsAndBodies()=runBlocking<Unit> {
        val generation=ApiClient.queueSessionGeneration()
        server.enqueue(MockResponse().setBody("{}"));ApiClient.sayBookingThanks(42,generation).getOrThrow()
        val thanks=server.takeRequest();assertEquals("POST",thanks.method);assertEquals("/bookings/42/thanks",thanks.path)
        assertEquals(0,JSONObject(thanks.body.readUtf8()).length())
        server.enqueue(MockResponse().setBody("""{"chat_open_until":"2030-01-02T10:00:00Z"}"""))
        assertEquals("2030-01-02T10:00:00Z",ApiClient.bookingLostItem(42,generation).getOrThrow())
        val lost=server.takeRequest();assertEquals("POST",lost.method);assertEquals("/bookings/42/lost-item",lost.path)
        assertEquals(0,JSONObject(lost.body.readUtf8()).length())
    }
}
