package com.yuldash.app

import android.app.Application
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.MAX_OWNER_SETTLEMENT_KOP
import com.yuldash.app.data.SnapshotWiringFixture
import com.yuldash.app.data.parseOwnerSettlementKop
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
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
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w360dp-h1580dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
internal class OwnerBankTestPanelTest : SnapshotWiringFixture() {
    @get:Rule val compose = createComposeRule()

    private fun awaitText(label: String, press: Boolean = false) =
        (if (press) hasText(label) and hasClickAction() and isEnabled() else hasText(label)).also { matcher ->
            compose.waitUntil(15_000) {
                compose.mainClock.advanceTimeBy(50)
                Shadows.shadowOf(Looper.getMainLooper()).idle()
                Snapshot.sendApplyNotifications()
                compose.onAllNodes(matcher).fetchSemanticsNodes().isNotEmpty()
            }
        }

    @Test fun parsesExactKopecksAndRejectsOverflowAndExtraDecimals() {
        assertEquals(10_050L, parseOwnerSettlementKop("100,50", 10_050))
        assertEquals(10_001L, parseOwnerSettlementKop("100.01", 10_050))
        assertEquals(MAX_OWNER_SETTLEMENT_KOP, parseOwnerSettlementKop("90071992547409.91", MAX_OWNER_SETTLEMENT_KOP))
        for (value in listOf("0", "100.51", "1,005", "1e1", "NaN", "-10", "999999999999999999999999")) {
            assertNull(value, parseOwnerSettlementKop(value, 10_050))
        }
        assertEquals("90 071 992 547 409,91 ₽", kopToRub(MAX_OWNER_SETTLEMENT_KOP))
    }

    @Test fun keepsExactUnknownCommandAcrossRestartAndRetriesOnlyAfterARead() {
        val sid = "b".repeat(64)
        val claims = JSONObject().put("sub", "7").put("sid", sid).toString()
        val payload = Base64.getUrlEncoder().withoutPadding().encodeToString(claims.toByteArray(Charsets.UTF_8))
        ApiClient.saveToken("e30.$payload.synthetic")
        val generation = ApiClient.queueSessionGeneration()
        val route = "/admin/rideshare-bank"
        val bound = "a".repeat(64)
        val visible = mutableStateOf(true)
        val language = mutableStateOf(AppLanguage.Ru)
        val dark = mutableStateOf(false)
        val sent = AtomicInteger()
        val page = """
            {"test_scope":"$bound","items":[{"id":27,"detached":true,"blocked_reason":null,"refundable_kop":45000,
            "payable_kop":0,"active":null,"can_reauthorize":false,"can_cancel_unsent":false}],"before":null,"switches":null}
        """.trimIndent()
        handler = { request ->
            when {
                request.method == "GET" && request.path == "$route/checkouts" -> MockResponse().setBody(page)
                request.method == "GET" && request.path?.startsWith("$route/commands/") == true ->
                    MockResponse().setResponseCode(404)
                request.method == "POST" && request.path == "$route/checkouts/27/refunds" -> {
                    if (sent.incrementAndGet() == 1) MockResponse().setResponseCode(503)
                    else MockResponse().setBody(JSONObject().put("id", "b".repeat(32)).put("resource", "refunds")
                        .put("state", "queued").put("amount_kop", 1050).toString())
                }
                else -> defaultResponse(request)
            }
        }
        compose.setContent {
            YuldashTheme(darkTheme = dark.value) {
                CompositionLocalProvider(LocalAppLanguage provides language.value) {
                    if (visible.value) OwnerBankTestPanel(generation, onSupport = {})
                }
            }
        }
        compose.onNode(awaitText("Вернуть часть", press = true)).performClick()
        compose.onNode(hasSetTextAction()).performTextInput("10,50")
        compose.onNode(awaitText("Проверить сумму", press = true)).performClick()
        awaitText("Тестовый возврат · 10,50 ₽")
        compose.onNode(awaitText("Подтвердить", press = true)).performClick()
        awaitText("Повторить ту же команду", press = true)
        val first = requests.single { it.method == "POST" }
        assertEquals(bound, first.getHeader("X-Yuldash-Bank-Scope"))
        assertEquals(1050, JSONObject(first.body.clone().readUtf8()).getInt("amount_kop"))
        compose.runOnIdle { visible.value = false }
        compose.waitForIdle()
        compose.runOnIdle { visible.value = true }
        compose.onNode(awaitText("Повторить ту же команду", press = true)).performClick()
        awaitText("В очереди")
        val writes = requests.filter { it.method == "POST" }
        assertEquals(2, writes.size)
        assertEquals(writes[0].body.clone().readUtf8(), writes[1].body.clone().readUtf8())
        assertTrue(requests.filter { it.path?.startsWith("$route/commands/") == true }.size >= 3)
        assertTrue(requests.filter { it.path?.startsWith("$route/commands/") == true }
            .all { it.getHeader("X-Yuldash-Bank-Scope") == bound })
        for (ownerLanguage in listOf(AppLanguage.Ru, AppLanguage.Ba)) {
            for (darkMode in listOf(false, true)) {
                compose.runOnIdle {
                    language.value = ownerLanguage
                    dark.value = darkMode
                }
                val heading = if (ownerLanguage == AppLanguage.Ru) "Тестовые возвраты и выплаты"
                    else "Һынау кире ҡайтарыуҙары һәм түләүҙәре"
                val pause = if (ownerLanguage == AppLanguage.Ru) "Новые выплаты на паузе. Возвраты доступны."
                    else "Яңы түләүҙәр туҡтатылған. Кире ҡайтарыу мөмкин."
                awaitText(heading)
                awaitText(pause)
            }
        }
    }
}
