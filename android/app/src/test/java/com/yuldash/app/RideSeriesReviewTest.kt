package com.yuldash.app

import android.app.Application
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.parseRideSeriesReview
import com.yuldash.app.ui.theme.YuldashTheme
import java.util.Base64
import java.util.concurrent.CopyOnWriteArrayList
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h1600dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RideSeriesReviewTest {
    @get:Rule val compose = createComposeRule()
    private val requests = CopyOnWriteArrayList<String>()
    private lateinit var server: MockWebServer
    private val mounted = mutableStateOf(true)
    private var edits = 0
    private var cancellations = 0
    @Volatile private var preview = "[$monday,$friday]"

    @Before fun prepare() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Application>())
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.path.orEmpty()
                    requests += "${request.method} $path"
                    return MockResponse().setHeader("Content-Type", "application/json")
                        .setBody(if (path == "/driver/rides/21/series") preview else "{}")
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        val encoder = Base64.getUrlEncoder().withoutPadding()
        val subject = encoder.encodeToString("""{"sub":"7"}""".toByteArray())
        ApiClient.saveToken("e30.$subject.sig")
    }

    @After fun cleanUp() {
        compose.runOnIdle { mounted.value = false }
        ApiClient.logout()
        ApiClient.resetForTest()
        server.shutdown()
    }

    private fun mount(language: AppLanguage, dark: Boolean = false) {
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides language) {
                YuldashTheme(darkTheme = dark) {
                    DriverRideCabinetActions(
                        ride = Ride("21", "Сибай", "Кусеево", "23:40", driver = "Тест", car = "", price = 500,
                            seats = 3, seatsTotal = 3, rating = 5.0, verified = true, boosted = false,
                            termsVersion = 4, departAtIso = "2031-06-02T18:40:00", seatsBooked = 0,
                            seriesManaged = true, hasBookings = false),
                        onComplete = {},
                        onCancel = { cancellations += 1 },
                        onEditPrice = { edits += 1 },
                        onEditStops = {},
                    )
                }
            }
        }
    }

    private fun awaitText(label: String, substring: Boolean = false) = compose.waitUntil(15000) {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        compose.onAllNodesWithText(label, substring = substring).fetchSemanticsNodes().isNotEmpty()
    }

    @Test fun reviewReadsDatesThenOpensOnlyRequestedChange() {
        mount(AppLanguage.Ru)
        compose.onNodeWithText("Изменить рейс серии").performClick()
        awaitText("Есть брони")
        compose.onNodeWithText("02.06.2031, 23:40 · выбранный рейс").assertIsDisplayed()
        compose.onNodeWithText("06.06.2031, 23:40").assertIsDisplayed()
        compose.onNodeWithText("Без броней").assertIsDisplayed()
        assertTrue(compose.onAllNodesWithText("04.06.2031", substring = true).fetchSemanticsNodes().isEmpty())
        assertEquals(0, edits)
        compose.onNodeWithText("Продолжить для этого рейса").performClick()
        assertEquals(1, edits)
        assertEquals(0, cancellations)
        assertEquals(listOf("GET /driver/rides/21/series"), requests.filter { "/driver/rides/" in it })
    }

    @Test fun staleCardShowsMovedLocalDateBeforeCancellationInBashkirDark() {
        preview = "[${monday.replace("18:40", "19:25").replace("\"terms_version\":4", "\"terms_version\":5")},$friday]"
        mount(AppLanguage.Ba, dark = true)
        compose.onNodeWithText("Сәфәрҙе алыу").performClick()
        awaitText("03.06.2031, 00:25", substring = true)
        compose.onNodeWithText("Һайланған сәфәр мәғлүмәттәре үҙгәрҙе. Кабинетты яңырт.").assertIsDisplayed()
        assertTrue(compose.onAllNodesWithText("Ошо сәфәр өсөн дауам итеү").fetchSemanticsNodes().isEmpty())
        assertEquals(0, cancellations)
    }

    @Test fun parserRejectsUnexpectedOwnerDuplicateAndUnknownBookingState() {
        fun parse(rows: String) = parseRideSeriesReview(JSONObject("""{"items":[$rows]}"""), driverId = 7)
        assertEquals(listOf(21, 37), parse("$monday,$friday").map { it.id })
        assertTrue(runCatching { parse(monday.replace("\"driver_id\":7", "\"driver_id\":8")) }.isFailure)
        assertTrue(runCatching { parse("$monday,$monday") }.isFailure)
        assertTrue(runCatching { parse(monday.replace(",\"has_bookings\":false", "")) }.isFailure)
    }

    private companion object {
        const val monday = """{"id":21,"driver_id":7,"status":"active","depart_at":"2031-06-02T18:40:00","terms_version":4,"series_managed":true,"seats_booked":0,"has_bookings":false}"""
        const val friday = """{"id":37,"driver_id":7,"status":"active","depart_at":"2031-06-06T18:40:00","terms_version":1,"series_managed":true,"seats_booked":1,"has_bookings":true}"""
    }
}
