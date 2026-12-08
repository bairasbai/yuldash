package com.yuldash.app

import android.content.Context
import android.graphics.Bitmap
import android.os.Process
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.TripPassStore
import com.yuldash.app.ui.theme.YuldashTheme
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import java.io.File
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.Base64
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread

/** Actual RU/BA error -> held retry/loading -> success and real encrypted passport update. */
@RunWith(AndroidJUnit4::class)
class ActiveTripBoardingCodeRetryInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context get() = instrumentation.targetContext.applicationContext
    private val mounted = mutableStateOf(false)
    private lateinit var server: Loopback

    @Before fun prepare() {
        require(InstrumentationRegistry.getArguments().getString("boardingRetryCleanQa") == "true") {
            "Run only on a clean QA device/profile with explicit test opt-in"
        }
        ApiClient.init(context)
        require(ApiClient.currentToken() == null) { "An active session cannot be used for this test" }
        server = Loopback()
        ApiClient.resetForTest()
        ApiClient.serverUnreachable.value = false
        ApiClient.testBaseUrl = server.url
        ApiClient.testTimeoutMs = 45000
        ApiClient.init(context)
        ApiClient.logout()
        TripPassStore.init(context)
        runBlocking {
            withTimeout(10_000) {
                while (!OfflineTripSnapshots.ensureResetCommitted()) delay(10)
            }
            val subject = Base64.getUrlEncoder().withoutPadding()
                .encodeToString("""{"sub":"7"}""".toByteArray(Charsets.UTF_8))
            ApiClient.saveToken("e30.$subject.synthetic-device")
            assertNotNull("Synthetic session needs a durable owner", OfflineTripSnapshots.currentOwner())
            provision(42, "1234")
            provision(99, "other")
        }
        assertFalse(context.getSharedPreferences("yuldash_trippass_v2", Context.MODE_PRIVATE).contains("pass_42"))
    }
    private suspend fun provision(id: Int, code: String) {
        server.preparingId = id
        try {
            assertEquals("passenger", ApiClient.getTripState(id).getOrThrow().role)
            val details = ApiClient.getBookingDetails(id).getOrThrow()
            assertTrue(OfflineTripSnapshots.privateDetails(details))
            assertEquals(code, ApiClient.getBoardingCode(id).getOrThrow())
            val pass = requireNotNull(OfflineTripSnapshots.privatePass(id))
            assertTrue("Fixture must persist a matching passport", TripPassStore.save(context, pass))
            assertEquals(code, securePass(id)?.boardingCode)
        } finally {
            server.preparingId = null
        }
    }

    private fun securePass(id: Int) = OfflineTripSnapshots.currentOwner()?.let {
        TripPassStore.readSecureCandidate(context, it, id)?.pass
    }

    @After fun cleanup() {
        if (!::server.isInitialized) return
        server.release.countDown()
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        ApiClient.logout()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.close()
    }

    @Test fun russianCodeErrorLoadingAndRetry() = journey(AppLanguage.Ru)
    @Test fun bashkirCodeErrorLoadingAndRetry() = journey(AppLanguage.Ba)

    private fun journey(language: AppLanguage) {
        val ba = language == AppLanguage.Ba
        val error = if (ba) "Кодты йөкләп булманы" else "Не удалось загрузить код"
        val retry = if (ba) "Кодты яңынан йөкләргә" else "Повторить загрузку кода"
        val loading = if (ba) "Код йөкләнә" else "Код загружается"
        mounted.value = true
        compose.setContent {
            YuldashTheme {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    if (mounted.value) ActiveTripScreen(ride = null, contacts = emptyList(), bookingId = 42,
                        onBack = {}, onTripEnd = {}, onSos = {})
                }
            }
        }
        compose.waitUntil(15000) { compose.onAllNodesWithText(error).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(error).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(retry).assertIsDisplayed()
        screenshot(language, "error", error)
        val accepted = requireNotNull(OfflineTripSnapshots.projection(42))
        val t0 = accepted.pass.savedAt
        assertTrue(t0 > 0L)
        val detailsBefore = server.requests.count { it == "GET /bookings/42/details" }
        assertEquals("1234", securePass(42)?.boardingCode)
        compose.onNodeWithText(retry).performClick()
        compose.waitUntil(15000) { server.held.count == 0L }
        compose.onNodeWithText(loading).performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText(retry).assertCountEquals(0)
        assertEquals(2, server.codeCalls.get())
        assertEquals("1234", securePass(42)?.boardingCode)
        screenshot(language, "loading", loading)
        server.release.countDown()
        compose.waitUntil(15000) { securePass(42)?.boardingCode == "5678" }
        compose.onNodeWithText("5678").performScrollTo().assertIsDisplayed()
        screenshot(language, "success", "5678")
        // Read the secure record directly; the general load() would only return the projection.
        val saved = requireNotNull(securePass(42))
        assertEquals("5678", saved.boardingCode)
        assertEquals("cash", saved.payMethod)
        assertEquals(400, saved.payAmount)
        val sibling = requireNotNull(securePass(99))
        assertEquals(t0, saved.savedAt)
        assertSame(accepted.details, OfflineTripSnapshots.projection(42)?.details)
        assertEquals(detailsBefore, server.requests.count { it == "GET /bookings/42/details" })
        val rolesBefore = server.requests.count { it == "GET /bookings/42/role" }
        server.disconnectRole = true
        compose.waitUntil(30_000) {
            server.requests.count { it == "GET /bookings/42/role" } > rolesBefore
        }
        val scroll = compose.onNode(SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange))
        val codeRow = "warm-passport-boarding-code"
        compose.waitUntil(15_000) { runCatching { scroll.performScrollToNode(hasTestTag(codeRow)) }.isSuccess }
        fun assertRow(tag: String, label: String, value: String) {
            scroll.performScrollToNode(hasTestTag(tag))
            val within = hasAnyAncestor(hasTestTag(tag))
            compose.onNode(hasText(label) and within, useUnmergedTree = true).assertIsDisplayed()
            compose.onNode(hasText(value) and within, useUnmergedTree = true).assertIsDisplayed()
        }
        val savedLabel = formatDepart(java.time.Instant.ofEpochMilli(t0).toString())
        val departLabel = formatDepart(accepted.pass.departAt)
        assertNotEquals(savedLabel, departLabel)
        assertRow("warm-passport-saved-at", if (ba) "Күсермә һаҡланған" else "Снимок сохранён", savedLabel)
        assertRow("warm-passport-departure", if (ba) "Сығыу" else "Выезд", departLabel)
        assertRow(codeRow, if (ba) "Ултырыу коды" else "Код посадки", "5678")
        compose.onAllNodes(hasText("1234") and hasAnyAncestor(hasTestTag(codeRow)),
            useUnmergedTree = true).assertCountEquals(0)
        assertEquals(detailsBefore, server.requests.count { it == "GET /bookings/42/details" })
        assertEquals("other", sibling.boardingCode)
        assertEquals("sbp", sibling.payMethod)
        assertEquals(900, sibling.payAmount)
        assertEquals(2, server.codeCalls.get())
        assertEquals(1, server.requests.count { it == "GET /bookings/42/messages" })
        assertFalse(server.requests.any { it.startsWith("POST /bookings/") })
        assertTrue(server.failures.toString(), server.failures.isEmpty())
        Log.i("B02CodeRetryDevice", "verified language=${language.name} pid=${Process.myPid()} codeGets=2 historyGets=1 secureRead=true warmRoleDisconnect=true")
    }
    private fun screenshot(language: AppLanguage, stage: String, visibleText: String) {
        // Semantics can precede the first drawn frame of appearIn. PixelCopy confirms the
        // actual green code card behind the expected text before taking a whole-window PNG.
        compose.waitUntil(5000) {
            val pixels = compose.onNodeWithText(visibleText).captureToImage().toPixelMap()
            (0..4).any { x -> (0..4).any { y ->
                val c = pixels[(pixels.width - 1) * x / 4, (pixels.height - 1) * y / 4]
                c.red < .25f && c.green > c.red + .1f && c.blue < c.green
            } }
        }
        instrumentation.waitForIdleSync()
        val bitmap = instrumentation.uiAutomation.takeScreenshot()
        File(context.filesDir, "b02-code-retry-${language.name}-$stage.png").outputStream().use {
            assertTrue(bitmap.compress(Bitmap.CompressFormat.PNG, 100, it))
        }
        bitmap.recycle()
    }

    private class Loopback : AutoCloseable {
        private val listener = ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"))
        private val workers = Executors.newCachedThreadPool { task -> Thread(task, "b02-code-http").apply { isDaemon = true } }
        private val sockets = CopyOnWriteArrayList<Socket>()
        val requests = CopyOnWriteArrayList<String>()
        val failures = CopyOnWriteArrayList<String>()
        val codeCalls = AtomicInteger()
        val held = CountDownLatch(1)
        val release = CountDownLatch(1)
        @Volatile var preparingId: Int? = null
        @Volatile var disconnectRole = false
        @Volatile private var closed = false
        val url = "http://127.0.0.1:${listener.localPort}"
        private val accept = thread(isDaemon = true, name = "b02-code-accept") {
            while (!closed) {
                val socket = runCatching { listener.accept() }.getOrNull() ?: break
                sockets += socket
                workers.submit { runCatching { respond(socket) }.onFailure { if (!closed) failures += it.javaClass.simpleName } }
            }
        }
        private fun respond(socket: Socket) {
            socket.use {
                socket.soTimeout = 20000
                val reader = socket.getInputStream().bufferedReader(Charsets.UTF_8)
                val first = reader.readLine() ?: return
                val parts = first.split(' ')
                if (parts.size < 2) return
                while (true) {
                    val header = reader.readLine() ?: return
                    if (header.isEmpty()) break
                }
                val path = parts[1]
                val preparing = preparingId?.takeIf { path.startsWith("/bookings/$it/") }
                if (preparing == null) requests += "${parts[0]} $path"
                if (preparing == null && disconnectRole && path == "/bookings/42/role") return@use
                var status = 200
                val responseText: String = if (preparing != null) when (path.substringAfterLast('/')) {
                    "role" -> """{"role":"passenger","status":"confirmed","driver_phase":"departed"}"""
                    "details" -> details(preparing)
                    "boarding-code" -> JSONObject().put("code", if (preparing == 42) "1234" else "other").toString()
                    else -> "{}"
                } else when (path) {
                    "/bookings/42/boarding-code" -> {
                        if (codeCalls.incrementAndGet() == 1) { status = 503; "{}" }
                        else {
                            held.countDown()
                            check(release.await(30, TimeUnit.SECONDS)) { "Held retry was never released" }
                            """{"code":"5678"}"""
                        }
                    }
                    "/bookings/42/messages" -> """{"items":[]}"""
                    "/bookings/42/role" -> """{"role":"passenger","status":"confirmed","driver_phase":"departed"}"""
                    "/bookings/42/details" -> details(42)
                    else -> "{}"
                }
                val response = responseText.toByteArray(Charsets.UTF_8)
                socket.getOutputStream().apply {
                    write("HTTP/1.1 $status ${if (status == 200) "OK" else "Service Unavailable"}\r\nContent-Type: application/json\r\nContent-Length: ${response.size}\r\nConnection: close\r\n\r\n".toByteArray(Charsets.US_ASCII))
                    write(response)
                    flush()
                }
            }
            sockets.remove(socket)
        }
        private fun details(id: Int): String = JSONObject()
            .put("booking_id", id).put("ride_id", id + 1000)
            .put("role", "passenger").put("status", "confirmed").put("contact_unlocked", true)
            .put("from_city", "Город А").put("to_city", "Город Б").put("depart_at", "2031-02-03T09:00:00")
            .put("price", 700).put("pay_method", if (id == 42) "cash" else "sbp")
            .put("pay_amount", if (id == 42) 400 else 900).toString()

        override fun close() {
            closed = true
            release.countDown()
            listener.close()
            sockets.forEach { runCatching { it.close() } }
            workers.shutdownNow()
            accept.join(2000)
        }
    }
}
