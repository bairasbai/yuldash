package com.yuldash.app

import android.app.Application
import android.content.Intent
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.performClick
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.SnapshotWiringFixture
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.Base64
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w500dp-h1100dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
internal class DriverBankRecipientWidgetTest : SnapshotWiringFixture() {
    @get:Rule val compose = createComposeRule()

    private fun awaitButton(label: String) = (hasText(label) and hasClickAction() and isEnabled()).also { button ->
        compose.waitUntil(15_000) {
            compose.mainClock.advanceTimeBy(50)
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            Snapshot.sendApplyNotifications()
            compose.onAllNodes(button).fetchSemanticsNodes().isNotEmpty()
        }
    }

    @Test fun returningFromBrowserReadsCaptureThenRequiresSeparateConsent() {
        val sid = "c".repeat(64)
        val claims = JSONObject().put("sub", "7").put("sid", sid).toString()
        val payload = Base64.getUrlEncoder().withoutPadding().encodeToString(claims.toByteArray(Charsets.UTF_8))
        ApiClient.saveToken("e30.$payload.synthetic")
        val generation = ApiClient.queueSessionGeneration()
        val base = "/driver/bank-recipient"
        val setupId = "a".repeat(32)
        val version = "b".repeat(32)
        val ticket = "g".repeat(160)
        val captured = AtomicBoolean(false)
        val confirmed = AtomicBoolean(false)
        val changed = AtomicInteger()
        handler = { request ->
            val receipt = JSONObject().put("version", version)
            when (request.method to request.path) {
                "GET" to base -> MockResponse().setBody(JSONObject()
                    .put("state", if (confirmed.get()) "configured" else "unconfigured")
                    .put("version", if (confirmed.get()) version else JSONObject.NULL)
                    .put("can_revoke", confirmed.get()).toString())
                "POST" to "$base/setup/widget" -> MockResponse().setBody(JSONObject().put("setup_id", setupId)
                    .put("version", JSONObject.NULL).put("mode", "yookassa_test").put("expires_at", "2030-01-01T00:00:00Z")
                    .put("ticket", ticket).toString())
                "GET" to "$base/setup/$setupId/widget" -> MockResponse().setBody(JSONObject()
                    .put("capture_ready", captured.get() && !confirmed.get())
                    .put("confirmation", if (confirmed.get()) receipt else JSONObject.NULL).toString())
                "POST" to "$base/setup/$setupId/widget-confirm" -> {
                    confirmed.set(true)
                    MockResponse().setBody(receipt.toString())
                }
                else -> defaultResponse(request)
            }
        }
        val owner = object : LifecycleOwner {
            override val lifecycle: LifecycleRegistry = LifecycleRegistry.createUnsafe(this)
        }
        compose.runOnUiThread { owner.lifecycle.currentState = Lifecycle.State.RESUMED }
        compose.setContent {
            YuldashTheme {
                CompositionLocalProvider(LocalLifecycleOwner provides owner, LocalAppLanguage provides AppLanguage.Ru) {
                    DriverBankRecipientCard(generation) { changed.incrementAndGet() }
                }
            }
        }
        compose.onNode(awaitButton("Подключить тестовый реквизит")).performClick()
        compose.onNode(awaitButton("Открыть окно реквизита")).performClick()
        val launched = Shadows.shadowOf(context.applicationContext as Application).nextStartedActivity
        assertEquals(Intent.ACTION_VIEW, launched.action)
        assertEquals("$base/widget-page", launched.data?.path)
        assertNull(launched.data?.query)
        assertTrue(launched.data?.fragment.orEmpty().contains("ticket=$ticket"))
        assertTrue(launched.data?.fragment.orEmpty().contains("mode=yookassa_test"))
        compose.onNode(hasText("Подтвердить реквизит")).assertDoesNotExist()

        compose.runOnIdle {
            owner.lifecycle.handleLifecycleEvent(Lifecycle.Event.ON_PAUSE)
            captured.set(true)
            owner.lifecycle.handleLifecycleEvent(Lifecycle.Event.ON_RESUME)
        }
        val confirm = awaitButton("Подтвердить реквизит")
        assertTrue(requests.none { it.path?.endsWith("/widget-confirm") == true })
        compose.onNode(confirm).performClick()
        compose.waitUntil(15_000) { requests.count { it.path?.endsWith("/widget-confirm") == true } == 1 }
        val command = requests.single { it.path?.endsWith("/widget-confirm") == true }
        val body = JSONObject(command.body.clone().readUtf8())
        assertEquals(setOf("consent"), body.keys().asSequence().toSet())
        assertTrue(body.getBoolean("consent"))
        awaitButton("Заменить тестовый реквизит")
        assertEquals(1, changed.get())
    }

    @Test fun receiptSettingsRequireFreshConsentAfterRecipientChangeAndRecoverALostReply() {
        ApiClient.saveToken("synthetic-pay-settings-session")
        val generation = ApiClient.queueSessionGeneration()
        val first = "a".repeat(32)
        val second = "b".repeat(32)
        val version = AtomicReference(first)
        val saved = AtomicBoolean(false)
        val revision = mutableIntStateOf(0)
        val path = "/driver/pay-settings"
        val checkbox = "Принимать тестовую оплату картой"
        handler = { request ->
            when (request.method to request.path) {
                "GET" to path -> MockResponse().setBody(JSONObject()
                    .put("methods", if (saved.get()) JSONArray().put("cash") else JSONArray())
                    .put("updated_at", if (saved.get()) "2030-01-01T10:00:00Z" else JSONObject.NULL)
                    .put("accepts_card", saved.get()).put("card_test_mode", true)
                    .put("card_switch_on", true).put("card_blockers", JSONArray())
                    .put("card_recipient_version", version.get()).toString())
                "PUT" to path -> {
                    saved.set(true)
                    MockResponse().setResponseCode(503)
                }
                else -> defaultResponse(request)
            }
        }
        compose.setContent {
            YuldashTheme {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                    DriverPaySettingsCard(generation, revision.intValue)
                }
            }
        }
        compose.onNode(awaitButton("Наличными")).performClick()
        compose.onNode(awaitButton(checkbox)).performClick()
        compose.runOnIdle {
            version.set(second)
            revision.intValue++
        }
        compose.onNode(awaitButton(checkbox)).assertIsOff()
        compose.onNode(awaitButton("Наличными")).assertIsOn()
        compose.onNode(awaitButton(checkbox)).performClick()
        compose.onNode(awaitButton("Сохранить")).performClick()
        compose.waitUntil(15_000) {
            compose.mainClock.advanceTimeBy(50)
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            Snapshot.sendApplyNotifications()
            compose.onAllNodes(hasText("Способы оплаты сохранены.")).fetchSemanticsNodes().isNotEmpty()
        }
        val request = requests.single { it.method == "PUT" && it.path == path }
        val body = JSONObject(request.body.clone().readUtf8())
        assertEquals(second, body.getString("expected_recipient_version"))
        assertTrue(body.getBoolean("accepts_card"))
        assertEquals("cash", body.getJSONArray("methods").getString(0))
    }
}
