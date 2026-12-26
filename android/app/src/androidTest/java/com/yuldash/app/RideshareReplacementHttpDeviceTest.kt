package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.isDisplayed
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.lifecycle.SavedStateHandle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

class RideshareReplacementHttpDeviceTest : RequestFeedHttpDeviceTest() {
    @Volatile private var response = READY
    @Volatile private var httpStatus = 200
    @Volatile private var pending: CountDownLatch? = null
    @Volatile private var auth: String? = null
    @Volatile private var supportResponse = MockResponse().setBody("""{"ticket_id":91}""")
    @Volatile private var supportBodySize = -1L
    private lateinit var vm: YuldashViewModel
    private val manual = AtomicBoolean()

    override fun releasePending() { pending?.countDown() }

    override fun reply(request: RecordedRequest): MockResponse = when ("${request.method} ${request.path}") {
        "GET /bookings/47/replacement-rides" -> {
            auth = request.getHeader("Authorization")
            pending?.await(15, TimeUnit.SECONDS)
            MockResponse().setResponseCode(httpStatus).setBody(response)
        }
        "POST /bookings/47/replacement-support" -> {
            supportBodySize = request.bodySize
            pending?.await(15, TimeUnit.SECONDS)
            supportResponse
        }
        "GET /rides/84" -> MockResponse().setBody("""
            {"id":84,"from_city":"Сибай","to_city":"Уфа","waypoints":"Ургаза | Акъяр",
             "depart_at":"2090-04-10T07:00:00","terms_version":8,"seats_left":3,"price":700}
        """.trimIndent())
        else -> MockResponse().setResponseCode(404)
    }

    @Test fun russianLightOpensPrefilledBookingWithoutMutation() = verifyReady(AppLanguage.Ru, false)
    @Test fun bashkirDarkOpensPrefilledBookingWithoutMutation() = verifyReady(AppLanguage.Ba, true)

    @Test fun russianDarkDistinguishesErrorFromEmptyAndOpensSupport() {
        httpStatus = 422
        show(AppLanguage.Ru, true)
        val retry = compose.onNodeWithText("Повторить")
        compose.waitUntil(6000) { retry.isDisplayed() }
        compose.onNodeWithText("Подходящих машин сейчас нет").assertDoesNotExist()
        response = """{"state":"ready","seats":2,"items":[]}"""
        httpStatus = 200
        retry.performClick()
        compose.waitUntil(6000) { compose.onNodeWithText("Подходящих машин сейчас нет").isDisplayed() }
        compose.onNodeWithText("Поддержка").performClick()
        assertEquals(Screen.SupportTickets, vm.screen.value)
        assertEquals(2, requests.count { it == "GET /bookings/47/replacement-rides" })
        assertFalse(requests.any { it.startsWith("POST ") })
    }

    @Test fun bashkirLightUnknownPickupOffersManualSearchAndPermittedSupport() {
        response = """{"state":"unknown_pickup","seats":2,"items":[],"can_create_support_ticket":true}"""
        show(AppLanguage.Ba, false)
        val search = compose.onNodeWithText("Үҙең эҙләү")
        compose.waitUntil(6000) { search.isDisplayed() }
        compose.onNodeWithText("Маршрут участкаһын йәки ултырыу ваҡытын асыҡлап булманы.", substring = true).assertExists()
        compose.onNodeWithText("Мөрәжәғәт булдырыу").assertExists()
        search.performClick()
        assertEquals(true, manual.get())
        assertNull(vm.openGuestBooking.value)
        assertFalse(requests.contains(SUPPORT_POST))
    }

    @Test fun lostSupportReplyRequiresExplicitRepeatAndThenOpensTicket() {
        response = EMPTY_CREATE
        supportResponse = MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
        show(AppLanguage.Ru, true)
        val create = compose.onNodeWithText("Создать обращение")
        compose.waitUntil(6000) { create.isDisplayed() }
        assertFalse(requests.contains(SUPPORT_POST))
        pending = CountDownLatch(1)
        create.performClick()
        compose.waitUntil(6000) { supportBodySize == 0L }
        compose.onNodeWithText("Создаём обращение…").assertExists()
        compose.onNodeWithContentDescription("Создать обращение").assertIsNotEnabled()
        releasePending()

        val retry = compose.onNodeWithText("Повторить отправку")
        compose.waitUntil(6000) { retry.isDisplayed() }
        assertEquals(1, requests.count { it == SUPPORT_POST })
        supportResponse = MockResponse().setBody("""{"ticket_id":91}""")
        retry.performClick()
        val open = compose.onNodeWithText("Открыть обращение №91")
        compose.waitUntil(6000) { open.isDisplayed() }
        open.performClick()
        assertEquals(Screen.SupportTicket, vm.screen.value)
        assertEquals(91, vm.supportTicketId.value)
        assertEquals(listOf("GET /bookings/47/replacement-rides", SUPPORT_POST, SUPPORT_POST), requests.toList())
    }

    @Test fun freshOpenShowsExistingTicketAlongsideAvailableRides() {
        response = JSONObject(READY).put("support_ticket_id", 91).toString()
        show(AppLanguage.Ba, false)
        val open = compose.onNodeWithText("№91 мөрәжәғәтте асыу")
        compose.waitUntil(6000) { open.isDisplayed() }
        compose.onNodeWithTag("replacement-ride-84").assertExists()
        compose.onNodeWithText("Мөрәжәғәт булдырыу").assertDoesNotExist()
        open.performClick()
        assertEquals(Screen.SupportTicket, vm.screen.value)
        assertEquals(91, vm.supportTicketId.value)
        assertFalse(requests.contains(SUPPORT_POST))
    }

    @Test fun previouslyCreatedTicketRemainsVisibleWhenSearchIsUnavailable() {
        response = """{"state":"unavailable","seats":0,"items":[],"support_ticket_id":91}"""
        show(AppLanguage.Ru, false)
        val open = compose.onNodeWithText("Открыть обращение №91")
        compose.waitUntil(6000) { open.isDisplayed() }
        compose.onNodeWithText("Создать обращение").assertDoesNotExist()
        assertFalse(requests.contains(SUPPORT_POST))
    }

    @Test fun supportConflictReadsChangedAlternativesWithoutRepeatingPost() {
        response = EMPTY_CREATE
        supportResponse = MockResponse().setResponseCode(409)
            .setBody("""{"detail":{"code":"replacement_support_unavailable"}}""")
        show(AppLanguage.Ru, false)
        val create = compose.onNodeWithText("Создать обращение")
        compose.waitUntil(6000) { create.isDisplayed() }
        response = READY
        create.performClick()
        compose.waitUntil(6000) { compose.onNodeWithTag("replacement-ride-84").isDisplayed() }
        create.assertDoesNotExist()
        compose.onNodeWithText("Повторить отправку").assertDoesNotExist()
        assertEquals(listOf("GET /bookings/47/replacement-rides", SUPPORT_POST, "GET /bookings/47/replacement-rides"), requests.toList())
    }

    @Test fun lateSupportReplyCannotShowTicketOrNavigateForNextSession() {
        response = EMPTY_CREATE
        show(AppLanguage.Ru, false)
        val create = compose.onNodeWithText("Создать обращение")
        compose.waitUntil(6000) { create.isDisplayed() }
        pending = CountDownLatch(1)
        create.performClick()
        compose.waitUntil(6000) { requests.contains(SUPPORT_POST) }
        compose.runOnIdle { ApiClient.saveToken("synthetic-replacement-other-session") }
        releasePending()
        compose.onNodeWithTag("replacement-rides").assertDoesNotExist()
        compose.onNodeWithText("Открыть обращение №91").assertDoesNotExist()
        assertEquals(Screen.ActiveTrip, vm.screen.value)
        assertEquals(0, vm.supportTicketId.value)
    }

    @Test fun unavailableHidesPanelAfterCheck() {
        response = """{"state":"unavailable","seats":0,"items":[]}"""
        pending = CountDownLatch(1)
        show(AppLanguage.Ru, false)
        val panel = compose.onNodeWithTag("replacement-rides")
        compose.waitUntil(6000) { panel.isDisplayed() && auth != null }
        releasePending()
        compose.waitUntil(6000) { !panel.isDisplayed() }
        panel.assertDoesNotExist()
    }

    @Test fun lateResponseDisappearsOnSessionChange() {
        pending = CountDownLatch(1)
        show(AppLanguage.Ru, false)
        val panel = compose.onNodeWithTag("replacement-rides")
        compose.waitUntil(6000) { panel.isDisplayed() && auth != null }
        compose.runOnIdle { ApiClient.saveToken("synthetic-replacement-other-session") }
        releasePending()
        panel.assertDoesNotExist()
        compose.onNodeWithTag("replacement-ride-84").assertDoesNotExist()
        assertNull(vm.openGuestBooking.value)
        assertEquals(1, requests.count { it == "GET /bookings/47/replacement-rides" })
    }

    private fun verifyReady(language: AppLanguage, dark: Boolean) {
        show(language, dark)
        val candidate = compose.onNodeWithTag("replacement-ride-84")
        compose.waitUntil(6000) { candidate.isDisplayed() }
        compose.onNodeWithText("10.04.2090, 12:25", substring = true).assertExists()
        assertNull(vm.openGuestBooking.value)
        candidate.performClick()
        compose.waitUntil(6000) { vm.openGuestBooking.value != null }
        val booking = requireNotNull(vm.openGuestBooking.value)
        assertEquals(Screen.Booking, vm.screen.value)
        assertNull(vm.activeBookingId.value)
        assertEquals(84, booking.rideId)
        assertEquals("Ургаза", booking.choices.pickup)
        assertEquals("Акъяр", booking.choices.dropoff)
        assertEquals(2, booking.choices.seats)
        assertEquals("Bearer synthetic-request-feed-driver", auth)
        assertEquals(listOf("GET /bookings/47/replacement-rides", "GET /rides/84"), requests.toList())
    }

    private fun show(language: AppLanguage, dark: Boolean) {
        val generation = ApiClient.queueSessionGeneration()
        vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.ActiveTrip
        vm.activeBookingId.value = 47
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(
                    LocalAppLanguage provides language,
                    replacementRideActions(vm, { manual.set(true) }, { vm.screen.value = it }) {},
                ) {
                    val search = rememberReplacementRideSearch(47, generation) { vm.screen.value == Screen.ActiveTrip }
                    ReplacementRidePanel(search)
                }
            }
        }
    }

    private companion object {
        const val SUPPORT_POST = "POST /bookings/47/replacement-support"
        const val EMPTY_CREATE = """{"state":"ready","seats":2,"items":[],"can_create_support_ticket":true}"""

        val READY = """
            {"state":"ready","seats":2,"items":[{"ride_id":84,
             "from_city":"Ургаза","to_city":"Акъяр","pickup_at":"2090-04-10T07:25:00Z",
             "pickup_stop":"Ургаза","dropoff_stop":"Акъяр"}]}
        """.trimIndent()
    }
}
