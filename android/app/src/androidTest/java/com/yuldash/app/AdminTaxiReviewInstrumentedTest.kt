package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.*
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
import java.util.concurrent.atomic.AtomicInteger

@RunWith(AndroidJUnit4::class)
class AdminTaxiReviewInstrumentedTest : RequestFeedHttpDeviceTest() {
    private val reads = AtomicInteger()
    private val submitted = CopyOnWriteArrayList<String>()

    override fun reply(request: RecordedRequest): MockResponse {
        val response = MockResponse().setHeader("Content-Type", "application/json")
        val body = when (request.path?.substringBefore('?')) {
            "/admin/taxi-applications" -> {
                val revision = reads.incrementAndGet()
                val version = revision.toString().repeat(64)
                when (revision) {
                    1 -> """[{"id":14,"name":"QA","status":"pending","review_version":"$version","vehicle":{
                        "make":"Lada","model":"Vesta","color":"Белый","year":2024,"seats":4,
                        "ac":true,"sedan":true,"leather":false,"light_salon":false,
                        "classes":["economy","comfort"]}}]"""
                    2 -> """[{"id":14,"name":"QA","status":"pending","review_version":"$version","vehicle":null}]"""
                    else -> "[]"
                }
            }
            "/admin/taxi-applications/14/approve" -> {
                submitted.add(JSONObject(request.body.readUtf8()).optString("review_version"))
                if (submitted.size == 1) response.setResponseCode(409)
                """{"id":14}"""
            }
            "/admin/taxi-cities" -> "[]"
            else -> """{"items":[]}"""
        }
        return response.setBody(body)
    }

    @Test fun russianLight() = exercise(AppLanguage.Ru, false)
    @Test fun russianDark() = exercise(AppLanguage.Ru, true)
    @Test fun bashkirLight() = exercise(AppLanguage.Ba, false)
    @Test fun bashkirDark() = exercise(AppLanguage.Ba, true)

    private fun exercise(lang: AppLanguage, dark: Boolean) {
        ApiClient.saveRole("admin")
        fun tr(ru: String, ba: String) = if (lang == AppLanguage.Ru) ru else ba
        fun visible(text: String): SemanticsNodeInteraction {
            compose.waitUntil(timeoutMillis = 40000) {
                compose.onAllNodesWithText(text, substring = true).fetchSemanticsNodes().isNotEmpty()
            }
            return compose.onNodeWithText(text, substring = true).performScrollTo().assertIsDisplayed()
        }
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides lang) { AdminTaxiScreen(onBack = {}) }
            }
        }
        val approve = tr("Одобрить", "Раҫлау")
        visible("Lada Vesta")
        visible("Комфорт")
        visible(approve).performClick()
        visible(tr("Заявка изменилась.", "Ғариза үҙгәрҙе."))
        visible(approve).assertIsNotEnabled()
        visible(tr("Обновить список", "Исемлекте яңыртырға")).performClick()
        visible(tr("Нет данных о машине", "Машина тураһында мәғлүмәт юҡ"))
        visible(approve).assertIsEnabled().performClick()
        visible(tr("Заявок нет", "Заявка юҡ"))
        assertEquals(listOf("1".repeat(64), "2".repeat(64)), submitted.toList())
    }
}
