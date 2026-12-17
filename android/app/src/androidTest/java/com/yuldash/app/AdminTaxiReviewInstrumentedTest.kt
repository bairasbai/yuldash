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
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicInteger

@RunWith(AndroidJUnit4::class)
class AdminTaxiReviewInstrumentedTest : RequestFeedHttpDeviceTest() {
    private val reads = AtomicInteger()
    private val submitted = CopyOnWriteArrayList<JSONObject>()
    private val approvedReads = AtomicInteger()

    override fun reply(request: RecordedRequest): MockResponse {
        val response = MockResponse().setHeader("Content-Type", "application/json")
        val body = when (request.path?.substringBefore('?')) {
            "/admin/taxi-applications" -> {
                if (request.requestUrl?.queryParameter("status") == "approved") {
                    val revision = approvedReads.incrementAndGet() + 2
                    val classes = if (revision == 3) """["economy","comfort"]""" else """["economy","minivan"]"""
                    application("approved", revision, classes)
                } else {
                    when (reads.incrementAndGet()) {
                        1 -> application("pending", 1, """["economy","comfort"]""")
                        2 -> """[{"id":14,"name":"QA","status":"pending","review_version":"${"2".repeat(64)}","vehicle":null}]"""
                        else -> "[]"
                    }
                }
            }
            "/admin/taxi-applications/14/approve" -> {
                submitted.add(JSONObject(request.body.readUtf8()))
                when (submitted.size) {
                    1 -> {
                        response.setResponseCode(400)
                        """{"detail":{"ru":"Машина не подходит для Бизнеса.","ba":"Машина Бизнесҡа ярамай."}}"""
                    }
                    2 -> {
                        response.setResponseCode(409)
                        "{}"
                    }
                    else -> """{"id":14}"""
                }
            }
            "/admin/taxi-cities" -> "[]"
            else -> """{"items":[]}"""
        }
        return response.setBody(body)
    }

    private fun application(status: String, revision: Int, classes: String) =
        """[{"id":14,"name":"QA","status":"$status","review_version":"${revision.toString().repeat(64)}",
            "class_review_supported":true,"vehicle":{"make":"Lada","model":"Vesta","color":"Белый",
            "year":2024,"seats":6,"ac":true,"sedan":true,"leather":false,"light_salon":false,"classes":$classes}}]"""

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
        fun dialog(text: String) = compose.onNode(hasText(text) and hasAnyAncestor(isDialog()))
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides lang) { AdminTaxiScreen(onBack = {}) }
            }
        }
        val approve = tr("Одобрить", "Раҫлау")
        val confirm = tr("Подтвердить допуск", "Эшкә рөхсәтте раҫларға")
        visible("Lada Vesta")
        visible("Комфорт")
        visible(approve).performClick()
        dialog("Комфорт").assertIsOff()
        dialog("Минивэн").assertIsOff()
        dialog("Бизнес").assertIsOff().performClick()
        dialog(confirm).assertIsNotEnabled()
        val inspection = tr("Очный осмотр пройден", "Машина урында ҡаралды")
        dialog(inspection).performScrollTo().assertIsOff().performClick()
        dialog(confirm).assertIsEnabled().performClick()
        val classError = tr("Машина не подходит для Бизнеса.", "Машина Бизнесҡа ярамай.")
        compose.waitUntil(timeoutMillis = 40000) {
            compose.onAllNodes(hasText(classError) and hasAnyAncestor(isDialog())).fetchSemanticsNodes().isNotEmpty()
        }
        dialog(classError).assertIsDisplayed()
        dialog("Бизнес").assertIsOn().performClick()
        dialog(inspection).assertDoesNotExist()
        dialog(confirm).assertIsEnabled().performClick()
        visible(tr("Заявка изменилась.", "Ғариза үҙгәрҙе."))
        visible(approve).assertIsNotEnabled()
        visible(tr("Обновить список", "Исемлекте яңыртырға")).performClick()
        visible(tr("Нет данных о машине", "Машина тураһында мәғлүмәт юҡ"))
        visible(approve).assertIsEnabled().performClick()
        visible(tr("Заявок нет", "Заявка юҡ"))
        compose.onNode(isDialog()).assertDoesNotExist()

        visible(tr("Одобрены", "Раҫланған")).performClick()
        val edit = tr("Изменить классы", "Кластарҙы үҙгәртергә")
        visible(edit).performClick()
        dialog("Комфорт").assertIsOn().performClick()
        dialog("Минивэн").assertIsOff().performClick()
        dialog(tr("Уточнить данные машины", "Машина мәғлүмәтен аныҡларға")).performScrollTo().performClick()
        dialog(tr("Кузов седан", "Кузовы седан")).performScrollTo().assertIsOn().performClick()
        val year = tr("Год выпуска", "Сығарылған йыл")
        compose.onNode(hasText(year) and hasSetTextAction()).performScrollTo().performTextReplacement("2025")
        val save = tr("Сохранить классы", "Кластарҙы һаҡларға")
        dialog(save).assertIsEnabled().performClick()
        compose.waitUntil(timeoutMillis = 40000) { approvedReads.get() >= 2 }
        visible(tr("Текущие классы: Эконом, Минивэн", "Әлеге кластар: Эконом, Минивэн"))
        compose.onNode(isDialog()).assertDoesNotExist()

        assertEquals(listOf(1, 1, 2, 3).map { it.toString().repeat(64) }, submitted.map { it.getString("review_version") })
        assertEquals("""["business"]""", submitted[0].getJSONArray("confirmed_classes").toString())
        assertTrue(submitted[0].getBoolean("car_premium_verified"))
        assertEquals(0, submitted[1].getJSONArray("confirmed_classes").length())
        assertFalse(submitted[1].has("car_premium_verified"))
        assertFalse(submitted[2].has("confirmed_classes"))
        val approved = submitted[3]
        assertEquals("""["minivan"]""", approved.getJSONArray("confirmed_classes").toString())
        assertEquals(2025, approved.getInt("car_year"))
        assertFalse(approved.has("car_ac"))
        assertFalse(approved.getBoolean("car_sedan"))
        assertFalse(approved.has("car_leather"))
        assertFalse(approved.has("car_light_salon"))
    }
}
