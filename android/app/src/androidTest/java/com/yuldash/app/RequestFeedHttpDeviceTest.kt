package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import okhttp3.mockwebserver.*
import org.junit.*
import org.junit.Assert.*
import org.junit.Assume.assumeFalse
import java.net.InetAddress
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Signed-out device fixture. The client's entire synthetic session, including logout, stays on loopback. */
abstract class RequestFeedHttpDeviceTest {
    protected abstract fun reply(request: RecordedRequest): MockResponse
    protected open fun releasePending() {}
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val server = MockWebServer()
    protected val requests = CopyOnWriteArrayList<String>()
    private val signedOut = CountDownLatch(1)
    protected val mounted = mutableStateOf(true)
    private val priorTheme = ThemePrefs.darkOverride
    private val priorTimeout = ApiClient.testTimeoutMs
    private val priorBase = ApiClient.testBaseUrl
    private var ownsSession = false
    private var started = false

    @Before fun start() {
        assumeFalse("The on-device fixture requires the debug loopback override", BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests += "${request.method} ${request.path}"
                if (request.method == "POST" && request.path == "/auth/logout") {
                    signedOut.countDown()
                    return MockResponse().setBody("{}")
                }
                return reply(request)
            }
        }
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        started = true
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        ApiClient.init(context)
        assumeFalse("Use a signed-out test device", ApiClient.isLoggedIn())
        ApiClient.testBaseUrl = "http://127.0.0.1:${server.port}"
        ApiClient.testTimeoutMs = 95000
        ApiClient.saveToken("synthetic-request-feed-driver")
        ownsSession = true
        ApiClient.saveRole("driver")
        assertEquals("driver", ApiClient.cachedRole())
    }

    @After fun stop() {
        releasePending()
        try {
            if (ownsSession) {
                try {
                    compose.runOnIdle { mounted.value = false }
                    compose.waitForIdle()
                } finally {
                    ApiClient.logout()
                    assertTrue("Synthetic logout reached the loopback fixture", signedOut.await(15, TimeUnit.SECONDS))
                }
            }
        } finally {
            if (ownsSession) {
                ApiClient.resetForTest()
                ApiClient.testTimeoutMs = priorTimeout
                ApiClient.testBaseUrl = priorBase
            }
            if (started) server.shutdown()
            ThemePrefs.darkOverride = priorTheme
        }
    }
}
