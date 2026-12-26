package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.click
import com.yuldash.app.ui.theme.YuldashTheme
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import java.net.InetAddress
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class TaxiPassengerCashInstrumentedTest {
    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    @Test
    fun cashWorksWithOnlineOffInBothLanguagesAndThemes() = withReceipt(online = false) { fixture ->
        var orderId = 701
        for (language in AppLanguage.entries) for (dark in listOf(false, true)) {
            val activeId = orderId++
            composeRule.runOnIdle { fixture.screen.value = Screen(activeId, language, dark) }
            val ru = language == AppLanguage.Ru
            val cash = if (ru) "Оплатил наличными" else "Наличный менән түләнем"
            awaitText(cash)
            composeRule.onNodeWithTag("pay_online_submit").assertDoesNotExist()
            composeRule.onNodeWithText(cash).performScrollTo().performClick()
            awaitText(if (ru) "Наличными · Оплачено" else "Наличный менән · Түләнгән")
            composeRule.onNodeWithText(cash).assertDoesNotExist()
            assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(activeId))
            assertEquals(2, fixture.receiptReads[activeId]?.get())
        }
    }

    @Test
    fun cashDoubleTapBlocksOnlineUntilReceiptConfirms() {
        val finish = CountDownLatch(1)
        withReceipt(online = true, pay = {
            check(finish.await(10, TimeUnit.SECONDS))
            json("""{"status":"paid","method":"cash"}""")
        }) { fixture ->
            try {
                awaitText("Оплатить онлайн")
                composeRule.onNodeWithText(CASH).performScrollTo().performTouchInput {
                    click()
                    click()
                }
                composeRule.onNodeWithTag("pay_online_submit").performScrollTo().assertIsNotEnabled()
                composeRule.waitUntil(5_000) { fixture.methodsFor(701).isNotEmpty() }
                assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(701))
            } finally {
                finish.countDown()
            }
            awaitText("Наличными · Оплачено")
            assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(701))
        }
    }

    @Test
    fun alreadyPaidUsesCardFromReceiptEvenIfPostClaimsCash() =
        withReceipt(
            pay = { json("""{"status":"already_paid","method":"cash"}""") },
            afterPayment = { id, _ -> receipt(id, paid = true, method = "card") },
        ) { fixture ->
            tapCash()
            awaitText("Картой · Оплачено")
            composeRule.onNodeWithText("Наличными · Оплачено").assertDoesNotExist()
            assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(701))
        }

    @Test
    fun providerPaymentInReceiptIsShownAsOnline() =
        withReceipt(
            pay = { json("""{"status":"already_paid","method":"yookassa"}""") },
            afterPayment = { id, _ -> receipt(id, paid = true, method = "yookassa") },
        ) { fixture ->
            tapCash()
            awaitText("Онлайн · Оплачено")
            composeRule.onNodeWithText("Наличными · Оплачено").assertDoesNotExist()
            assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(701))
        }

    @Test
    fun timeoutAfterCommitReadsReceiptWithoutSecondPost() =
        withReceipt(pay = { MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE) }) { fixture ->
            tapCash()
            awaitText("Наличными · Оплачено")
            assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(701))
            assertEquals(2, fixture.receiptReads[701]?.get())
        }

    @Test
    fun failedReceiptReadCanBeRetriedWithoutSecondPost() =
        withReceipt(afterPayment = { id, read ->
            if (read == 2) json("{}").setResponseCode(500) else receipt(id, paid = true)
        }) { fixture ->
            tapCash()
            awaitText("Проверить чек")
            composeRule.onNodeWithText(CASH).performScrollTo().assertIsNotEnabled()
            composeRule.onNodeWithText("Проверить чек").performScrollTo().performClick()
            awaitText("Наличными · Оплачено")
            assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(701))
            assertEquals(3, fixture.receiptReads[701]?.get())
        }

    @Test
    fun pendingCardAndLocalCancellationKeepCashBlocked() =
        withReceipt(
            online = true,
            pay = { json("""{"status":"pending","payment_id":41}""") },
            afterPayment = { id, read -> receipt(id, cashAvailable = read < 3) },
        ) { fixture ->
            awaitText("Оплатить онлайн")
            composeRule.onNodeWithTag("pay_online_submit").performScrollTo().performClick()
            awaitText("Ждём подтверждения оплаты")
            composeRule.onNodeWithText(CASH).performScrollTo().assertIsNotEnabled()
            composeRule.onNodeWithText("Выбрать другой способ").assertDoesNotExist()
            composeRule.onNodeWithText("Проверить чек").performScrollTo().performClick()
            awaitText("Проверить чек")
            composeRule.onNodeWithText(CASH).performScrollTo().assertIsNotEnabled()
            composeRule.onNodeWithText("Проверить оплату").performScrollTo().performClick()
            awaitText("Проверь онлайн-оплату перед расчётом наличными.")
            composeRule.onNodeWithText(CASH).assertDoesNotExist()
            assertEquals(listOf("card"), fixture.methodsFor(701))
            assertEquals(3, fixture.receiptReads[701]?.get())
        }

    @Test
    fun nonPassengerAndZeroAmountDoNotOfferCashMark() = withReceipt(
        beforePayment = { id, _ -> receipt(id, role = if (id == 701) "driver" else "passenger", amountKop = 0) },
    ) { fixture ->
        awaitText("Наличные получил")
        composeRule.onNodeWithText(CASH).assertDoesNotExist()
        composeRule.runOnIdle { fixture.screen.value = Screen(702, AppLanguage.Ru, false) }
        composeRule.waitUntil(5_000) { fixture.receiptReads[702]?.get() == 1 }
        awaitText("Поездка завершена")
        composeRule.onNodeWithText(CASH).assertDoesNotExist()
        assertEquals(emptyList<String>(), fixture.methodsFor(702))
    }

    @Test
    fun onlineUnavailableRechecksReceiptAndAllowsCashWhenServerConfirms() {
        val attempts = AtomicInteger()
        withReceipt(
            online = true,
            pay = {
                if (attempts.incrementAndGet() == 1) json("{}").setResponseCode(503)
                else json("""{"status":"paid","method":"cash"}""")
            },
            afterPayment = { id, read -> receipt(id, paid = read == 3) },
        ) { fixture ->
            awaitText("Оплатить онлайн")
            composeRule.onNodeWithTag("pay_online_submit").performScrollTo().performClick()
            composeRule.waitUntil(10_000) {
                composeRule.onAllNodes(hasText(CASH) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
            }
            composeRule.onNodeWithText(CASH).performScrollTo().assertIsEnabled().performClick()
            awaitText("Наличными · Оплачено")
            assertEquals(listOf("card", CASH_COMMAND), fixture.methodsFor(701))
            assertEquals(3, fixture.receiptReads[701]?.get())
        }
    }

    @Test
    fun olderServerDoesNotOfferCashMark() = withReceipt(
        beforePayment = { id, _ -> receipt(id, cashAvailable = null) },
    ) { fixture ->
        awaitText("Поездка завершена")
        composeRule.onNodeWithText(CASH).assertDoesNotExist()
        assertEquals(emptyList<String>(), fixture.methodsFor(701))
    }

    @Test
    fun olderPaymentNodeCannotTriggerUnguardedCashFallback() = withReceipt(
        pay = { json("{}").setResponseCode(400) },
        afterPayment = { id, _ -> receipt(id, cashAvailable = null) },
    ) { fixture ->
        tapCash()
        awaitText("Оплата пока не подтверждена.")
        composeRule.onNodeWithText("Проверить чек").performScrollTo().performClick()
        composeRule.waitUntil(10_000) { fixture.receiptReads[701]?.get() == 3 }
        composeRule.onNodeWithText(CASH).performScrollTo().assertIsNotEnabled()
        composeRule.onNodeWithText("Наличными · Оплачено").assertDoesNotExist()
        assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(701))
    }

    @Test
    fun openOnlineAttemptOffersOnlyReceiptCheckUntilAvailabilityChanges() = withReceipt(
        beforePayment = { id, read -> receipt(id, cashAvailable = read > 1) },
    ) { fixture ->
        awaitText("Проверь онлайн-оплату перед расчётом наличными.")
        composeRule.onNodeWithText(CASH).assertDoesNotExist()
        composeRule.onNodeWithText("Проверить чек").performScrollTo().performClick()
        awaitText(CASH)
        assertEquals(emptyList<String>(), fixture.methodsFor(701))
        assertEquals(2, fixture.receiptReads[701]?.get())
    }

    @Test
    fun onlineAttemptDoesNotOfferDirectPaymentInEitherLanguage() = withReceipt(
        online = true,
        beforePayment = { id, _ -> receipt(id, cashAvailable = false) },
    ) { fixture ->
        for (language in AppLanguage.entries) {
            composeRule.runOnIdle { fixture.screen.value = Screen(701, language, false) }
            val ru = language == AppLanguage.Ru
            awaitText(
                if (ru) "Проверь онлайн-оплату перед расчётом наличными."
                else "Наличный менән иҫәпләшер алдынан онлайн түләүҙе тикшер.",
            )
            composeRule.waitUntil(10_000) {
                composeRule.onAllNodesWithTag("pay_online_submit").fetchSemanticsNodes().isNotEmpty()
            }
            composeRule.onNodeWithText(
                if (ru) "Наличными или переводом напрямую — тоже можно, как договорились."
                else "Нәҡзләй йәки туранан-тура күсереп тә була — нисек һөйләшкәнһегеҙ.",
            ).assertDoesNotExist()
        }
        assertEquals(emptyList<String>(), fixture.methodsFor(701))
    }

    @Test
    fun guardConflictReadsReceiptAndHidesCashWhileOnlinePaymentIsOpen() = withReceipt(
        pay = { json("""{"detail":{"code":"taxi_online_payment_open","ru":"Проверь оплату"}}""").setResponseCode(409) },
        afterPayment = { id, _ -> receipt(id, cashAvailable = false) },
    ) { fixture ->
        tapCash()
        awaitText("Проверь онлайн-оплату перед расчётом наличными.")
        composeRule.onNodeWithText(CASH).assertDoesNotExist()
        composeRule.onNodeWithText("Проверить чек").performScrollTo().performClick()
        awaitText("Проверь онлайн-оплату перед расчётом наличными.")
        composeRule.waitUntil(5_000) { fixture.receiptReads[701]?.get() == 3 }
        assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(701))
    }

    @Test
    fun olderReceiptNodeDoesNotClearKnownOnlineConflict() = withReceipt(
        online = true,
        pay = { json("""{"detail":{"code":"taxi_online_payment_open","ru":"Проверь оплату"}}""").setResponseCode(409) },
        afterPayment = { id, read -> receipt(id, cashAvailable = if (read == 2) null else false) },
    ) { fixture ->
        tapCash()
        awaitText("Оплата пока не подтверждена.")
        composeRule.onNodeWithText(CASH).assertIsNotEnabled()
        composeRule.onNodeWithText(
            "Наличными или переводом напрямую — тоже можно, как договорились.",
        ).assertDoesNotExist()
        composeRule.onNodeWithText("Проверить чек").performScrollTo().performClick()
        awaitText("Проверь онлайн-оплату перед расчётом наличными.")
        composeRule.onNodeWithText(CASH).assertDoesNotExist()
        assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(701))
    }

    @Test
    fun oldPaymentResponseCannotReachNewSession() {
        val started = CountDownLatch(1)
        val finish = CountDownLatch(1)
        withReceipt(timeoutMs = 12_000, pay = {
            started.countDown()
            check(finish.await(10, TimeUnit.SECONDS))
            json("""{"status":"paid","method":"cash"}""")
        }) { fixture ->
            try {
                tapCash()
                check(started.await(5, TimeUnit.SECONDS))
                composeRule.runOnIdle { ApiClient.saveToken("e30.eyJzdWIiOiIyMCJ9.fixture") }
            } finally {
                finish.countDown()
            }
            composeRule.onNodeWithText("Детали поездки").assertDoesNotExist()
            assertEquals(listOf(CASH_COMMAND), fixture.methodsFor(701))
            assertEquals(1, fixture.receiptReads[701]?.get())
        }
    }

    private fun tapCash() {
        awaitText(CASH)
        composeRule.onNodeWithText(CASH).performScrollTo().assertIsDisplayed().performClick()
    }

    private fun awaitText(text: String) {
        composeRule.waitUntil(10_000) {
            composeRule.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
        }
    }

    private data class Screen(val orderId: Int, val language: AppLanguage, val dark: Boolean)

    private class Fixture {
        val screen = mutableStateOf(Screen(701, AppLanguage.Ru, false))
        val receiptReads = java.util.concurrent.ConcurrentHashMap<Int, AtomicInteger>()
        val receiptCacheControls = CopyOnWriteArrayList<String?>()
        val payments = CopyOnWriteArrayList<Pair<Int, JSONObject>>()

        fun methodsFor(orderId: Int): List<String> =
            payments.filter { it.first == orderId }.map { it.second.getString("method") }

        fun assertOnlyPaymentMethodSent() {
            payments.forEach { (_, body) ->
                assertEquals(setOf("method"), body.keys().asSequence().toSet())
                check(body.getString("method") in setOf(CASH_COMMAND, "card", "sbp"))
            }
        }
    }

    private fun withReceipt(
        online: Boolean = false,
        timeoutMs: Int = if (online) 12_000 else 1_000,
        pay: () -> MockResponse = { json("""{"status":"paid","method":"cash"}""") },
        beforePayment: (Int, Int) -> MockResponse = { id, _ -> receipt(id) },
        afterPayment: (Int, Int) -> MockResponse = { id, _ -> receipt(id, paid = true) },
        block: (Fixture) -> Unit,
    ) {
        check(!BuildConfig.YULDASH_NATIVE_QA_PINNED_API)
        ApiClient.init(InstrumentationRegistry.getInstrumentation().targetContext)
        check(!ApiClient.isLoggedIn())
        val previousBase = ApiClient.testBaseUrl
        val previousTimeout = ApiClient.testRetryTimeoutMs
        val fixture = Fixture()
        val signedOut = CountDownLatch(1)
        MockWebServer().use { server ->
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.requestUrl?.pathSegments.orEmpty()
                    return when {
                        path == listOf("health") -> json("""{"payments":"${if (online) "on" else "off"}"}""")
                        path == listOf("auth", "logout") -> json("{}").also { signedOut.countDown() }
                        path == listOf("push", "unregister") -> json("{}")
                        path == listOf("payments", "41", "status") && request.method == "GET" ->
                            json("""{"status":"canceled","payment_id":41,"purpose":"ride"}""")
                        path.size == 4 && path.take(2) == listOf("instant", "orders") -> {
                            val id = path[2].toInt()
                            when {
                                path[3] == "tip" && request.method == "GET" -> json("{}")
                                path[3] == "receipt" && request.method == "GET" -> {
                                    fixture.receiptCacheControls.add(request.getHeader("Cache-Control"))
                                    val read = fixture.receiptReads.computeIfAbsent(id) { AtomicInteger() }.incrementAndGet()
                                    if (fixture.methodsFor(id).isEmpty()) beforePayment(id, read) else afterPayment(id, read)
                                }
                                path[3] == "pay" && request.method == "POST" -> {
                                    fixture.payments += id to JSONObject(request.body.readUtf8())
                                    pay()
                                }
                                else -> MockResponse().setResponseCode(404)
                            }
                        }
                        else -> MockResponse().setResponseCode(404)
                    }
                }
            }
            server.start(InetAddress.getByName("127.0.0.1"), 0)
            try {
                ApiClient.testBaseUrl = "http://127.0.0.1:${server.port}"
                check(ApiClient.apiBase() == ApiClient.testBaseUrl)
                ApiClient.testRetryTimeoutMs = timeoutMs
                ApiClient.saveToken("e30.eyJzdWIiOiIxOSJ9.fixture")
                composeRule.setContent {
                    val screen = fixture.screen.value
                    CompositionLocalProvider(LocalAppLanguage provides screen.language, LocalNightRide provides screen.dark) {
                        YuldashTheme(darkTheme = screen.dark) {
                            TaxiReceiptScreen(orderId = screen.orderId, onBack = {})
                        }
                    }
                }
                block(fixture)
                fixture.assertOnlyPaymentMethodSent()
                assertEquals(
                    List(fixture.receiptReads.values.sumOf { it.get() }) { "no-cache, no-store" },
                    fixture.receiptCacheControls.toList(),
                )
            } finally {
                try {
                    if (ApiClient.isLoggedIn()) {
                        ApiClient.logout()
                        check(signedOut.await(10, TimeUnit.SECONDS))
                    }
                } finally {
                    ApiClient.testRetryTimeoutMs = previousTimeout
                    ApiClient.testBaseUrl = previousBase
                }
            }
        }
    }

    private companion object {
        const val CASH = "Оплатил наличными"
        const val CASH_COMMAND = "cash_if_clear"

        fun receipt(
            id: Int,
            paid: Boolean = false,
            method: String = "cash",
            cashAvailable: Boolean? = !paid,
            role: String = "passenger",
            amountKop: Int = 12_300,
        ): MockResponse {
            val body = JSONObject()
                .put("order_id", id)
                .put("role", role)
                .put("paid", paid)
                .put("payment_method", method)
                .put("amount_kop", amountKop)
                .put("from_text", "А")
                .put("to_text", "Б")
                .put("rating_allowed", false)
            if (cashAvailable != null) body.put("cash_mark_available", cashAvailable)
            return json(body.toString())
        }

        fun json(body: String) = MockResponse().setHeader("Content-Type", "application/json").setBody(body)
    }
}
