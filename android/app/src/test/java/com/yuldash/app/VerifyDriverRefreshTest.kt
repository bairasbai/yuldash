package com.yuldash.app

import android.app.Application
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollToIndex
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeDown
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class VerifyDriverRefreshTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private lateinit var server: MockWebServer
    private val statusReads = AtomicInteger()
    private val submitText = "Отправить на проверку"

    @Before
    fun setup() {
        ApiClient.resetForTest()
        server = MockWebServer().apply { start() }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.init(ApplicationProvider.getApplicationContext<Application>())
        ApiClient.saveToken("local-verify-driver-refresh")
    }

    @After
    fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        ApiClient.resetForTest()
        server.shutdown()
    }

    @Test
    fun refreshClearsPhotosRevokedOnAnotherDevice() {
        mount(firstStatus = "verified", refreshStatus = "none")
        waitForText("Профиль подтверждён")
        scrollToSubmit()
        compose.onNodeWithText(submitText).assertIsEnabled()
        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(0)

        repeat(5) {
            if (statusReads.get() < 2) {
                compose.onNode(hasScrollToIndexAction()).performTouchInput {
                    swipeDown(startY = top + 5f, endY = bottom - 5f, durationMillis = 800)
                }
                runCatching { compose.waitUntil(1500) { statusReads.get() >= 2 } }
            }
        }

        waitForText("Проверка не пройдена")
        scrollToSubmit()
        compose.onNodeWithText(submitText).assertIsNotEnabled()
    }

    @Test
    fun rejectionRequiresReplacingAtLeastOnePhotoBeforeResubmitting() {
        mount(firstStatus = "rejected", refreshStatus = "rejected")
        waitForText("Отклонено")
        scrollToSubmit()
        compose.onNodeWithText(submitText).assertIsNotEnabled()
    }

    private fun mount(firstStatus: String, refreshStatus: String) {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (request.method != "GET" || request.path != "/driver/status") {
                    return MockResponse().setResponseCode(404).setBody("{}")
                }
                val status = if (statusReads.incrementAndGet() == 1) firstStatus else refreshStatus
                val response = JSONObject()
                    .put("docs_status", status)
                    .put("verified", status == "verified")
                    .put("online", false)
                    .put("car_make", "Lada")
                    .put("car_model", "Vesta")
                    .put("car_color", "Белый")
                    .put("car_plate", "А100ВС102")
                    .put("seats", 4)
                    .put("license_url", if (status == "none") "" else "/qa/license.jpg")
                    .put("car_photo_url", if (status == "none") "" else "/qa/car.jpg")
                return MockResponse().setBody(response.toString())
            }
        }
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                VerifyDriverScreen(onBack = {}, onSelectTab = {})
            }
        }
    }

    private fun waitForText(text: String) {
        compose.waitUntil(10000) { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }
    }

    private fun scrollToSubmit() {
        compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText(submitText))
    }
}
