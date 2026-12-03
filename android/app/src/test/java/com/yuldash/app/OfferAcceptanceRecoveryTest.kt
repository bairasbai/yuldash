package com.yuldash.app

import android.app.Application
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast
import java.net.InetAddress
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

/** Real Compose and HTTP. The stand models the booking write, not the backend's database. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h1400dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class OfferAcceptanceRecoveryTest {
    @get:Rule val compose = createComposeRule()
    private enum class Page { Passenger, Driver, Closed }
    private val page = mutableStateOf(Page.Passenger)
    private val opened = mutableListOf<Int>()
    private val posts = AtomicInteger()
    private val actorReads = AtomicInteger()
    private val booked = AtomicBoolean()
    private val server = MockWebServer()

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Application>())
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        ApiClient.testBaseUrl = "http://127.0.0.1:${server.port}"
        ShadowToast.reset()
    }

    @After fun cleanup() {
        compose.runOnIdle { page.value = Page.Closed }
        compose.waitForIdle()
        ApiClient.resetForTest()
        server.shutdown()
    }

    private fun offerList(actor: Page, viewer: Page): MockResponse {
        val offer = JSONObject().put("id", 17).put("driver_name", "Ильдар")
            .put("price", if (actor == Page.Driver) 500 else 450)
            .put("status", if (booked.get()) "accepted" else "offered")
            .put("current_price", 450)
            .put("bargain_rounds", if (actor == Page.Driver) 1 else 0)
            .put("last_offer_by", if (actor == Page.Driver) "passenger" else "driver")
            .put("can_accept", actor == viewer && !booked.get())
            .put("offer_version", "a".repeat(32))
        if (actor == viewer) actorReads.incrementAndGet()
        if (booked.get()) offer.put("accepted_booking_id", 42)
        return MockResponse().setBody(JSONObject().put("items", JSONArray().put(offer)).toString())
    }

    private fun login(role: Page) {
        val name = if (role == Page.Driver) "driver" else "passenger"
        ApiClient.saveToken("qa-$name")
        ApiClient.saveRole(name)
    }

    private fun show(language: AppLanguage, actor: Page, commitBeforeDisconnect: Boolean) {
        login(actor)
        page.value = actor
        val actorBearer = if (actor == Page.Driver) "Bearer qa-driver" else "Bearer qa-passenger"
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val auth = request.getHeader("Authorization")
                return when ("${request.method} ${request.path}") {
                    "GET /requests/9/responses" -> {
                        if (auth != "Bearer qa-passenger") return MockResponse().setResponseCode(403)
                        offerList(actor, Page.Passenger)
                    }
                    "GET /responses/mine" -> {
                        if (auth == "Bearer qa-driver") offerList(actor, Page.Driver) else MockResponse().setResponseCode(403)
                    }
                    "POST /responses/17/accept" -> {
                        if (JSONObject(request.body.readUtf8()).optString("offer_version") != "a".repeat(32)) {
                            return MockResponse().setResponseCode(409)
                        }
                        val attempt = posts.incrementAndGet()
                        if (auth != actorBearer) return MockResponse().setResponseCode(403)
                        if (attempt == 1) {
                            if (commitBeforeDisconnect) booked.set(true)
                            MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                        } else if (booked.compareAndSet(false, true)) {
                            MockResponse().setBody("""{"booking_id":42}""")
                        } else {
                            MockResponse().setResponseCode(409)
                        }
                    }
                    else -> MockResponse().setResponseCode(404)
                }
            }
        }
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language) {
                when (page.value) {
                    Page.Passenger -> ResponsesScreen(9, {}, { opened.add(it) })
                    Page.Driver -> DriverResponsesScreen({}, { opened.add(it) })
                    Page.Closed -> Unit
                }
            }
        }
    }

    private fun await(condition: () -> Boolean) {
        compose.waitUntil(15_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            Snapshot.sendApplyNotifications()
            condition()
        }
    }

    private fun awaitAction(label: String) {
        await { compose.onAllNodes(hasText(label) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(label).performScrollTo().assertIsEnabled()
    }

    private fun remount(next: Page) {
        val previous = page.value
        compose.runOnIdle { page.value = Page.Closed }
        compose.waitForIdle()
        compose.runOnIdle {
            if (previous != next) login(next)
            page.value = next
        }
    }

    @Test fun passengerRetriesAnUnwrittenOfferAfterReopening() =
        verifyManualRetry(Page.Passenger, "Поехать с ним")

    @Test fun driverRetriesAnUnwrittenCounterofferAfterReopening() =
        verifyManualRetry(Page.Driver, "Согласиться на 450 ₽")

    private fun verifyManualRetry(actor: Page, accept: String) {
        show(AppLanguage.Ru, actor, commitBeforeDisconnect = false)
        awaitAction(accept)
        compose.onNodeWithText(accept).performClick()
        await { actorReads.get() >= 2 }
        awaitAction(accept)
        assertNotNull(ShadowToast.getTextOfLatestToast())
        remount(actor)
        await { actorReads.get() >= 3 }
        awaitAction(accept)
        assertEquals(false, booked.get())
        assertEquals(1, posts.get())
        assertEquals(emptyList<Int>(), opened)

        compose.onNodeWithText(accept).performClick()
        await { opened == listOf(42) }
        assertEquals(true, booked.get())
        assertEquals(2, posts.get())
    }

    @Test fun bothRolesRecoverAfterPassengerAcceptReplyIsLost() =
        verifySavedBooking(Page.Passenger, Page.Driver, "Уның менән барырға")

    @Test fun bothRolesRecoverAfterDriverCounterofferAcceptReplyIsLost() =
        verifySavedBooking(Page.Driver, Page.Passenger, "450 һ менән килешеү")

    private fun verifySavedBooking(actor: Page, other: Page, accept: String) {
        show(AppLanguage.Ba, actor, commitBeforeDisconnect = true)
        awaitAction(accept)
        compose.onNodeWithText(accept).performClick()
        awaitAction("Бронде асыу")
        assertNull("A confirmed booking must not show a failure", ShadowToast.getTextOfLatestToast())
        assertEquals(emptyList<Int>(), opened)
        remount(actor)
        await { actorReads.get() >= 3 }
        awaitAction("Бронде асыу")
        compose.onNodeWithText("Бронде асыу").performClick()
        await { opened == listOf(42) }

        remount(other)
        awaitAction("Бронде асыу")
        compose.onNodeWithText("Бронде асыу").performClick()
        await { opened == listOf(42, 42) }
        assertEquals(1, posts.get())
    }
}
