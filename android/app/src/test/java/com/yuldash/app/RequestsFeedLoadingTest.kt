package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotSelected
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.ThreadContextElement
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h1400dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RequestsFeedLoadingTest {
    // The HTTP call runs in withContext(IO). Its parent is the screen effect which consumes the result.
    private class RequestContext : ThreadContextElement<Job?>, AbstractCoroutineContextElement(Key) {
        companion object Key : CoroutineContext.Key<RequestContext>
        private val job = ThreadLocal<Job?>()

        override fun updateThreadContext(context: CoroutineContext) = job.get().also { job.set(context[Job]) }
        override fun restoreThreadContext(context: CoroutineContext, oldState: Job?) = job.set(oldState)
        @OptIn(ExperimentalCoroutinesApi::class)
        fun caller() = checkNotNull(job.get()?.parent)
    }

    private val requestContext = RequestContext()
    private val driverReaders = CopyOnWriteArrayList<Job>()
    @get:Rule val compose = createComposeRule(effectContext = requestContext)
    private val mounted = mutableStateOf(true)
    private val paths = CopyOnWriteArrayList<String>()
    private val transport = CopyOnWriteArrayList<String>()
    private val release = CountDownLatch(1)
    private val server = MockWebServer()
    private var alongResponse: () -> MockResponse = { MockResponse().setBody("[]") }
    private var driverResponse: () -> MockResponse = { MockResponse().setBody("[]") }

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("synthetic-feed-driver")
        ApiClient.saveRole("driver")
        ApiClient.testTrace = { event ->
            if (event == "вошли в вызов GET /driver/rides") driverReaders.add(requestContext.caller())
            transport.add(event)
        }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path.orEmpty()
                paths.add("${request.method} $path")
                return when (path) {
                    "/requests/feed" -> MockResponse().setBody("[]")
                    "/requests/feed?on_route=true" -> alongResponse()
                    "/driver/rides" -> driverResponse()
                    else -> MockResponse().setResponseCode(404)
                }
            }
        }
        server.start()
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 30_000
    }

    @After fun cleanup() {
        release.countDown()
        compose.runOnIdle { mounted.value = false }
        ApiClient.testTrace = null
        ApiClient.logout()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    private fun mount(language: AppLanguage = AppLanguage.Ru) {
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language) {
                if (mounted.value) RequestsFeedScreen(onBack = {})
            }
        }
        visible(if (language == AppLanguage.Ba) "Әлегә заявкалар юҡ" else "Заявок пока нет")
    }

    private fun waitFor(condition: () -> Boolean) {
        compose.waitUntil(15_000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            condition()
        }
    }

    private fun visible(text: String) {
        waitFor { compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(text).performScrollTo().assertIsDisplayed()
    }

    private fun blocked(response: MockResponse): MockResponse {
        check(release.await(30, TimeUnit.SECONDS)) { "Timed out waiting to release test response" }
        return response
    }

    private fun reads(path: String) = paths.count { it == "GET $path" }

    private fun switchToAlong(language: AppLanguage) {
        val along = if (language == AppLanguage.Ba) "Юл ыңғайында" else "По пути"
        compose.onNodeWithText(along).performScrollTo().performClick().assertIsSelected()
        compose.onNodeWithText(if (language == AppLanguage.Ba) "Бөтәһе" else "Все").assertIsNotSelected()
    }

    private fun partialEmpty(language: AppLanguage, body: String) {
        val ba = language == AppLanguage.Ba
        alongResponse = { MockResponse().setBody(body).setHeader("X-Yuldash-Partial", "1") }
        mount(language)
        switchToAlong(language)
        visible(if (ba) "Ҡаралған өлөштә тап килгәндәре юҡ. Эҙләү бөтә варианттарҙы ла тикшермәне."
            else "В просмотренной части совпадений нет. Поиск проверил не все варианты.")
        compose.onNodeWithText(if (ba) "Баҫтырылған сәфәрҙәр юҡ" else "Нет опубликованных рейсов").assertDoesNotExist()
        compose.onNodeWithText(if (ba) "Бөтә заявкалар" else "Все заявки").performScrollTo().performClick()
        visible(if (ba) "Әлегә заявкалар юҡ" else "Заявок пока нет")
        assertEquals(0, reads("/driver/rides"))
        assertEquals(1, reads("/requests/feed?on_route=true"))
    }

    @Test fun partialRussianDoesNotFetchRides() = partialEmpty(AppLanguage.Ru, "[]")
    @Test fun partialBashkirAlsoHonoursHeaderOnLegacyEnvelope() = partialEmpty(AppLanguage.Ba, """{"items":[]}""")

    private fun completeEmpty(language: AppLanguage) {
        val ba = language == AppLanguage.Ba
        driverResponse = { blocked(MockResponse().setBody("[]")) }
        mount(language)
        switchToAlong(language)
        waitFor { reads("/driver/rides") == 1 }
        val noRides = if (ba) "Баҫтырылған сәфәрҙәр юҡ" else "Нет опубликованных рейсов"
        visible(if (ba) "Һинең юлдарың буйынса әлегә заявкалар юҡ" else "По твоим маршрутам заявок пока нет")
        visible(if (ba) "Бөтә заявкалар" else "Все заявки")
        compose.onNodeWithText(noRides).assertDoesNotExist()
        release.countDown()
        visible(noRides)
        assertEquals(1, reads("/driver/rides"))
    }

    @Test fun russianFeedReadyBeforeOwnRides() = completeEmpty(AppLanguage.Ru)
    @Test fun bashkirFeedReadyBeforeOwnRides() = completeEmpty(AppLanguage.Ba)

    @Test fun lateNoRidesCannotReplaceAnotherAlongSearch() {
        val calls = AtomicInteger()
        driverResponse = {
            if (calls.incrementAndGet() == 1) blocked(MockResponse().setBody("[]"))
            else MockResponse().setBody("""[{"id":7,"status":"active"}]""")
        }
        mount()
        switchToAlong(AppLanguage.Ru)
        waitFor { calls.get() == 1 }
        compose.onNodeWithText("Все").performClick()
        visible("Заявок пока нет")
        switchToAlong(AppLanguage.Ru)
        waitFor { transport.count { it.startsWith("ВЫШЛИ из вызова GET /driver/rides ") } == 1 }
        release.countDown()
        waitFor { transport.count { it.startsWith("ВЫШЛИ из вызова GET /driver/rides ") } == 2 }
        visible("По твоим маршрутам заявок пока нет")
        compose.onNodeWithText("Нет опубликованных рейсов").assertDoesNotExist()
    }

    @Test fun lateAlongFeedCannotStartRidesOrReplaceToday() {
        alongResponse = { blocked(MockResponse().setBody("[]")) }
        mount()
        switchToAlong(AppLanguage.Ru)
        waitFor { reads("/requests/feed?on_route=true") == 1 }
        compose.onNodeWithText("Сегодня").performClick().assertIsSelected()
        visible("Заявок пока нет")
        release.countDown()
        waitFor { transport.any { it.startsWith("ВЫШЛИ из вызова GET /requests/feed?on_route=true ") } }
        compose.onNodeWithText("Сегодня").assertIsSelected()
        visible("Заявок пока нет")
        assertEquals(0, reads("/driver/rides"))
        compose.onNodeWithText("Все").performClick()
        visible("Заявок пока нет")
        assertEquals(2, reads("/requests/feed")) // Initial request plus the switch back from Along.
    }

    @Test fun invalidOrUnavailableRidesLeaveGenericEmptyState() {
        val responses = ArrayDeque(listOf(MockResponse().setResponseCode(503), MockResponse().setBody("{}")))
        driverResponse = { responses.removeFirst() }
        mount()
        repeat(2) { index ->
            switchToAlong(AppLanguage.Ru)
            waitFor { driverReaders.getOrNull(index)?.isCompleted == true }
            compose.waitForIdle()
            assertEquals(index + 1, reads("/driver/rides"))
            visible("По твоим маршрутам заявок пока нет")
            compose.onNodeWithText("Нет опубликованных рейсов").assertDoesNotExist()
            compose.onNodeWithText("Все").performClick()
            visible("Заявок пока нет")
        }
    }

    @Test fun malformedFeedShowsRetryAndNeverFetchesRides() {
        alongResponse = { MockResponse().setBody("""{"items":null}""") }
        mount()
        switchToAlong(AppLanguage.Ru)
        visible("Не удалось загрузить заявки. Проверь сеть.")
        compose.onNodeWithText("Повторить").assertIsDisplayed()
        assertEquals(0, reads("/driver/rides"))
    }
}
