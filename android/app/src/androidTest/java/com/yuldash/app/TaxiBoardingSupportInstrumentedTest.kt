package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.toIncidentDto
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.InetAddress
import java.util.concurrent.TimeUnit

/** Реальное окно Android и локальный HTTP, без подмены полей, кнопок или запроса. */
@RunWith(AndroidJUnit4::class)
class TaxiBoardingSupportInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val server = MockWebServer()
    private val mounted = mutableStateOf(true)

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(compose.activity.applicationContext)
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        ApiClient.testBaseUrl = "http://127.0.0.1:${server.port}"
        ApiClient.testTimeoutMs = 3000
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        ApiClient.resetForTest()
        ApiClient.testBaseUrl = null
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    @Test fun supportMustExplainRestoreAndSendsNoSanctions() =
        verifyDecision(false, "Вернуть заказ на подачу", "taxi_boarding_restore")

    @Test fun supportCanCloseWithoutTelemetryWithReasonAndNoSanctions() =
        verifyDecision(null, "Закрыть как несостоявшуюся", "taxi_boarding_no_trip")

    @Test fun supportCannotRestoreAfterMovement() {
        adminDialog(motion = true)
        compose.onNodeWithText("После посадки обнаружено движение").assertExists()
        compose.onNodeWithText("Вернуть заказ на подачу").assertDoesNotExist()
        compose.onNodeWithText("Оставить поездку в пути").performScrollTo().assertIsEnabled()
        compose.onNodeWithText("Закрыть как несостоявшуюся").performScrollTo().assertIsEnabled()
        compose.onNodeWithText("Сохранить решение").assertIsNotEnabled()
        assertEquals(0, server.requestCount)
    }

    private fun adminDialog(motion: Boolean?) {
        val inc = JSONObject().put("id", 92).put("type", "taxi_boarding_dispute").put("status", "under_review")
            .put("taxi_boarding_revision", 1).put("taxi_boarding_motion_detected", motion).toIncidentDto()
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                YuldashTheme {
                    if (mounted.value) {
                        ResolveIncidentDialog(inc, ApiClient.queueSessionGeneration(), {}, { mounted.value = false })
                    }
                }
            }
        }
    }

    private fun verifyDecision(motion: Boolean?, option: String, resolution: String) {
        server.enqueue(MockResponse().setBody("""{"id":92,"status":"resolved","resolution":"$resolution"}"""))
        adminDialog(motion)
        compose.onNodeWithText(option).performScrollTo().performClick()
        compose.onNodeWithText("Сохранить решение").assertIsNotEnabled()
        compose.onNode(hasSetTextAction()).performScrollTo().performTextInput("Ошибочная отметка")
        compose.onNodeWithText("Сохранить решение").assertIsEnabled().performClick()
        compose.waitUntil(15000) { !mounted.value }
        val post = requireNotNull(server.takeRequest(3, TimeUnit.SECONDS))
        assertEquals("/admin/incidents/92/resolve", post.path)
        val body = JSONObject(post.body.readUtf8())
        assertEquals(resolution, body.getString("resolution"))
        assertEquals("Ошибочная отметка", body.getString("note"))
        assertEquals("none", body.getString("fault"))
        assertEquals(1, body.getInt("expected_boarding_revision"))
        assertFalse(body.getBoolean("strike"))
        assertEquals(0, body.getInt("compensation_kop"))
    }
}
