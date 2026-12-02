package com.yuldash.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasAnyDescendant
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasScrollAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.createRouteWatch
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.HttpURLConnection
import java.net.URL

/** Paired with tools/rideshare_e2e/android-route-watch.py on a disposable local stand. */
@RunWith(AndroidJUnit4::class)
class RouteWatchLiveInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    private var ownsSession = false

    @After fun signOutTestAccount() {
        if (ownsSession) ApiClient.logout()
    }

    private fun localJson(url: String, body: JSONObject? = null): String {
        val connection = URL(url).openConnection() as HttpURLConnection
        try {
            connection.connectTimeout = 10000
            connection.readTimeout = 10000
            connection.instanceFollowRedirects = false
            if (body != null) {
                connection.requestMethod = "POST"
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", "application/json")
                connection.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            }
            assertEquals(200, connection.responseCode)
            return connection.inputStream.bufferedReader().use { it.readText() }
        } finally {
            connection.disconnect()
        }
    }

    @Test fun recoverCreateAndDelete() {
        val args = InstrumentationRegistry.getArguments()
        assumeTrue(args.getString("routeWatchLive") == "local")
        val run = requireNotNull(args.getString("run"))
        val trial = requireNotNull(args.getString("trial"))
        require(trial.matches(Regex("[0-9a-f]{16}")))
        val phone = requireNotNull(args.getString("phone"))
        val mode = requireNotNull(args.getString("failure"))
        val language = requireNotNull(args.getString("language"))
        require(run.matches(Regex("[0-9a-f]{32}")) && phone.matches(Regex("\\+79999[0-9]{6}")))
        require(mode in setOf("before", "after") && language in setOf("ru", "ba"))
        val surface = requireNotNull(args.getString("surface"))
        require(surface in setOf("inline", "list"))
        val full = surface == "list"
        val api = "http://127.0.0.1:8000"
        assertTrue(BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        assertEquals(api, BuildConfig.YULDASH_API_BASE_URL)
        assertNull(ApiClient.testBaseUrl)
        val proof = JSONObject(localJson("$api/__qa/stand"))
        assertEquals(run, proof.getString("run_id"))
        assertEquals("blocked", proof.getString("external"))
        assertEquals("mock", proof.getString("sms"))
        assertFalse(ApiClient.isLoggedIn())
        runBlocking {
            ApiClient.features().getOrThrow()
            val otp = JSONObject(localJson("$api/auth/request-code", JSONObject().put("phone", phone).put("channel", "sms")))
            ApiClient.verifyCode(phone, otp.getString("dev_code"), "QA").getOrThrow()
            ownsSession = true
            ApiClient.createRouteWatch("Сибай", "Акъяр").getOrThrow()
        }

        val mounted = mutableStateOf(true)
        val owner = ApiClient.queueSessionGeneration()
        val ba = language == "ba"
        val follow = if (ba) "Маршрутты күҙәтергә" else "Следить за маршрутом"
        val unwatch = if (ba) "Күҙәтмәҫкә" else "Не следить"
        val active = if (ba) "Күҙәтәбеҙ · Уфа → Баймак" else "Следим · Уфа → Баймак"
        val unconfirmed = if (ba) "Яҙылыуҙың үҙгәреүе раҫланманы. Тағы бер тапҡыр ҡара."
            else "Изменение подписки не подтвердилось. Попробуй ещё раз."
        val inputRoute = mutableStateOf(NearbyWatchRoute("Уфа", "Баймак", null))
        val target = "Уфа  →  Баймак"
        val neighbor = "Сибай  →  Акъяр"
        val remove = if (ba) "Юйыу" else "Удалить"
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides if (ba) AppLanguage.Ba else AppLanguage.Ru) {
                if (mounted.value && full) RouteWatchesScreen({}, "Уфа", "Баймак")
                else if (mounted.value) NearbyWatchButton(inputRoute.value, owner, { true }) {
                    fail("An authenticated route should stay on the results screen")
                }
            }
        }
        fun scrollTo(matcher: SemanticsMatcher) =
            compose.onNode(hasScrollAction()).performScrollToNode(matcher)
        fun visible(matcher: SemanticsMatcher) {
            compose.waitUntil(90000) {
                if (full) runCatching { scrollTo(matcher) }
                compose.onAllNodes(matcher).fetchSemanticsNodes().size == 1
            }
        }
        fun followButton() {
            visible(hasText(follow) and isEnabled())
            compose.onNodeWithText(follow).performClick()
        }
        val rowDelete = hasContentDescription(remove) and isEnabled() and
            hasAnyAncestor(hasAnyDescendant(hasText(target)) and !hasAnyDescendant(hasText(neighbor)))
        fun removeButton() {
            if (full) {
                visible(hasText(target))
                compose.onNode(rowDelete).performClick()
            } else {
                visible(hasText(unwatch) and isEnabled())
                compose.onNodeWithText(unwatch).performClick()
            }
        }
        fun state(saved: Boolean) {
            if (full) {
                visible(hasText(if (saved) target else neighbor))
                if (!saved) {
                    compose.waitUntil(90000) {
                        runCatching { scrollTo(hasText(target)) }.isFailure
                    }
                }
            } else if (saved) {
                visible(hasText(unwatch) and isEnabled())
                visible(hasText(active))
            } else {
                visible(hasText(follow) and isEnabled())
            }
        }
        fun reopen(saved: Boolean) {
            compose.runOnIdle { mounted.value = false }
            compose.waitForIdle()
            compose.runOnIdle {
                if (!full && saved) inputRoute.value = NearbyWatchRoute("уфа", "баймак", null)
                mounted.value = true
            }
            state(saved)
        }
        // The host reads SQLite and the wire while the UI waits at each boundary.
        fun checkpoint(stage: String) {
            InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply { putString("watchStage", stage) })
            val tag = "$trial-$stage"
            compose.waitUntil(60000) {
                val events = JSONArray(localJson("http://127.0.0.1:8099/log"))
                (0 until events.length()).any {
                    val e = events.getJSONObject(it)
                    e.optString("method") == "CONTROL" && e.optString("fault") == tag
                }
            }
        }

        state(false)
        checkpoint("initial")
        followButton()
        if (mode == "before") {
            visible(hasText(if (!full) unconfirmed else if (ba) "Яҙылыу күренмәне. Тағы бер тапҡыр ҡара."
                else "Подписка не появилась. Попробуй ещё раз."))
            reopen(false)
            checkpoint("create_retry")
            followButton()
        }
        state(true)
        checkpoint("created")
        reopen(true)
        checkpoint("created_reopened")
        removeButton()
        if (mode == "before") {
            visible(hasText(if (!full) unconfirmed else if (ba) "Яҙылыу ҡалды. Уны тағы бер тапҡыр юйып ҡара."
                else "Подписка осталась. Попробуй удалить её ещё раз."))
            reopen(true)
            checkpoint("delete_retry")
            removeButton()
        }
        state(false)
        checkpoint("deleted")
        reopen(false)
        checkpoint("deleted_reopened")
    }
}
