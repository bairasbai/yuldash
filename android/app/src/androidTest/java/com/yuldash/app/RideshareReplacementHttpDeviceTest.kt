package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.isDisplayed
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.lifecycle.SavedStateHandle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

class RideshareReplacementHttpDeviceTest : RequestFeedHttpDeviceTest() {
    @Volatile private var response = READY
    @Volatile private var httpStatus = 200
    @Volatile private var pending: CountDownLatch? = null
    @Volatile private var auth: String? = null
    private val opened = AtomicReference<OpenGuestBooking?>()
    private val manual = AtomicBoolean()
    private val support = AtomicBoolean()

    override fun releasePending() { pending?.countDown() }

    override fun reply(request: RecordedRequest): MockResponse = when ("${request.method} ${request.path}") {
        "GET /bookings/47/replacement-rides" -> {
            auth = request.getHeader("Authorization")
            pending?.await(15, TimeUnit.SECONDS)
            MockResponse().setResponseCode(httpStatus).setBody(response)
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
        assertEquals(true, support.get())
        assertEquals(2, requests.count { it == "GET /bookings/47/replacement-rides" })
        assertFalse(requests.any { it.startsWith("POST ") })
    }

    @Test fun bashkirLightUnknownPickupOffersManualSearch() {
        response = """{"state":"unknown_pickup","seats":2,"items":[]}"""
        show(AppLanguage.Ba, false)
        val search = compose.onNodeWithText("Үҙең эҙләү")
        compose.waitUntil(6000) { search.isDisplayed() }
        compose.onNodeWithText("Маршрут участкаһын йәки ултырыу ваҡытын асыҡлап булманы.", substring = true).assertExists()
        search.performClick()
        assertEquals(true, manual.get())
        assertNull(opened.get())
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
        assertNull(opened.get())
        assertEquals(1, requests.count { it == "GET /bookings/47/replacement-rides" })
    }

    private fun verifyReady(language: AppLanguage, dark: Boolean) {
        show(language, dark)
        val candidate = compose.onNodeWithTag("replacement-ride-84")
        compose.waitUntil(6000) { candidate.isDisplayed() }
        compose.onNodeWithText("10.04.2090, 12:25", substring = true).assertExists()
        assertNull(opened.get())
        candidate.performClick()
        compose.waitUntil(6000) { opened.get() != null }
        val booking = requireNotNull(opened.get())
        assertEquals(84, booking.rideId)
        assertEquals("Ургаза", booking.choices.pickup)
        assertEquals("Акъяр", booking.choices.dropoff)
        assertEquals(2, booking.choices.seats)
        assertEquals("Bearer synthetic-request-feed-driver", auth)
        assertEquals(listOf("GET /bookings/47/replacement-rides", "GET /rides/84"), requests.toList())
    }

    private fun show(language: AppLanguage, dark: Boolean) {
        val generation = ApiClient.queueSessionGeneration()
        val vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.ActiveTrip
        vm.activeBookingId.value = 47
        val actions = ReplacementRideActions(
            openBooking = { ride, choices, owner ->
                vm.openReplacementBooking(ride, choices, owner) {}
                assertEquals(Screen.Booking, vm.screen.value)
                assertNull(vm.activeBookingId.value)
                opened.set(vm.openGuestBooking.value)
            },
            manualSearch = { manual.set(true) },
            support = { support.set(true) },
        )
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language, LocalReplacementRideActions provides actions) {
                    val search = rememberReplacementRideSearch(47, generation) { vm.screen.value == Screen.ActiveTrip }
                    ReplacementRidePanel(search)
                }
            }
        }
    }

    private companion object {
        val READY = """
            {"state":"ready","seats":2,"items":[{"ride_id":84,
             "from_city":"Ургаза","to_city":"Акъяр","pickup_at":"2090-04-10T07:25:00Z",
             "pickup_stop":"Ургаза","dropoff_stop":"Акъяр"}]}
        """.trimIndent()
    }
}
