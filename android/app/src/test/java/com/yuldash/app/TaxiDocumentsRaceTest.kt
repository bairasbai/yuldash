package com.yuldash.app

import android.app.Application
import android.app.DatePickerDialog
import android.content.DialogInterface
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.yuldash.app.data.ApiClient
import okhttp3.mockwebserver.*
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowAlertDialog
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiDocumentsRaceTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = androidx.compose.runtime.mutableStateOf(true)
    private lateinit var server: MockWebServer
    private val reads = AtomicInteger()
    private val photos = AtomicInteger()
    private val release = CountDownLatch(1)
    @Volatile private var refreshCode = 200
    private fun body(date: String) = """{"id":1,"status":"approved","osago_until":"$date","docs_expired":false,"osago_photo_required":false}"""

    @Before fun setup() {
        ApiClient.resetForTest()
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (request.path == "/taxi/application") {
                        if (reads.incrementAndGet() > 1) {
                            check(release.await(20, TimeUnit.SECONDS))
                            if (refreshCode != 200) return MockResponse().setResponseCode(refreshCode).setBody("{}")
                        }
                        return MockResponse().setBody(body("2030-01-01"))
                    }
                    if (request.path == "/taxi/documents")
                        return MockResponse().setBody(body("2031-02-03"))
                    photos.incrementAndGet()
                    return MockResponse().setResponseCode(404).setBody("{}")
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.init(androidx.test.core.app.ApplicationProvider.getApplicationContext<Application>())
        ApiClient.saveToken("local-taxi-documents")
        ApiClient.testTimeoutMs = 25000
    }
    @After fun cleanup() {
        release.countDown()
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }
    private fun waitText(text: String) {
        compose.waitUntil(10000) { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }
    }
    @Test fun refreshStartedBeforeSaveCannotReplaceSavedDate() {
        verifyLateRefresh()
    }
    @Test fun oldMissingApplicationCannotEraseSavedDocuments() {
        refreshCode = 404
        verifyLateRefresh()
    }
    @Test fun oldServerErrorCannotMarkSavedDocumentsStale() {
        refreshCode = 503
        verifyLateRefresh()
        compose.onNodeWithText("Повторить").assertDoesNotExist()
    }
    private fun verifyLateRefresh() {
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                TaxiDocumentsScreen(onBack = {})
            }
        }
        waitText("до 01.01.2030")
        compose.waitUntil(5000) { photos.get() == 1 }
        // Первая загрузка экрана заканчивается только после ОТВЕТА на фото машины: пока он не
        // обработан, `loading` не снят, и «потянуть — обновить» честно игнорируется (обновление и
        // так идёт). Отправленный запрос ≠ обработанный ответ: на быстрой машине разницы не видно,
        // в CI жест уходил в пустоту и вторая загрузка не начиналась. Тянем снова, как человек, —
        // пока экран не начнёт настоящее обновление (лишний жест во время обновления игнорируется).
        var pulls = 0
        while (reads.get() < 2) {
            check(++pulls <= 5) { "pull-to-refresh never started the second read" }
            compose.onNode(hasScrollAction()).performTouchInput { swipeDown(startY = top + 5f, endY = bottom - 5f, durationMillis = 1000) }
            runCatching { compose.waitUntil(3000) { reads.get() == 2 } }
        }
        compose.onNodeWithText("ОСАГО").performScrollTo().performClick()
        compose.runOnIdle {
            val dialog = ShadowAlertDialog.getLatestAlertDialog() as DatePickerDialog
            dialog.datePicker.updateDate(2031, 1, 3)
            dialog.getButton(DialogInterface.BUTTON_POSITIVE).performClick()
        }
        waitText("до 03.02.2031")
        release.countDown()
        compose.waitUntil(5000) { photos.get() == 2 }
        compose.waitForIdle()
        compose.onNodeWithText("до 03.02.2031").assertExists()
        compose.onNodeWithText("до 01.01.2030").assertDoesNotExist()
    }
}
