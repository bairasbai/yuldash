package com.yuldash.app

import android.app.Application
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import java.net.InetAddress
import java.util.concurrent.TimeUnit
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class RideCloseDetourRequestsActionTest {
    @get:Rule val compose = createComposeRule()

    private val server = MockWebServer()
    private val ride = Ride(
        id = "8", from = "А", to = "Б", time = "12:00",
        driverId = 1, driver = "Водитель", car = "", price = 300, seats = 1,
        rating = 0.0, verified = false, boosted = false, canCloseDetourRequests = true,
    )
    private val selectedRide = mutableStateOf<Ride?>(ride)
    private val action = "Закрыть заявки на заезд"
    private val closed = "Новые заявки на заезд закрыты"
    private val failure = "Не получилось закрыть заявки. Повтори."
    private val stamp = "2026-12-09T08:00:00Z"
    private val closePath = "/rides/8/close-detour-requests"
    private val listPath = "/driver/rides?status=all"

    @Before fun setup() {
        ApiClient.resetForTest()
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.init(ApplicationProvider.getApplicationContext<Application>())
        ApiClient.saveToken("fixture.eyJzdWIiOiIxIn0.fixture")
    }

    @After fun cleanup() {
        ApiClient.resetForTest()
        server.shutdown()
    }

    @Test fun timeoutWithSavedClosureReadsBackOnceAndHidesTheAction() {
        server.enqueue(MockResponse().setResponseCode(504))
        server.enqueue(MockResponse().setBody(
            """[{"id":8,"driver_id":1,"can_close_detour_requests":false,"detour_requests_closed_at":"$stamp"}]""",
        ))

        openAndConfirm()
        awaitText(closed)
        compose.onAllNodesWithText(action).assertCountEquals(0)

        compose.runOnIdle { selectedRide.value = null }
        compose.onAllNodesWithText(closed).assertCountEquals(0)
        compose.runOnIdle { selectedRide.value = ride.copy(canCloseDetourRequests = false, detourRequestsClosedAt = stamp) }
        awaitText(closed)
        compose.onAllNodesWithText(action).assertCountEquals(0)
        assertRequests("POST $closePath", "GET $listPath")
    }

    @Test fun timeoutWithoutClosureKeepsAnExplicitRepeatOfTheSameCommand() {
        server.enqueue(MockResponse().setResponseCode(504).setBody(
            """{"detail":{"ru":"$failure","ba":"Ғаризаларҙы ябып булманы. Ҡабатла."}}""",
        ))
        server.enqueue(MockResponse().setBody(
            """[{"id":8,"driver_id":1,"can_close_detour_requests":true,"detour_requests_closed_at":null}]""",
        ))
        server.enqueue(MockResponse().setBody("""{"id":8,"detour_requests_closed_at":"$stamp"}"""))

        openAndConfirm()
        awaitText(failure)
        assertEquals(2, server.requestCount)
        compose.onNodeWithText("Закрыть").performClick()
        awaitText(closed)
        assertRequests("POST $closePath", "GET $listPath", "POST $closePath")
    }

    private fun openAndConfirm() {
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                selectedRide.value?.let { RideCloseDetourRequestsAction(it) }
            }
        }
        compose.onNodeWithText(action).performClick()
        assertEquals(0, server.requestCount)
        compose.onNodeWithText("Закрыть").performClick()
    }

    private fun awaitText(text: String) {
        compose.waitUntil(10_000) { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }
    }

    private fun assertRequests(vararg expected: String) {
        assertEquals(expected.size, server.requestCount)
        assertEquals(expected.toList(), expected.map {
            val request = checkNotNull(server.takeRequest(1, TimeUnit.SECONDS))
            "${request.method} ${request.path}"
        })
    }
}
