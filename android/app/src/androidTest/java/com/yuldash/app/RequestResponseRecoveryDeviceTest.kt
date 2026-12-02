package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class RequestResponseRecoveryDeviceTest : RequestFeedHttpDeviceTest() {
    private var driver = true
    private var mutationSaved = false
    private var failedRead = false

    override fun reply(request: RecordedRequest): MockResponse {
        return when (request.method to request.path) {
            "GET" to "/responses/mine" -> {
                if (mutationSaved && !failedRead) {
                    failedRead = true
                    response("{}", 503)
                } else response(offer(if (mutationSaved) "accepted" else "offered"))
            }
            "GET" to "/requests/9/responses" -> response(offer(if (mutationSaved) "declined" else "offered"))
            "POST" to "/responses/7/accept", "POST" to "/responses/7/decline" -> {
                mutationSaved = true
                response("{}", 503)
            }
            else -> response("[]")
        }
    }

    private fun offer(status: String): String {
        val active = status == "offered"
        val lastOffer = if (driver) "passenger" else "driver"
        val booking = if (status == "accepted") ",\"accepted_booking_id\":88" else ""
        return """
            [{"id":7,"driver_id":42,"driver_name":"Синтетический водитель",
            "price":450,"current_price":450,"status":"$status","last_offer_by":"$lastOffer",
            "can_accept":$active,"can_counter":$active,"bargain_rounds":1,"offer_version":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "request_from_city":"Уфа","request_to_city":"Баймак"$booking}]
        """.trimIndent()
    }

    private fun response(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    @Test fun driverRefreshRuLight() = driverRefresh(AppLanguage.Ru, false)
    @Test fun driverRefreshRuDark() = driverRefresh(AppLanguage.Ru, true)
    @Test fun driverRefreshBaLight() = driverRefresh(AppLanguage.Ba, false)
    @Test fun driverRefreshBaDark() = driverRefresh(AppLanguage.Ba, true)
    @Test fun passengerDeclineRuLight() = passengerDecline(AppLanguage.Ru, false)
    @Test fun passengerDeclineRuDark() = passengerDecline(AppLanguage.Ru, true)
    @Test fun passengerDeclineBaLight() = passengerDecline(AppLanguage.Ba, false)
    @Test fun passengerDeclineBaDark() = passengerDecline(AppLanguage.Ba, true)

    private fun driverRefresh(language: AppLanguage, dark: Boolean) {
        var bookingId: Int? = null
        val ru = language == AppLanguage.Ru
        val accept = if (ru) "Согласиться на 450 ₽" else "450 һ менән килешеү"
        val retry = if (ru) "Повторить" else "Ҡабатлау"
        val stale = if (ru) "Не удалось обновить — данные прежние" else "Яңырта алманыҡ — мәғлүмәт элекке"
        val open = if (ru) "Открыть бронь" else "Бронде асыу"
        render(language, dark) { DriverResponsesScreen(onBack = {}, onOpenTrip = { bookingId = it }) }

        click(accept)
        waitFor(stale)
        compose.onAllNodesWithText(retry).assertCountEquals(1)
        click(retry)
        click(open)
        compose.runOnIdle { assertEquals(88, bookingId) }
        assertEquals(listOf(
            "GET /responses/mine", "POST /responses/7/accept", "GET /responses/mine", "GET /responses/mine",
        ), requests.filter { it.contains("/responses/") })
    }

    private fun passengerDecline(language: AppLanguage, dark: Boolean) {
        driver = false
        ApiClient.saveRole("passenger")
        val ru = language == AppLanguage.Ru
        val decline = if (ru) "Отказаться" else "Баш тартыу"
        val declined = if (ru) "Торг закрыт: по цене не сошлись" else "Һатыулашыу ябыҡ: хаҡ буйынса килешмәнек"
        render(language, dark) { ResponsesScreen(requestId = 9, onBack = {}, onAccepted = { error("Unexpected booking") }) }

        click(decline)
        waitFor(declined)
        compose.onAllNodesWithText(declined)[0].performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(decline).assertDoesNotExist()
        assertEquals(listOf(
            "GET /requests/9/responses", "POST /responses/7/decline", "GET /requests/9/responses",
        ), requests.filter { it.contains("/responses/") || it == "GET /requests/9/responses" })
    }

    private fun render(language: AppLanguage, dark: Boolean, screen: @androidx.compose.runtime.Composable () -> Unit) {
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    if (mounted.value) screen()
                }
            }
        }
    }

    private fun waitFor(label: String) {
        compose.waitUntil(30_000) {
            compose.onAllNodesWithText(label).fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun click(label: String) {
        waitFor(label)
        compose.onNodeWithText(label).performScrollTo().performClick()
    }
}
