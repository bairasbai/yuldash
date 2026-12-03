package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.isDisplayed
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.yuldash.app.data.parseNoShowTerms
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test

class ControlCallHttpDeviceTest : RequestFeedHttpDeviceTest() {
    @Volatile private var confirmedEpoch: Int? = null
    @Volatile private var dialed: String? = null

    override fun reply(request: RecordedRequest): MockResponse = when ("${request.method} ${request.path}") {
        "GET /bookings/47/details" -> MockResponse().setBody("""
            {"booking_id":47,"ride_id":84,"role":"driver","status":"confirmed",
             "passenger_phone":"+7 (999) 000-11-22","contact_unlocked":true}
        """.trimIndent())
        "POST /bookings/47/control-call" -> {
            confirmedEpoch = JSONObject(request.body.readUtf8()).getInt("epoch")
            MockResponse().setBody("""
                {"control_call_started":true,"no_show_wait_sec":600,"no_show_at":"2090-04-10T07:10:00"}
            """.trimIndent())
        }
        else -> MockResponse().setResponseCode(404)
    }

    @Test fun russianLight() = verify(AppLanguage.Ru, false)
    @Test fun russianDark() = verify(AppLanguage.Ru, true)
    @Test fun bashkirLight() = verify(AppLanguage.Ba, false)
    @Test fun bashkirDark() = verify(AppLanguage.Ba, true)

    private fun verify(lang: AppLanguage, dark: Boolean) {
        val ru = lang == AppLanguage.Ru
        val initial = parseNoShowTerms(JSONObject("""
            {"control_call_required":true,"control_call_epoch":3,"control_call_wait_sec":0}
        """.trimIndent()))
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides lang) {
                    var terms by remember { mutableStateOf(initial) }
                    val call = requireNotNull(terms.controlCall)
                    if (call.started) {
                        NoShowButton(47, send = { error("No-show must be disabled") }, onSent = {}, onBoarded = {},
                            locked = !rememberControlCallOpen(call.eligibleAtElapsedMs))
                    } else {
                        ControlCallAction(47, terms, false, { terms = it }, launchDialer = { dialed = it; true })
                    }
                }
            }
        }
        compose.onNodeWithTag("rideshareConfirmControlCall").assertDoesNotExist()
        compose.onNodeWithText(if (ru) "Контрольный звонок" else "Тикшереү шылтыратыуы").performClick()
        compose.waitUntil(6000) { dialed != null }
        assertEquals("+79990001122", dialed)
        assertEquals(0, requests.count { it == "POST /bookings/47/control-call" })
        compose.onNodeWithText(if (ru) "Подтвердить попытку звонка" else "Шылтыратырға тырышыуҙы раҫлау").performClick()
        compose.waitUntil(6000) { confirmedEpoch != null }
        assertEquals(3, confirmedEpoch)
        assertEquals(1, requests.count { it == "POST /bookings/47/control-call" })
        compose.waitUntil(6000) { compose.onNodeWithText(if (ru) "Не пришёл" else "Килмәне").isDisplayed() }
        compose.onNodeWithText(if (ru) "Не пришёл" else "Килмәне").assertIsNotEnabled()
    }
}
