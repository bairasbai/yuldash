package com.yuldash.app

import android.app.Application
import android.graphics.Bitmap
import android.graphics.Color
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performScrollToIndex
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeDown
import androidx.test.core.app.ApplicationProvider
import coil.ImageLoader
import coil.compose.LocalImageLoader
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okio.Buffer
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.InetAddress
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class AdminCourierApprovalJourneyTest {
    @get:Rule val compose = createComposeRule()

    private data class Document(val status: Int, val bytes: ByteArray, val gate: CountDownLatch? = null)
    private data class ImageRead(val path: String, val bearer: String?)
    private data class Decision(val action: String, val reason: String, val bearer: String?)

    private val firstFile = "/secure/docs/fixture-a.png"
    private val secondFile = "/secure/docs/fixture-b.png"
    private val adminA = "synthetic-courier-admin-a"
    private val adminB = "synthetic-courier-admin-b"
    private val documents = ConcurrentHashMap<String, Document>()
    private val gates = CopyOnWriteArrayList<CountDownLatch>()
    private val imageReads = CopyOnWriteArrayList<ImageRead>()
    private val decisions = CopyOnWriteArrayList<Decision>()
    private val listReads = AtomicInteger()
    private val loggedOut = CountDownLatch(1)
    private val mounted = mutableStateOf(true)
    private var server: MockWebServer? = null
    private var loader: ImageLoader? = null
    private var entered = false
    @Volatile private var photoPath = firstFile
    @Volatile private var status = "pending"

    private fun png(): ByteArray {
        val bitmap = Bitmap.createBitmap(8, 8, Bitmap.Config.ARGB_8888)
        try {
            bitmap.eraseColor(Color.GREEN)
            return ByteArrayOutputStream().use { out ->
                check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, out))
                out.toByteArray()
            }
        } finally {
            bitmap.recycle()
        }
    }

    private fun holdPhoto() = CountDownLatch(1).also { gates.add(it) }

    private fun decode(path: String, gate: CountDownLatch? = null) {
        documents[path] = Document(200, png(), gate)
    }

    private fun response(code: Int = 200, body: String = "{}") =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    private fun start(language: AppLanguage = AppLanguage.Ru) {
        ApiClient.resetForTest()
        val local = MockWebServer()
        server = local
        local.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.requestUrl?.encodedPath.orEmpty()
                val method = request.method
                val bearer = request.getHeader("Authorization")
                return when {
                    method == "GET" && path == "/admin/courier-applications" -> {
                        listReads.incrementAndGet()
                        val row = JSONObject().put("id", 41).put("status", status)
                            .put("name", "Тестовая заявка").put("transport", "car").put("selfie_url", photoPath)
                        response(body = JSONArray().put(row).toString())
                    }
                    method == "GET" && path.startsWith("/secure/docs/fixture-") -> {
                        val model = documents[path] ?: return response(404)
                        imageReads.add(ImageRead(path, bearer))
                        if (model.gate?.await(15, TimeUnit.SECONDS) == false) return response(504)
                        MockResponse().setResponseCode(model.status).setHeader("Content-Type", "image/png")
                            .setBody(Buffer().write(model.bytes))
                    }
                    method == "POST" && path == "/admin/courier-applications/41/approve" -> {
                        decisions.add(Decision("approve", JSONObject(request.body.readUtf8()).optString("reason"), bearer))
                        status = "approved"
                        response()
                    }
                    method == "POST" && path == "/admin/courier-applications/41/reject" -> {
                        decisions.add(Decision("reject", JSONObject(request.body.readUtf8()).optString("reason"), bearer))
                        status = "rejected"
                        response()
                    }
                    method == "POST" && path == "/auth/logout" -> {
                        loggedOut.countDown()
                        response()
                    }
                    else -> response(404)
                }
            }
        }
        local.start(InetAddress.getByName("127.0.0.1"), 0)
        val base = local.url("/")
        ApiClient.testBaseUrl = base.toString().trimEnd('/')
        ApiClient.testTimeoutMs = 18_000
        val context = ApplicationProvider.getApplicationContext<Application>()
        ApiClient.init(context)
        ApiClient.saveToken(adminA)
        val loopback = OkHttpClient.Builder().followRedirects(false).followSslRedirects(false)
            .addInterceptor { chain ->
                val url = chain.request().url
                if (url.host != base.host || url.port != base.port || url.scheme != base.scheme) {
                    throw IOException("Fixture serves images only on its loopback origin")
                }
                chain.proceed(chain.request())
            }.build()
        val imageLoader = ImageLoader.Builder(context)
            .networkObserverEnabled(false).okHttpClient(loopback).allowHardware(false).build()
        loader = imageLoader
        entered = true
        compose.setContent {
            if (mounted.value) YuldashTheme {
                CompositionLocalProvider(LocalAppLanguage provides language, LocalImageLoader provides imageLoader) {
                    AdminCourierScreen(onBack = {})
                }
            }
        }
    }

    @After
    fun cleanup() {
        gates.forEach(CountDownLatch::countDown)
        try {
            if (entered) {
                compose.runOnIdle { mounted.value = false }
                ApiClient.logout()
                assertTrue("Тестовый выход не достиг локального сервера", loggedOut.await(5, TimeUnit.SECONDS))
            }
        } finally {
            loader?.shutdown()
            ApiClient.resetForTest()
            ApiClient.testTimeoutMs = null
            server?.shutdown()
        }
    }

    private fun await(condition: () -> Boolean) {
        compose.waitUntil(25_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            condition()
        }
    }

    private fun waitText(label: String) = await { compose.onAllNodesWithText(label).fetchSemanticsNodes().isNotEmpty() }

    private fun waitApproval(label: String = "Одобрить") = await {
        compose.onAllNodesWithText(label).fetchSemanticsNodes().singleOrNull()
            ?.config?.contains(SemanticsProperties.Disabled) == false
    }

    private fun click(label: String) = compose.onNodeWithText(label).performScrollTo().performClick()

    @Test
    fun approvalWaitsForDecodedCurrentDocumentAndSendsOneCommand() {
        val delayed = holdPhoto()
        decode(firstFile, delayed)
        start()
        waitText("Одобрить")
        await { imageReads.size == 1 }
        compose.onNodeWithText("Одобрить").assertIsNotEnabled()
        assertTrue(decisions.isEmpty())

        delayed.countDown()
        waitApproval()
        click("Одобрить")
        await { listReads.get() >= 2 }
        assertEquals(listOf(ImageRead(firstFile, "Bearer $adminA")), imageReads)
        assertEquals(listOf(Decision("approve", "", "Bearer $adminA")), decisions)
    }

    @Test
    fun undecodableImageKeepsApprovalDisabledButAllowsBashkirReject() {
        documents[firstFile] = Document(200, "not an image".toByteArray())
        start(AppLanguage.Ba)
        waitText("Файлды йөкләп булманы")
        compose.onNodeWithText("Раҫлау").assertIsNotEnabled()
        assertTrue(decisions.isEmpty())
        click("Кире ҡағыу")
        compose.onNode(hasSetTextAction()).performScrollTo().performTextReplacement("Тест сәбәбе")
        click("Сәбәп менән кире ҡағыу")
        await { listReads.get() >= 2 }
        assertEquals(listOf(Decision("reject", "Тест сәбәбе", "Bearer $adminA")), decisions)
    }

    @Test
    fun missingDocumentLeavesApprovalDisabledWithoutAnImageRequest() {
        photoPath = ""
        start()
        waitText("Нет файла")
        compose.onNodeWithText("Одобрить").assertIsNotEnabled()
        assertTrue(imageReads.isEmpty())
        assertTrue(decisions.isEmpty())
    }

    @Test
    fun retryAfter404AndReturnToFilterRequireFreshSuccess() {
        documents[firstFile] = Document(404, byteArrayOf())
        start()
        waitText("Не удалось загрузить файл")
        compose.onNodeWithText("Одобрить").assertIsNotEnabled()
        val retry = holdPhoto()
        decode(firstFile, retry)
        click("Повторить загрузку файла")
        await { imageReads.size == 2 }
        compose.onNodeWithText("Одобрить").assertIsNotEnabled()
        retry.countDown()
        waitApproval()

        val sameRow = holdPhoto()
        decode(firstFile, sameRow)
        click("Все")
        await { imageReads.size == 3 }
        compose.onNodeWithText("Тестовая заявка").assertExists()
        compose.onNodeWithText("Одобрить").assertIsNotEnabled()
        sameRow.countDown()
        waitApproval()

        click("Одобрены")
        waitText("Заявок нет")
        val reopened = holdPhoto()
        decode(firstFile, reopened)
        click("На проверке")
        waitText("Одобрить")
        await { imageReads.size == 4 }
        compose.onNodeWithText("Одобрить").assertIsNotEnabled()
        reopened.countDown()
        waitApproval()
        click("Одобрить")
        await { listReads.get() >= 2 }
        assertEquals(listOf(Decision("approve", "", "Bearer $adminA")), decisions)
    }

    @Test
    fun refreshingSameApplicationWithNewUrlInvalidatesPreviousProof() {
        decode(firstFile)
        start()
        waitApproval()
        val replacement = holdPhoto()
        decode(secondFile, replacement)
        photoPath = secondFile

        val list = compose.onNode(hasScrollToIndexAction())
        list.performScrollToIndex(0)
        list.performTouchInput { swipeDown(startY = top + 5f, endY = bottom - 5f, durationMillis = 800) }
        await { listReads.get() >= 2 && imageReads.any { it.path == secondFile } }
        compose.onNodeWithText("Одобрить").assertIsNotEnabled()
        assertTrue(decisions.isEmpty())

        replacement.countDown()
        waitApproval()
        click("Одобрить")
        await { listReads.get() >= 3 }
        assertEquals(listOf(Decision("approve", "", "Bearer $adminA")), decisions)
    }

    @Test
    fun previousOwnersLateImageCannotUnlockIdenticalApplicationAndUrl() {
        val prior = holdPhoto()
        decode(firstFile, prior)
        start()
        waitText("Одобрить")
        await { imageReads.any { it.bearer == "Bearer $adminA" } }
        val current = holdPhoto()
        decode(firstFile, current)
        compose.runOnIdle { ApiClient.saveToken(adminB) }
        await { imageReads.any { it.bearer == "Bearer $adminB" } }

        prior.countDown()
        compose.onNodeWithText("Одобрить").assertIsNotEnabled()
        assertTrue(decisions.isEmpty())
        current.countDown()
        waitApproval()
        click("Одобрить")
        await { listReads.get() >= 3 }
        assertEquals(listOf(Decision("approve", "", "Bearer $adminB")), decisions)
    }
}
