package com.yuldash.app

import android.app.Application
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import com.yuldash.app.data.ApiClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class MyTaxiTripsCancellationFeeTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var server: MockWebServer
    @Volatile private var history = "[]"

    @Before fun setup() {
        ApiClient.resetForTest()
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse =
                    if (request.path == "/instant/orders/mine?limit=50") {
                        MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json")
                            .setBody(history)
                    } else {
                        MockResponse().setResponseCode(404).setBody("{}")
                    }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
    }

    @After fun cleanup() {
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    private fun open(language: AppLanguage, orderStatus: String = "cancelled", feeKop: Int? = null) {
        history = """[{"id":71,"role":"passenger","status":"$orderStatus","from_text":"Точка А","to_text":"Точка Б",
            "passenger_price_kop":91200,"cancel_fee_now_kop":12300,"paid":false${feeKop?.let { ",\"cancel_fee_kop\":$it" }.orEmpty()}}]"""
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language) {
                MyTaxiTripsScreen(onBack = {}, onOpenReceipt = { error("A cancelled order is not a ride receipt") })
            }
        }
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodesWithText("Точка А").fetchSemanticsNodes().isNotEmpty()
        }
    }

    @Test fun reopenedPaidCancellationShowsOnlyRecordedFeeRu() {
        open(AppLanguage.Ru, feeKop = 7550)
        compose.onNodeWithText("Отменена").assertIsDisplayed()
        compose.onNodeWithText("Плата за отмену: 75,50 ₽").assertIsDisplayed()
        compose.onNodeWithText("912 ₽").assertDoesNotExist()
        compose.onNodeWithText("123 ₽").assertDoesNotExist()
    }

    @Test fun reopenedPaidCancellationShowsOnlyRecordedFeeBa() {
        open(AppLanguage.Ba, feeKop = 7550)
        compose.onNodeWithText("Кире алынған").assertIsDisplayed()
        compose.onNodeWithText("Кире алыу өсөн түләү: 75,50 ₽").assertIsDisplayed()
        compose.onNodeWithText("123 ₽").assertDoesNotExist()
    }

    @Test fun missingRecordedFeeDoesNotShowPreviewAsCharge() {
        open(AppLanguage.Ru)
        compose.onNodeWithText("Отменена").assertIsDisplayed()
        compose.onNodeWithText("Плата за отмену:", substring = true).assertDoesNotExist()
        compose.onNodeWithText("123 ₽").assertDoesNotExist()
    }

    @Test fun noCarDoesNotUseCancellationFeeFromAnOldProjection() {
        open(AppLanguage.Ba, orderStatus = "expired", feeKop = 7550)
        compose.onNodeWithText("Машина табылманы").assertIsDisplayed()
        compose.onNodeWithText("Кире алыу өсөн түләү:", substring = true).assertDoesNotExist()
    }
}
