package com.yuldash.app

import android.util.Base64
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDisplayed
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performScrollToIndex
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextReplacement
import androidx.test.platform.app.InstrumentationRegistry
import coil.ImageLoader
import coil.compose.LocalImageLoader
import com.yuldash.app.ui.theme.YuldashTheme
import java.io.IOException
import java.util.concurrent.CopyOnWriteArrayList
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import okio.Buffer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

class DriverDisruptionIncidentDeviceTest : RequestFeedHttpDeviceTest() {
    private val decisions = CopyOnWriteArrayList<JSONObject>()
    @Volatile private var revision = 7
    @Volatile private var conflictFirst = false
    @Volatile private var driverStatus = "awaiting_response"
    @Volatile private var appealStatus = ""
    @Volatile private var statement = ""
    @Volatile private var appeal = ""
    @Volatile private var savedResolution = ""
    @Volatile private var evidenceServed = false
    private lateinit var evidenceLoader: ImageLoader

    @After fun closeEvidenceLoader() {
        if (::evidenceLoader.isInitialized) evidenceLoader.shutdown()
    }

    override fun reply(request: RecordedRequest): MockResponse = when ("${request.method} ${request.path}") {
        "GET /admin/incidents?status=under_review" -> json(
            if (driverStatus == "resolved") "[]" else "[${incident("under_review", photo = true)}]",
        )
        "GET /secure/evidence/qa-moderation.jpg" -> {
            if (request.getHeader("Authorization") == "Bearer synthetic-request-feed-driver") {
                val png = Base64.decode("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEElEQVR4nGNQmxkKRAwQCgAdggRR5eANFAAAAABJRU5ErkJggg==", Base64.DEFAULT)
                evidenceServed = true
                MockResponse().setHeader("Content-Type", "image/png").setBody(Buffer().write(png))
            } else MockResponse().setResponseCode(401)
        }
        "POST /admin/incidents/72/resolve" -> {
            decisions += JSONObject(request.body.readUtf8())
            if (conflictFirst && revision == 7) {
                revision = 8
                json("""{"detail":{"ru":"Материалы изменились.","ba":"Материалы изменились."}}""", 409)
            } else {
                savedResolution = decisions.last().getString("resolution")
                driverStatus = "resolved"
                json(incident(driverStatus))
            }
        }
        "GET /incidents/72" -> json(incident(driverStatus))
        "POST /incidents/72/respond" -> {
            statement = JSONObject(request.body.readUtf8()).getString("statement")
            driverStatus = "under_review"
            json(incident(driverStatus))
        }
        "POST /incidents/72/appeal" -> {
            appeal = JSONObject(request.body.readUtf8()).getString("text")
            appealStatus = "requested"
            driverStatus = "appealed"
            json(incident(driverStatus))
        }
        else -> MockResponse().setResponseCode(404)
    }

    @Test fun moderatorRussianLightRefreshesConflictAndDismisses() = moderate(AppLanguage.Ru, false)
    @Test fun moderatorBashkirDarkConfirms() = moderate(AppLanguage.Ba, true)
    @Test fun driverRussianDarkExplainsAndAppeals() = explainAndAppeal(AppLanguage.Ru, true)
    @Test fun driverBashkirLightExplainsAndAppeals() = explainAndAppeal(AppLanguage.Ba, false)

    private fun moderate(lang: AppLanguage, dark: Boolean) {
        val ru = lang == AppLanguage.Ru
        conflictFirst = ru
        val approve = if (ru) "Принять решение" else "Ҡарар ҡабул итеү"
        val save = if (ru) "Сохранить решение" else "Ҡарарҙы һаҡлау"
        val confirmed = if (ru) "Срыв подтверждён" else "Һуңлап кире алыу раҫланды"
        val dismissed = if (ru) "Срыв не засчитан" else "Һуңлап кире алыу иҫәпкә алынманы"
        val noteLabel = if (ru) "Объяснение для водителя" else "Йөрөтөүсе өсөн аңлатма"
        val loopbackClient = OkHttpClient.Builder().addInterceptor { chain ->
            val request = chain.request()
            if (request.url.host != "127.0.0.1") throw IOException("Fixture requires a loopback image URL")
            chain.proceed(request)
        }.build()
        // Coil normally uses only its cache in airplane mode. The fixture serves the photo on loopback.
        evidenceLoader = ImageLoader.Builder(InstrumentationRegistry.getInstrumentation().targetContext)
            .networkObserverEnabled(false)
            .okHttpClient(loopbackClient)
            .build()
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides lang, LocalImageLoader provides evidenceLoader) {
                    AdminIncidentsScreen(onBack = {})
                }
            }
        }
        val source = if (ru) "Случай зарегистрировал Юлдаш" else "Осраҡты Юлдаш теркәгән"
        waitForText(source)
        compose.onNodeWithText(if (ru) "Плановая посадка · " else "План буйынса ултырыу · ", substring = true).assertExists()
        compose.onNodeWithText("Удалённый аккаунт", substring = true).assertDoesNotExist()
        val openPhoto = if (ru) "Открыть фото" else "Фотоны асыу"
        compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText(openPhoto))
        compose.onNodeWithText(openPhoto).performClick()
        val closePhoto = if (ru) "Закрыть фото" else "Фотоны ябыу"
        compose.waitUntil(6000) { evidenceServed }
        compose.onNodeWithContentDescription(closePhoto).assertExists().performClick()
        compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText(approve))
        compose.onNodeWithText(approve).performClick()
        compose.onNodeWithText(confirmed).assertExists()
        compose.onNodeWithText(dismissed).assertExists()
        compose.onNodeWithText(if (ru) "Страйк" else "Аккаунт паузаһы").assertDoesNotExist()
        compose.onNodeWithText(if (ru) "Кто виноват" else "Кем ғәйепле").assertDoesNotExist()
        compose.onNodeWithText(confirmed).performScrollTo().performClick()
        val note = compose.onNode(hasSetTextAction() and hasText(noteLabel))
        compose.onNodeWithText(save).assertIsNotEnabled()
        note.performScrollTo().performTextReplacement(NOTE)
        compose.onNodeWithText(save).performClick()

        if (conflictFirst) {
            waitForText("Обновить разбор")
            compose.onNodeWithText("Материалы изменились.").assertExists()
            compose.onNodeWithText(save).assertDoesNotExist()
            compose.onNodeWithText("Обновить разбор").performClick()
            compose.waitUntil(6000) { requests.count { it == "GET /admin/incidents?status=under_review" } >= 2 }
            waitForText(source)
            compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText(approve))
            compose.onNodeWithText(approve).performClick()
            compose.onNodeWithText(dismissed).performScrollTo().performClick()
            note.performScrollTo().performTextReplacement(NOTE)
            compose.onNodeWithText(save).performClick()
        }

        val expected = if (conflictFirst) 2 else 1
        compose.waitUntil(6000) { decisions.size == expected }
        checkDecision(decisions.first(), 7, "late_disruption_confirmed", "respondent")
        if (conflictFirst) checkDecision(decisions.last(), 8, "dismissed", "none")
    }

    private fun explainAndAppeal(lang: AppLanguage, dark: Boolean) {
        val ru = lang == AppLanguage.Ru
        val openVersion = mutableIntStateOf(0)
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides lang) {
                    key(openVersion.intValue) { IncidentDetailScreen(72, onBack = {}) }
                }
            }
        }
        waitForText(if (ru) "Поздняя отмена водителем" else "Йөрөтөүсе һуңлап кире алған")
        val source = if (ru) "Случай зарегистрировал Юлдаш" else "Осраҡты Юлдаш теркәгән"
        compose.onNodeWithText(source, substring = true).assertExists()
        compose.onNodeWithText("Удалённый аккаунт", substring = true).assertDoesNotExist()
        val feed = compose.onNode(hasScrollToIndexAction())
        val statementLabel = if (ru) "Как было на самом деле" else "Ысынында нисек булды"
        feed.performScrollToNode(hasText(statementLabel))
        compose.onNode(hasSetTextAction() and hasText(statementLabel)).performTextReplacement(STATEMENT)
        val submit = if (ru) "Отправить объяснение" else "Аңлатманы ебәреү"
        feed.performScrollToNode(hasText(submit))
        compose.onNodeWithText(submit).performClick()
        feed.performScrollToIndex(0)
        waitForText(if (ru) "На разборе" else "Ҡарала")
        assertEquals(STATEMENT, statement)

        compose.runOnIdle {
            driverStatus = "resolved"
            openVersion.intValue++
        }
        waitForText(if (ru) "Срыв подтверждён" else "Һуңлап кире алыу раҫланды")
        val openAppeal = if (ru) "Подать апелляцию" else "Ялыу бирергә"
        feed.performScrollToNode(hasText(openAppeal))
        compose.onNodeWithText(openAppeal).performClick()
        compose.onNode(hasSetTextAction()).performTextReplacement(APPEAL)
        compose.onNodeWithText(if (ru) "Подать" else "Бирергә").performClick()
        feed.performScrollToIndex(0)
        waitForText(if (ru) "Подана апелляция" else "Ялыу бирелгән")
        assertEquals(APPEAL, appeal)
        val pending = if (ru) "Апелляция подана — ждём разбора человеком." else "Ялыу бирелде — кешенең ҡарауын көтәбеҙ."
        feed.performScrollToNode(hasText(pending))
        compose.onNodeWithText(pending).assertExists()

        compose.runOnIdle {
            appealStatus = "overturned"
            driverStatus = "resolved"
            openVersion.intValue++
        }
        waitForText(if (ru) "Срыв не засчитан" else "Һуңлап кире алыу иҫәпкә алынманы")
        val changed = if (ru) "Решение изменено по апелляции" else "Ялыу буйынса ҡарар үҙгәртелде"
        feed.performScrollToNode(hasText(changed))
        compose.onNodeWithText(changed).assertExists()
        compose.onNodeWithText(openAppeal).assertDoesNotExist()
        assertEquals(1, requests.count { it == "POST /incidents/72/respond" })
        assertEquals(1, requests.count { it == "POST /incidents/72/appeal" })

        compose.runOnIdle {
            savedResolution = "dismissed"
            appeal = ""
            appealStatus = ""
            openVersion.intValue++
        }
        waitForText(if (ru) "Срыв не засчитан" else "Һуңлап кире алыу иҫәпкә алынманы")
        feed.performScrollToNode(hasText(NOTE))
        compose.onNodeWithText(openAppeal).assertDoesNotExist()
    }

    private fun incident(status: String, photo: Boolean = false): String {
        val resolution = when {
            savedResolution.isNotBlank() -> savedResolution
            appealStatus == "overturned" -> "dismissed"
            status in setOf("resolved", "appealed") -> "late_disruption_confirmed"
            else -> ""
        }
        return """
            {"id":72,"booking_id":47,"type":"rideshare_driver_disruption","status":"$status",
             "reporter_role":"system","reporter_id":null,"reporter_name":"Удалённый аккаунт",
             "other_name":"Удалённый аккаунт","my_role":"respondent","respondent_name":"QA Driver",
             "respondent_evidence_urls":[${if (photo) "\"/secure/evidence/qa-moderation.jpg\"" else ""}],
             "description":"","respondent_statement":"$statement","appeal_status":"$appealStatus","appeal_text":"$appeal",
             "resolution":"$resolution","resolution_note":"${if (resolution.isEmpty()) "" else NOTE}",
             "booking_route":"Сибай → Уфа","created_at":"2026-12-03T10:00:00Z","disruption_revision":$revision,
             "disruption_at":"2026-12-03T10:00:00","disruption_pickup_at":"2026-12-03T12:00:00"}
        """.trimIndent()
    }

    private fun waitForText(text: String) {
        compose.waitUntil(6000) { compose.onNodeWithText(text).isDisplayed() }
    }

    private fun checkDecision(body: JSONObject, version: Int, resolution: String, fault: String) {
        assertEquals(version, body.getInt("expected_disruption_revision"))
        assertEquals(resolution, body.getString("resolution"))
        assertEquals(fault, body.getString("fault"))
        assertEquals(NOTE, body.getString("note"))
        assertEquals(0, body.getInt("compensation_kop"))
        assertFalse(body.getBoolean("strike"))
        assertFalse(body.getBoolean("exclude_rating"))
        assertFalse(body.getBoolean("shield"))
        assertFalse(body.has("suspend_days"))
    }

    private fun json(body: String, status: Int = 200): MockResponse =
        MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json").setBody(body)

    private companion object {
        const val NOTE = "QA решение с объяснением"
        const val STATEMENT = "QA объяснение водителя"
        const val APPEAL = "QA текст апелляции"
    }
}
