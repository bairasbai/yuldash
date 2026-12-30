package com.yuldash.app

import android.graphics.Bitmap
import android.view.KeyEvent
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.net.InetAddress
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger

/** Изолированный Android-стенд. Обычный экран спора и локальный синтетический HTTP. */
@RunWith(AndroidJUnit4::class)
class IncidentPeaceCancellationDeviceTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    private data class Case(val language: AppLanguage, val dark: Boolean, val systemBack: Boolean)

    @Test
    fun cancellingPeaceRetryClearsOnlyThePreviousError() {
        val cases = listOf(
            Case(AppLanguage.Ru, false, false),
            Case(AppLanguage.Ru, true, true),
            Case(AppLanguage.Ba, false, true),
            Case(AppLanguage.Ba, true, false),
        )
        val selected = mutableIntStateOf(0)
        val submissions = ConcurrentHashMap<Int, AtomicInteger>()
        val server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.requestUrl?.encodedPath.orEmpty().split('/')
                    val incidentId = path.getOrNull(2)?.toIntOrNull()
                    if (path.getOrNull(1) != "incidents" || incidentId == null) {
                        return MockResponse().setResponseCode(404)
                    }
                    return when {
                        request.method == "GET" && path.size == 3 -> json(
                            """{"id":$incidentId,"booking_id":2,"type":"passenger_no_show","status":"open","reporter_role":"driver","description":"Тестовый спор","my_role":"reporter","other_name":"Тестовый участник","booking_route":"Сибай → Уфа"}""",
                        )
                        request.method == "POST" && path.getOrNull(3) == "withdraw" -> {
                            submissions.computeIfAbsent(incidentId) { AtomicInteger() }.incrementAndGet()
                            json("""{"detail":"QA_PEACE_REFUSED"}""", status = 409)
                        }
                        else -> MockResponse().setResponseCode(404)
                    }
                }
            }
        }

        val instrumentation = InstrumentationRegistry.getInstrumentation()
        ApiClient.init(instrumentation.targetContext.applicationContext)
        check(!ApiClient.isLoggedIn())
        try {
            server.start(InetAddress.getByName("127.0.0.1"), 0)
            ApiClient.testBaseUrl = "http://127.0.0.1:${server.port}"
            ApiClient.testTimeoutMs = 2_000
            ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.synthetic-peace")
            compose.setContent {
                val index = selected.intValue
                val scenario = cases[index]
                CompositionLocalProvider(LocalAppLanguage provides scenario.language, LocalNightRide provides scenario.dark) {
                    YuldashTheme(darkTheme = scenario.dark) {
                        key(index) { IncidentDetailScreen(91 + index, onBack = {}) }
                    }
                }
            }
            cases.forEachIndexed { index, scenario ->
                compose.runOnIdle { selected.intValue = index }
                checkCancellation(scenario, instrumentation, submissions, 91 + index)
            }
        } finally {
            compose.runOnIdle {
                ApiClient.logout()
                ApiClient.resetForTest()
                ApiClient.testTimeoutMs = null
            }
            server.shutdown()
        }
    }

    private fun checkCancellation(
        scenario: Case,
        instrumentation: android.app.Instrumentation,
        submissions: ConcurrentHashMap<Int, AtomicInteger>,
        incidentId: Int,
    ) {
        val ru = scenario.language == AppLanguage.Ru
        val open = if (ru) "Мы решили миром" else "Тыныслыҡ менән хәл иттек"
        val confirm = if (ru) "Да, решили миром" else "Эйе, килештек"
        val cancel = if (ru) "Отмена" else "Кире алыу"
        val filename = "${scenario.language.name}-${if (scenario.dark) "dark" else "light"}"

        openPeaceDialog(open)
        compose.onNode(hasText(confirm) and hasAnyAncestor(isDialog())).assertIsDisplayed().performClick()
        awaitInFeed("QA_PEACE_REFUSED")
        compose.onNodeWithText("QA_PEACE_REFUSED").assertIsDisplayed()
        capture(instrumentation, "$filename-before")

        openPeaceDialog(open)
        if (scenario.systemBack) {
            instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_BACK)
        } else {
            compose.onNode(hasText(cancel) and hasAnyAncestor(isDialog())).assertIsDisplayed().performClick()
        }
        compose.waitUntil(5_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        awaitInFeed(open)
        compose.onNodeWithText(open).assertIsDisplayed()
        repeat(2) {
            feed().performTouchInput { swipeUp() }
            compose.waitForIdle()
        }
        compose.onNodeWithText("QA_PEACE_REFUSED").assertDoesNotExist()
        assertEquals(1, submissions[incidentId]?.get() ?: 0)
        capture(instrumentation, "$filename-after")
    }

    private fun feed() = compose.onNode(hasScrollToIndexAction())

    private fun openPeaceDialog(label: String) {
        awaitInFeed(label)
        compose.onNodeWithText(label).assertIsDisplayed().performClick()
        compose.waitUntil(5_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().size == 1 }
    }

    private fun awaitInFeed(label: String) {
        compose.waitUntil(15_000) {
            try {
                feed().performScrollToNode(hasText(label))
                true
            } catch (_: AssertionError) {
                false
            }
        }
    }

    private fun capture(instrumentation: android.app.Instrumentation, name: String) {
        compose.waitForIdle()
        val dir = File(instrumentation.targetContext.getExternalFilesDir(null), "neon301-peace")
        dir.mkdirs()
        val bitmap = requireNotNull(instrumentation.uiAutomation.takeScreenshot())
        try {
            File(dir, "$name.png").outputStream().use {
                assertTrue(bitmap.compress(Bitmap.CompressFormat.PNG, 100, it))
            }
        } finally {
            bitmap.recycle()
        }
    }

    private fun json(body: String, status: Int = 200) =
        MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json").setBody(body)
}
