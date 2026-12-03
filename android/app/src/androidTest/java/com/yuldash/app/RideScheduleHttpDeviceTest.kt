package com.yuldash.app

import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.parseBookingDetailsDto
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test
import java.util.concurrent.atomic.AtomicBoolean

class RideScheduleHttpDeviceTest : RequestFeedHttpDeviceTest() {
    @Volatile private var answer: JSONObject? = null

    override fun reply(request: RecordedRequest): MockResponse {
        if (request.method != "POST" || request.path != "/bookings/47/reschedule-answer") {
            return MockResponse().setResponseCode(404)
        }
        val body = JSONObject(request.body.readUtf8())
        answer = body
        return MockResponse().setBody(
            if (body.getBoolean("accept")) """{"state":"accepted","booking_status":"confirmed"}"""
            else """{"state":"declined","booking_status":"cancelled"}""",
        )
    }

    @Test fun russianLightAccepts() = verify(AppLanguage.Ru, false, true)
    @Test fun russianDarkDeclines() = verify(AppLanguage.Ru, true, false)
    @Test fun bashkirLightDeclines() = verify(AppLanguage.Ba, false, false)
    @Test fun bashkirDarkAccepts() = verify(AppLanguage.Ba, true, true)

    private fun verify(language: AppLanguage, dark: Boolean, accept: Boolean) {
        val isRussian = language == AppLanguage.Ru
        val finished = AtomicBoolean()
        val details = parseBookingDetailsDto(JSONObject("""
            {"booking_id":47,"ride_id":84,"role":"passenger","status":"confirmed",
             "schedule_offer":{"version":7,"agreed_depart_at":"2030-04-10T07:00:00",
               "new_depart_at":"2030-04-10T08:00:00","new_pickup_at":"2030-04-10T08:25:00"}}
        """.trimIndent()))
        val generation = ApiClient.queueSessionGeneration()
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    LazyColumn {
                        passengerScheduleItem(details, generation, { ApiClient.isCurrentSession(generation) }) { finished.set(true) }
                    }
                }
            }
        }
        compose.onNodeWithText(if (isRussian) "Водитель перенёс выезд" else "Йөрөтөүсе сығыу ваҡытын үҙгәртте").assertExists()
        val label = if (accept) {
            if (isRussian) "Согласен" else "Ризамын"
        } else {
            if (isRussian) "Отменить бесплатно" else "Бушлай кире алыу"
        }
        compose.onNodeWithText(label).performClick()
        compose.waitUntil(5000) { finished.get() }
        assertEquals(7, answer?.getInt("version"))
        assertEquals(accept, answer?.getBoolean("accept"))
        assertEquals(1, requests.count { it == "POST /bookings/47/reschedule-answer" })
    }
}
