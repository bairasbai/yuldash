package com.yuldash.app

import android.app.Application
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.createRouteWatch
import com.yuldash.app.data.getRouteWatches
import kotlinx.coroutines.runBlocking
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Real screen semantics and HTTP; deferred replies exercise screen/account boundaries. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h2200dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RouteWatchNetworkBoundaryTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private val slot = mutableStateOf(0)
    private val requests = CopyOnWriteArrayList<Pair<String, String?>>()
    private val postedWatches = CopyOnWriteArrayList<String>()
    private val held = CountDownLatch(1)
    private val release = CountDownLatch(1)
    private val fixtureFailures = CopyOnWriteArrayList<String>()
    private val ownerA = "synthetic-route-owner-a"
    private val ownerB = "synthetic-route-owner-b"
    private val row = "Сибай  →  Уфа"
    private val datedRoute = NearbyWatchRoute("Сибай", "Уфа", "2030-05-02")
    private val modeConflictText = "У маршрута уже есть подписка с другим режимом. Удали её, чтобы выбрать новый."
    private lateinit var server: MockWebServer
    @Volatile private var exists = true
    @Volatile private var deletion = "success"
    @Volatile private var createCode = 200
    @Volatile private var createReply = """{"id":7,"from_city":"Сибай","to_city":"Уфа","direction":"forward","watch_kind":"rides","notify_once":true}"""
    @Volatile private var applyCreate = true
    @Volatile private var commitCreateWithoutReply = false
    @Volatile private var brokenList: String? = null
    @Volatile private var getCode = 200
    @Volatile private var heldMethod: String? = null
    @Volatile private var watchDetails = ""","notify_once":true"""

    @Before fun prepare() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Application>())
        ApiClient.saveToken(ownerA)
        ShadowToast.reset()
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val method = request.method.orEmpty()
                    val path = request.path.orEmpty()
                    val bearer = request.getHeader("Authorization")
                    requests += "$method $path" to bearer
                    // Capture the remote result before holding it: releasing A must not read B's state.
                    val body = if (exists && bearer == "Bearer $ownerA")
                        """[{"id":7,"from_city":"Сибай","to_city":"Уфа","direction":"forward"$watchDetails}]""" else "[]"
                    if (path.startsWith("/route-watch") && method == heldMethod && bearer == "Bearer $ownerA") {
                        held.countDown()
                        if (!release.await(20, TimeUnit.SECONDS)) fixtureFailures += "Held $method was not released"
                    }
                    return when {
                        method == "GET" && path == "/route-watch" -> reply(getCode, brokenList ?: body)
                        method == "POST" && path == "/route-watch" -> {
                            postedWatches += request.body.readUtf8()
                            if ((createCode == 200 && applyCreate) || commitCreateWithoutReply) exists = true
                            reply(createCode, createReply)
                        }
                        method == "DELETE" && path == "/route-watch/7" -> when {
                            !exists -> reply(404, "{}")
                            deletion == "unavailable" -> reply(503, "{}")
                            deletion == "lost-ack" -> { exists = false; reply(503, "{}") }
                            deletion == "already-gone" -> { exists = false; reply(404, "{}") }
                            deletion == "false-ack" -> reply(200, """{"ok":false}""")
                            else -> { exists = false; reply(200, """{"ok":true}""") }
                        }
                        else -> reply(200, "{}")
                    }
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 25000
    }

    private fun reply(code: Int, body: String) = MockResponse().setResponseCode(code)
        .setHeader("Content-Type", "application/json").setBody(body)

    @After fun cleanup() {
        release.countDown()
        compose.runOnIdle { mounted.value = false }
        ApiClient.logout()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
        assertTrue("Fixture timed out: $fixtureFailures", fixtureFailures.isEmpty())
    }

    private fun await(check: () -> Boolean) = compose.waitUntil(15000) {
        Shadows.shadowOf(Looper.getMainLooper()).idle()
        check()
    }
    private fun settle() {
        repeat(8) { Shadows.shadowOf(Looper.getMainLooper()).idle(); compose.waitForIdle(); Thread.sleep(20) }
    }
    private fun count(method: String, owner: String? = null) = requests.count {
        it.first.startsWith("$method /route-watch") && (owner == null || it.second == "Bearer $owner")
    }
    private fun shown(text: String) = compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    private fun mount(ready: Boolean = true, route: NearbyWatchRoute? = null) {
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                YuldashTheme { if (mounted.value) key(slot.value) {
                    RouteWatchesScreen({}, prefillFrom = "Сибай", prefillTo = "Уфа", route = route)
                } }
            }
        }
        if (ready) await { shown(row) || shown("Пока нет подписок") || shown("Что-то пошло не так") }
    }
    private fun action(text: String, description: Boolean = false): () -> Boolean {
        val node = if (description) compose.onNodeWithContentDescription(text)
            else compose.onNode(hasText(text) and hasClickAction())
        return node.performScrollTo().fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
    }
    private fun invoke(action: () -> Boolean) = compose.runOnIdle { action() }
    private fun finishedDelete() = await { shown("Пока нет подписок") }

    @Test fun statusShowsRegisteredChannelsAndQuietHoursWithoutClaimingDelivery() {
        watchDetails = ""","watch_kind":"requests","last_notified_at":null,"registered_push_channels":{"app":true,"web":true},"quiet_from":22,"quiet_to":7"""
        mount()
        assertTrue(shown("Заявки пассажиров"))
        assertTrue(shown("Последнее сообщение · Пока не было"))
        compose.onNode(hasScrollAction()).performScrollToNode(hasText("Канал приложения зарегистрирован"))
        assertTrue(shown("Канал приложения зарегистрирован"))
        assertTrue(shown("Канал браузера зарегистрирован"))
        assertTrue(shown("Тихие часы по Уфе · 22:00–07:00. Сообщения остаются в «Уведомлениях» без звука."))
    }

    @Test fun routeNamesRequireLettersAndRejectAllNumericCharacters() {
        assertTrue(validRouteWatchPlace("Өфө"))
        assertTrue(validRouteWatchPlace("Ургаза (район)"))
        assertFalse(validRouteWatchPlace("А"))
        assertFalse(validRouteWatchPlace("Уфа ⑤"))
        assertFalse(validRouteWatchPlace("Сибай Ⅴ"))
        assertTrue(validRouteWatchPlace("У".repeat(120)))
        assertFalse(validRouteWatchPlace("У".repeat(121)))
    }

    @Test fun lostDeleteAcknowledgementConfirmsAbsenceByReading() {
        deletion = "lost-ack"
        mount()
        invoke(action("Удалить", true))
        finishedDelete()
        assertFalse(exists)
        assertEquals(2, count("GET"))
        assertEquals(1, count("DELETE"))
        assertFalse(shown(row))
    }

    @Test fun lostCreateAcknowledgementFindsSavedPrefilledRoute() {
        exists = false
        createCode = 503
        commitCreateWithoutReply = true
        mount()
        invoke(action("Следить за маршрутом"))
        await { shown(row) }
        assertEquals(1, count("POST"))
        assertEquals(2, count("GET"))
        assertEquals(true, JSONObject(postedWatches.single()).get("notify_once"))
    }

    @Test fun lostDatedOptInAcknowledgementConfirmsTheMatchingMode() {
        exists = false
        createCode = 503
        commitCreateWithoutReply = true
        watchDetails = ""","watch_date":"2030-05-01T19:00:00","notify_once":false"""
        mount(route = datedRoute)
        compose.onNodeWithContentDescription("Повторные уведомления").performScrollTo().assertIsOff().performClick()
        invoke(action("Следить за маршрутом"))
        await { ShadowToast.getTextOfLatestToast() == "Подписка сохранена" }
        assertEquals(2, count("GET"))
        val request = JSONObject(postedWatches.single())
        assertEquals(false, request.get("notify_once"))
        assertEquals("2030-05-02T00:00:00", request.getString("watch_date"))
    }

    @Test fun lostDatedOptInAcknowledgementDoesNotConfirmAOneShotSubscription() {
        exists = false
        createCode = 503
        commitCreateWithoutReply = true
        watchDetails = ""","watch_date":"2030-05-01T19:00:00","last_notified_at":"2030-05-01T20:00:00","notify_once":true"""
        mount(route = datedRoute)
        compose.onNodeWithContentDescription("Повторные уведомления").performScrollTo().performClick()
        invoke(action("Следить за маршрутом"))
        await { shown(modeConflictText) }
        assertEquals(2, count("GET"))
        assertEquals(1, count("POST"))
        assertEquals(null, ShadowToast.getTextOfLatestToast())
        assertTrue(shown("Уже сообщили"))
    }

    @Test fun serverModeConflictDoesNotTriggerConfirmationRead() {
        createCode = 409
        createReply = """{"detail":{"code":"watch_mode_conflict"}}"""
        watchDetails = ""","watch_date":"2030-05-01T19:00:00","notify_once":true"""
        mount(route = datedRoute)
        compose.onNodeWithContentDescription("Повторные уведомления").performScrollTo().performClick()
        invoke(action("Следить за маршрутом"))
        await { shown(modeConflictText) }
        assertEquals(1, count("GET"))
        assertEquals(1, count("POST"))
        assertEquals(null, ShadowToast.getTextOfLatestToast())
    }

    @Test fun formKeepsPendingCreateAfterInvalidReadAndDoesNotRepeatPost() {
        exists = false
        createCode = 503
        mount()
        brokenList = "{}"
        val add = action("Следить за маршрутом")
        invoke(add)
        await { count("GET") == 2 && shown("Что-то пошло не так") }
        invoke(add)
        settle()
        assertEquals(1, count("POST"))
        brokenList = null
        invoke(action("Повторить"))
        await { shown("Подписка не появилась. Попробуй ещё раз.") }
        assertTrue(shown("Сибай"))
        assertTrue(shown("Уфа"))
        assertEquals(3, count("GET"))
        assertEquals(1, count("POST"))
    }

    @Test fun mismatchedCreateAcknowledgementKeepsTheFormAfterReadBack() {
        exists = false
        applyCreate = false
        createReply = """{"id":7,"from_city":"Сибай","to_city":"Баймак","direction":"forward","watch_kind":"rides"}"""
        mount()
        invoke(action("Следить за маршрутом"))
        await { shown("Подписка не появилась. Попробуй ещё раз.") }
        assertFalse(exists)
        assertEquals(1, count("POST"))
        assertEquals(2, count("GET"))
        assertTrue(shown("Уфа"))
    }

    @Test fun successfulCreateStillRequiresTheSameSubscriptionInTheList() {
        exists = false
        applyCreate = false
        mount()
        invoke(action("Следить за маршрутом"))
        await { shown("Подписка не появилась. Попробуй ещё раз.") }
        assertEquals(1, count("POST"))
        assertEquals(2, count("GET"))
        assertTrue(shown("Сибай"))
        assertTrue(shown("Уфа"))
        assertEquals(null, ShadowToast.getTextOfLatestToast())
    }

    @Test fun successfulCreateKeepsTheFormUntilAValidReadConfirmsTheAcknowledgedId() {
        exists = false
        mount()
        brokenList = "{}"
        val add = action("Следить за маршрутом")
        invoke(add)
        await { count("GET") == 2 && shown("Что-то пошло не так") }
        invoke(add)
        settle()
        assertEquals(1, count("POST"))
        assertEquals(null, ShadowToast.getTextOfLatestToast())
        brokenList = null
        invoke(action("Повторить"))
        await { ShadowToast.getTextOfLatestToast() == "Подписка сохранена" }
        assertEquals(3, count("GET"))
        assertEquals(1, count("POST"))
    }

    @Test fun successfulCreateDoesNotAcceptADifferentIdForTheSameRoute() {
        exists = false
        mount()
        brokenList = """[{"id":8,"from_city":"Сибай","to_city":"Уфа","direction":"forward","notify_once":true}]"""
        invoke(action("Следить за маршрутом"))
        await { shown("Подписка не появилась. Попробуй ещё раз.") }
        assertEquals(1, count("POST"))
        assertEquals(2, count("GET"))
        assertEquals(null, ShadowToast.getTextOfLatestToast())
    }

    private fun deleteNeedsValidRead(alreadyGone: Boolean) {
        if (alreadyGone) deletion = "already-gone"
        mount()
        brokenList = "{}"
        val remove = action("Удалить", true)
        invoke(remove)
        await { count("GET") == 2 && shown("Что-то пошло не так") }
        invoke(remove)
        settle()
        assertEquals(1, count("DELETE"))
        assertEquals(null, ShadowToast.getTextOfLatestToast())
        brokenList = null
        invoke(action("Повторить"))
        await { ShadowToast.getTextOfLatestToast() == "Подписка удалена" }
        assertEquals(3, count("GET"))
        assertEquals(1, count("DELETE"))
    }

    @Test fun successfulDeleteWithUnreadableListOnlyRetriesTheRead() = deleteNeedsValidRead(false)
    @Test fun alreadyRemovedSubscriptionWithUnreadableListOnlyRetriesTheRead() = deleteNeedsValidRead(true)

    @Test fun falseDeleteAcknowledgementPreservesTheSubscriptionAfterReadBack() {
        deletion = "false-ack"
        mount()
        invoke(action("Удалить", true))
        await { shown("Подписка осталась. Попробуй удалить её ещё раз.") }
        assertTrue(exists)
        assertTrue(shown(row))
        assertEquals(1, count("DELETE"))
        assertEquals(2, count("GET"))
    }

    @Test fun createAcknowledgementMatchesInputDayInUfa() = runBlocking {
        val response = """{"id":7,"from_city":"Сибай","to_city":"Уфа","direction":"both","watch_kind":"rides","watch_date":"2030-05-01T18:30:00"}"""
        createReply = response
        assertEquals(7, ApiClient.createRouteWatch(" сибай ", "Уфа", "both", "2030-05-01T23:30:00").getOrThrow())
        for (changed in listOf(
            response.replace("18:30", "19:00"),
            response.replace("\"both\"", "\"forward\""),
            response.replace("\"rides\"", "\"requests\""),
        )) {
            createReply = changed
            assertTrue(ApiClient.createRouteWatch("Сибай", "Уфа", "both", "2030-05-01T23:30:00").isFailure)
        }
    }

    @Test fun unavailableDeleteKeepsRowAndExplicitRetrySucceeds() {
        deletion = "unavailable"
        mount()
        invoke(action("Удалить", true))
        await { shown("Не получилось удалить подписку") }
        assertTrue(exists)
        assertTrue(shown(row))
        deletion = "success"
        invoke(action("Повторить"))
        finishedDelete()
        assertEquals(2, count("DELETE"))
    }

    @Test fun duplicateDeleteBeforeNextFrameSendsOnce() {
        heldMethod = "DELETE"
        mount()
        val remove = action("Удалить", true)
        compose.runOnIdle { remove(); remove() }
        await { held.count == 0L }
        settle()
        assertEquals(1, count("DELETE"))
        release.countDown()
        finishedDelete()
    }

    @Test fun duplicateCreateBeforeNextFrameSendsOnce() {
        exists = false
        heldMethod = "POST"
        mount()
        val add = action("Следить за маршрутом")
        compose.runOnIdle { add(); add() }
        await { held.count == 0L }
        settle()
        assertEquals(1, count("POST"))
        release.countDown()
        await { shown(row) }
    }

    @Test fun unavailableCreatePreservesFormAndAllowsExplicitRetry() {
        exists = false
        createCode = 503
        mount()
        invoke(action("Следить за маршрутом"))
        await { shown("Подписка не появилась. Попробуй ещё раз.") }
        assertEquals(1, count("POST"))
        assertEquals(2, count("GET"))
        compose.onNodeWithText("Откуда").assertExists()
        assertTrue(shown("Сибай"))
        assertTrue(shown("Уфа"))
        assertFalse(shown(row))
        createCode = 200
        invoke(action("Следить за маршрутом"))
        await { shown(row) }
        assertEquals(2, count("POST"))
    }

    private fun mountInline(
        initial: String = "Следить за маршрутом",
        route: NearbyWatchRoute = NearbyWatchRoute("Сибай", "Уфа", null),
        lang: AppLanguage = AppLanguage.Ru,
    ) {
        compose.setContent {
            val owner = ApiClient.sessionChanges.collectAsState().value
            CompositionLocalProvider(LocalAppLanguage provides lang) {
                YuldashTheme {
                    if (mounted.value) key(owner) {
                        NearbyWatchButton(route,
                            owner, accepts = { mounted.value }, onOpen = { error("Unexpected route watch navigation") })
                    }
                }
            }
        }
        await {
            compose.onAllNodes(hasText(initial) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun pressInline(text: String) = compose.onNode(hasText(text) and hasClickAction()).performClick()

    private fun checkSavedRouteLabel(lang: AppLanguage, stop: String, label: String) {
        mountInline(stop, NearbyWatchRoute("  сИбАй ", " уфа  ", null), lang)
        compose.onNodeWithText(label).assertExists()
        assertEquals(1, count("GET"))
        assertEquals(0, count("POST"))
        assertEquals(0, count("DELETE"))
    }

    @Test fun inlineShowsSavedPlaceNamesInRussian() =
        checkSavedRouteLabel(AppLanguage.Ru, "Не следить", "Следим · Сибай → Уфа")

    @Test fun inlineShowsSavedPlaceNamesInBashkir() =
        checkSavedRouteLabel(AppLanguage.Ba, "Күҙәтмәҫкә", "Күҙәтәбеҙ · Сибай → Уфа")

    @Test fun inlineCreateNotConfirmedAfterSuccessfulRead() {
        exists = false
        createCode = 503
        mountInline()
        pressInline("Следить за маршрутом")
        await { count("GET") == 2 }
        settle()
        assertTrue(shown("Изменение подписки не подтвердилось. Попробуй ещё раз."))
        assertFalse(exists)
        assertEquals(1, count("POST"))
    }

    @Test fun inlineDeleteNotConfirmedAfterSuccessfulRead() {
        deletion = "unavailable"
        mountInline("Не следить")
        pressInline("Не следить")
        await { count("GET") == 2 }
        settle()
        assertTrue(shown("Изменение подписки не подтвердилось. Попробуй ещё раз."))
        assertTrue(shown("Не следить"))
        assertEquals(1, count("DELETE"))
    }

    @Test fun inlineLostCreateReplyUsesReadWithoutDuplicateMutation() {
        exists = false
        createCode = 503
        commitCreateWithoutReply = true
        mountInline()
        pressInline("Следить за маршрутом")
        await { shown("Не следить") }
        assertEquals(1, count("POST"))
        assertEquals(2, count("GET"))
        assertFalse(shown("Изменение подписки не подтвердилось. Попробуй ещё раз."))
    }

    @Test fun inlineBadReadKeepsOutcomePendingUntilValidRead() {
        exists = false
        createCode = 503
        mountInline()
        brokenList = "{}"
        pressInline("Следить за маршрутом")
        await { count("GET") == 2 && shown("Повторить") }
        assertFalse(shown("Следить за маршрутом"))
        brokenList = "[{}]"
        pressInline("Повторить")
        await { count("GET") == 3 && shown("Повторить") }
        assertFalse(shown("Следить за маршрутом"))
        brokenList = null
        pressInline("Повторить")
        await { shown("Изменение подписки не подтвердилось. Попробуй ещё раз.") }
        assertEquals(1, count("POST"))
        assertEquals(4, count("GET"))
    }

    @Test fun inlineLateCreateOutcomeCannotAffectReplacementLogin() {
        exists = false
        createCode = 503
        commitCreateWithoutReply = true
        heldMethod = "POST"
        mountInline()
        pressInline("Следить за маршрутом")
        await { held.count == 0L }
        compose.runOnIdle { ApiClient.saveToken(ownerB) }
        await { count("GET", ownerB) == 1 && shown("Следить за маршрутом") }
        release.countDown()
        await { exists }
        settle()
        assertFalse(shown("Не следить"))
        assertFalse(shown("Изменение подписки не подтвердилось. Попробуй ещё раз."))
        assertEquals(1, count("POST", ownerA))
        assertEquals(0, count("POST", ownerB))
        assertEquals(1, count("GET", ownerB))
    }

    @Test fun routeWatchReplyCannotCoerceIdentity() = runBlocking {
        val required = """{"id":7,"from_city":"Сибай","to_city":"Уфа","direction":"forward","watch_kind":"rides"}"""
        brokenList = """{"items":[]}"""
        assertTrue(ApiClient.getRouteWatches().isFailure)
        val malformed = listOf(
            required.replace("\"id\":7", "\"id\":7.9"),
            required.replace("\"id\":7", "\"id\":\"7\""),
            required.replace("\"Сибай\"", "42"),
            required.replace("\"forward\"", "\"unknown\""),
            required.replace("\"rides\"", "\"other\""),
            required.replace("\"forward\"", "null"),
            required.replace("\"rides\"", "null"),
            required.dropLast(1) + ",\"watch_date\":\"2030-02-30\"}",
            required.dropLast(1) + ",\"watch_date\":\"2030-02-30T19:00:00\"}",
            required.dropLast(1) + ",\"watch_date\":\"2030-02-28T24:00:00\"}",
            required.replace("\"direction\":\"forward\"", "\"direction\":\"forward\",\"watch_date\":5"),
        )
        for (row in malformed) {
            brokenList = "[$row]"
            assertTrue("Invalid subscription identity was accepted: $row", ApiClient.getRouteWatches().isFailure)
        }
    }

    private fun retainedCannotSend(method: String, beforeNextFrame: Boolean = true, change: () -> Unit) {
        mount()
        val retained = if (method == "DELETE") action("Удалить", true) else action("Следить за маршрутом")
        if (beforeNextFrame) compose.runOnIdle { change(); retained() }
        else {
            compose.runOnIdle { change() }
            compose.waitForIdle()
            invoke(retained)
        }
        settle()
        assertEquals(0, count(method))
    }
    @Test fun retainedDeleteCannotUseReplacementLogin() = retainedCannotSend("DELETE") { ApiClient.saveToken(ownerB) }
    @Test fun retainedCreateCannotUseReplacementLogin() = retainedCannotSend("POST") { ApiClient.saveToken(ownerB) }
    @Test fun retainedDeleteCannotUseGuest() = retainedCannotSend("DELETE") { ApiClient.logout() }
    @Test fun retainedCreateCannotUseGuest() = retainedCannotSend("POST") { ApiClient.logout() }
    @Test fun retainedDeleteCannotRunAfterLeavingScreen() = retainedCannotSend("DELETE", false) { mounted.value = false }
    @Test fun retainedCreateCannotRunAfterLeavingScreen() = retainedCannotSend("POST", false) { mounted.value = false }
    @Test fun disposedDeleteCannotUseRemountedScreen() = retainedCannotSend("DELETE", false) { slot.value++ }

    @Test fun heldListCannotDisplayPreviousAccountRows() {
        heldMethod = "GET"
        mount(ready = false)
        await { held.count == 0L }
        compose.runOnIdle { ApiClient.saveToken(ownerB) }
        await { count("GET", ownerB) == 1 }
        release.countDown()
        await { shown("Пока нет подписок") }
        settle()
        assertFalse(shown(row))
        assertNull(ShadowToast.getTextOfLatestToast())
    }

    @Test fun heldDeleteFailureDoesNotPolluteNextAccount() {
        heldMethod = "DELETE"
        deletion = "unavailable"
        mount()
        invoke(action("Удалить", true))
        await { held.count == 0L }
        compose.runOnIdle { ApiClient.saveToken(ownerB) }
        await { shown("Пока нет подписок") }
        release.countDown()
        settle()
        assertFalse(shown(row))
        assertFalse(shown("Не получилось удалить подписку"))
        assertNull(ShadowToast.getTextOfLatestToast())
        assertEquals(0, count("DELETE", ownerB))
    }

    @Test fun heldCreateSuccessDoesNotClearNextAccountFormOrToast() {
        exists = false
        heldMethod = "POST"
        mount()
        invoke(action("Следить за маршрутом"))
        await { held.count == 0L }
        compose.runOnIdle { ApiClient.saveToken(ownerB) }
        await { count("GET", ownerB) == 1 }
        release.countDown()
        settle()
        assertFalse(shown(row))
        assertTrue(shown("Сибай"))
        assertTrue(shown("Уфа"))
        assertNull(ShadowToast.getTextOfLatestToast())
        assertEquals(0, count("POST", ownerB))
    }

    @Test fun retainedListRetryCannotLoadNextAccountAgain() {
        getCode = 503
        mount()
        val retry = action("Повторить")
        getCode = 200
        compose.runOnIdle { ApiClient.saveToken(ownerB) }
        await { shown("Пока нет подписок") }
        val before = count("GET", ownerB)
        invoke(retry)
        settle()
        assertEquals(before, count("GET", ownerB))
    }
}
