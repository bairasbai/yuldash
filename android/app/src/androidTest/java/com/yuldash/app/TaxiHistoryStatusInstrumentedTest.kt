package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.*
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Test
import org.junit.runner.RunWith
import java.time.Instant

@RunWith(AndroidJUnit4::class)
class TaxiHistoryStatusInstrumentedTest : RequestFeedHttpDeviceTest() {
    override fun reply(request: RecordedRequest): MockResponse {
        if (request.method != "GET" || request.requestUrl?.encodedPath != "/instant/orders/mine")
            return MockResponse().setResponseCode(404)
        val until = Instant.now().plusSeconds(600)
        return MockResponse().setHeader("Content-Type", "application/json").setBody(
            """{"items":[
                {"id":76,"status":"expired","role":"passenger","from_text":"А","to_text":"Б","wait_until":"$until"},
                {"id":75,"status":"expired","role":"passenger","from_text":"Б","to_text":"А","cancel_by":"system","cancel_reason":"stuck_timeout"}
            ]}"""
        )
    }

    @Test fun ruLight() = checkHistory(AppLanguage.Ru, false)
    @Test fun ruDark() = checkHistory(AppLanguage.Ru, true)
    @Test fun baLight() = checkHistory(AppLanguage.Ba, false)
    @Test fun baDark() = checkHistory(AppLanguage.Ba, true)

    private fun checkHistory(language: AppLanguage, dark: Boolean) {
        ApiClient.saveRole("passenger")
        val ru = language == AppLanguage.Ru
        val waiting = if (ru) "Ожидание машины" else "Машина көтөү"
        val ended = if (ru) "Поиск завершён" else "Эҙләү тамамланды"
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides language, LocalNightRide provides dark) {
                YuldashTheme(darkTheme = dark) {
                    MyTaxiTripsScreen(onBack = {}, onOpenReceipt = { error("Unexpected receipt") })
                }
            }
        }
        compose.waitUntil(20000) { compose.onAllNodesWithText(waiting).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(waiting).assertIsDisplayed()
        compose.onNodeWithText(ended).assertIsDisplayed()
        compose.onNodeWithText(if (ru) "Нажми, чтобы открыть чек" else "Чекты асыр өсөн баҫ").assertDoesNotExist()
    }
}
