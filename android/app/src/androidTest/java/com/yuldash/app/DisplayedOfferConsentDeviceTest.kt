package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CopyOnWriteArrayList

@RunWith(AndroidJUnit4::class)
class DisplayedOfferConsentDeviceTest : RequestFeedHttpDeviceTest() {
    private val versions = listOf("a".repeat(32), "b".repeat(32))
    private val posted = CopyOnWriteArrayList<String>()
    private var driver = false

    override fun reply(request: RecordedRequest): MockResponse {
        return when (request.method to request.path) {
            "GET" to "/requests/9/responses", "GET" to "/responses/mine" -> {
                val fresh = posted.isNotEmpty()
                val price = if (fresh) 500 else 450
                val version = versions[if (fresh) 1 else 0]
                val proposer = if (driver) "passenger" else "driver"
                json("""[{"id":7,"request_id":9,"status":"offered","driver_id":42,"driver_name":"Тест",
                    "price":450,"current_price":$price,"last_offer_by":"$proposer",
                    "can_accept":true,"can_counter":true,"bargain_rounds":1,"offer_version":"$version",
                    "request_from_city":"Уфа","request_to_city":"Баймак"}]""")
            }
            "POST" to "/responses/7/accept" -> {
                posted += JSONObject(request.body.readUtf8()).getString("offer_version")
                if (posted.size == 1) json("""{"detail":{"code":"response_terms_changed","ru":"Условия изменились",
                    "ba":"Шарттар үҙгәрҙе"}}""", 409) else json("""{"booking_id":88}""")
            }
            else -> json("[]")
        }
    }

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    @Test fun passengerRuLight() = verify(false, AppLanguage.Ru, false)
    @Test fun passengerRuDark() = verify(false, AppLanguage.Ru, true)
    @Test fun passengerBaLight() = verify(false, AppLanguage.Ba, false)
    @Test fun passengerBaDark() = verify(false, AppLanguage.Ba, true)
    @Test fun driverRuLight() = verify(true, AppLanguage.Ru, false)
    @Test fun driverRuDark() = verify(true, AppLanguage.Ru, true)
    @Test fun driverBaLight() = verify(true, AppLanguage.Ba, false)
    @Test fun driverBaDark() = verify(true, AppLanguage.Ba, true)

    private fun verify(isDriver: Boolean, language: AppLanguage, dark: Boolean) {
        driver = isDriver
        if (!driver) ApiClient.saveRole("passenger")
        val ru = language == AppLanguage.Ru
        val open = if (ru) "Поехать с ним" else "Уның менән барырға"
        var bookingId: Int? = null
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    if (mounted.value) {
                        if (driver) DriverResponsesScreen(onBack = {}, onOpenTrip = { bookingId = it })
                        else ResponsesScreen(9, onBack = {}, onAccepted = { bookingId = it })
                    }
                }
            }
        }

        fun action(price: Int) = if (!driver) open else {
            if (ru) "Согласиться на $price ₽" else "$price һ менән килешеү"
        }
        fun waitFor(label: String) = compose.waitUntil(30_000) {
            compose.onAllNodesWithText(label).fetchSemanticsNodes().isNotEmpty()
        }

        waitFor(action(450))
        compose.onNodeWithText(action(450)).performScrollTo().performClick()
        waitFor(if (driver) action(500) else "500 ₽")
        compose.runOnIdle { assertEquals(null, bookingId) }
        assertEquals(listOf(versions[0]), posted.toList())

        compose.onNodeWithText(action(500)).performScrollTo().performClick()
        compose.waitUntil(30_000) { bookingId == 88 }
        assertEquals(versions, posted.toList())
    }
}
