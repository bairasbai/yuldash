package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.isDisplayed
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Test

class NumberedRideStopDeviceTest : RequestFeedHttpDeviceTest() {
    override fun reply(request: RecordedRequest): MockResponse {
        if (request.method != "GET" || request.requestUrl?.encodedPath != "/settlements") {
            return MockResponse().setResponseCode(404)
        }
        return MockResponse().setBody(
            """{"items":[
                {"id":9,"name_ru":"1-е Туркменево","region":"РБ","kind":"village","district":"Баймакский р-н"},
                {"id":10,"name_ru":"2-е Туркменево","region":"РБ","kind":"village","district":"Баймакский р-н"}
            ]}""",
        )
    }

    @Test fun russianLight() = verifiesNumberedStop(AppLanguage.Ru, false)
    @Test fun russianDark() = verifiesNumberedStop(AppLanguage.Ru, true)
    @Test fun bashkirLight() = verifiesNumberedStop(AppLanguage.Ba, false)
    @Test fun bashkirDark() = verifiesNumberedStop(AppLanguage.Ba, true)

    private fun verifiesNumberedStop(language: AppLanguage, dark: Boolean) {
        val input = mutableStateOf("")
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    StopSuggestField(input.value, { input.value = it }, listOf("Сибай", "Кусеево"))
                }
            }
        }
        val field = compose.onNode(hasSetTextAction())
        field.performClick().performTextReplacement("1-е Туркменево")
        val chosen = "1-е Туркменево (Баймакский р-н)"
        compose.waitUntil(10_000) { compose.onNodeWithText(chosen).isDisplayed() }
        compose.onNodeWithText("2-е Туркменево (Баймакский р-н)").assertIsDisplayed()
        compose.onNodeWithText(chosen).performClick()
        compose.runOnIdle { assertEquals(chosen, input.value) }
        val calls = requests.filter { it.startsWith("GET /settlements?") }
        assertEquals(listOf("GET /settlements?q=" + java.net.URLEncoder.encode("Туркменево", "UTF-8") + "&limit=10"), calls)
    }
}
