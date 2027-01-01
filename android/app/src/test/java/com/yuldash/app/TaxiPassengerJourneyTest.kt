package com.yuldash.app

import android.app.Application
import android.app.DatePickerDialog
import android.app.TimePickerDialog
import android.content.Context
import android.content.DialogInterface.BUTTON_POSITIVE
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.TaxiOrderAttempt
import com.yuldash.app.data.TaxiRouteDraft
import com.yuldash.app.data.TaxiStop
import okhttp3.mockwebserver.*
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowDialog
import org.robolectric.shadows.ShadowSystemClock
import java.time.Duration
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Real passenger UI/API; the HTTP fixture advances the other participant's statuses. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w411dp-h891dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiPassengerJourneyTest {
    @get:Rule val compose = createComposeRule()
    private val mounted = mutableStateOf(true)
    private lateinit var server: MockWebServer
    private val creates = CopyOnWriteArrayList<String>()
    private val estimates = CopyOnWriteArrayList<String>()
    private val ratings = CopyOnWriteArrayList<String>()
    private val polls = CopyOnWriteArrayList<String>()
    @Volatile private var status = "searching"
    @Volatile private var savedRating = 0
    @Volatile private var ratingResponseGate: CountDownLatch? = null
    private var rejectFirst = false
    @Volatile private var changedPrice = false
    @Volatile private var proposal = false
    private val consents = CopyOnWriteArrayList<String>()
    @Volatile private var nearbyPickupFixture = false
    @Volatile private var selectedReservationFixture = false
    @Volatile private var liveRideFixture = false
    @Volatile private var breakdownFixture = false
    @Volatile private var rebookAreaAvailable = true
    private val rebookAvailabilityChecks = CopyOnWriteArrayList<String>()
    private val replacementChecks = CopyOnWriteArrayList<String>()
    @Volatile private var loseReplacementReplies = false
    @Volatile private var rejectReplacementPriceOnce = false
    @Volatile private var committedReplacementKey: String? = null
    private val scheduledReplacements = CopyOnWriteArrayList<String>()
    @Volatile private var loseScheduledReply = false

    @Before fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
        LocationPrefs.lastLat = 54.735
        LocationPrefs.lastLng = 55.958
        LocationPrefs.sharingEnabled = false
        NavSignals.openTaxiReceipt.value = 0
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val path = request.requestUrl!!.encodedPath
                    return when {
                        path == "/instant/availability" -> {
                            if (request.requestUrl?.queryParameter("lat") == "54.744") {
                                rebookAvailabilityChecks.add(request.requestUrl!!.encodedQuery.orEmpty())
                                json("""{"enabled":$rebookAreaAvailable,"reason":"city_off","message":{"ru":"Зона пока закрыта"}}""")
                            } else json("""{"enabled":true}""")
                        }
                        path == "/instant/orders/mine" -> if (liveRideFixture) {
                            json("""{"items":[${otherActiveOrder()}]}""")
                        } else json("""{"items":[]}""")
                        path == "/instant/scheduled" -> json("""{"scheduled":[${order()}],"activated":[]}""")
                        path == "/places/saved" -> json("""{"items":[{"id":10,"kind":"home","label":"Дом","address":"Уфа, Ленина 10","lat":54.751,"lng":56.001}]}""")
                        path == "/places/recent" -> json("""{"items":[]}""")
                        path == "/instant/nearby-drivers" -> if (nearbyPickupFixture)
                            json("""{"drivers":[{"lat":54.737,"lng":55.957,"eta_min":3,"category":"standard"}]}""")
                            else json("""{"drivers":[]}""")
                        path == "/instant/estimate" -> {
                            val body = request.body.readUtf8()
                            estimates.add(body)
                            // Отличаем ответ с креслом от ещё видимого старого расчёта.
                            val tripMinutes = if (JSONObject(body).optJSONArray("options")?.optString(0) == "seat_1_4") 13 else 12
                            json("""{
                                "price":${if (changedPrice && creates.isNotEmpty()) 275 else 250},"distance_km":4.0,"eta_min":$tripMinutes,"pickup_eta_min":9,
                                "zone":"city","category":"standard","tariff_id":1,"pricing_version":"v2",
                                "pickup_wait_hint":{"minutes":7,"save_rub":60,"ru":"Машина освободится рядом через 7 мин","ba":"Машина 7 минуттан бушай"},
                                "options":[{"category":"standard","price":250,"open":true,"pickup_eta_min":2},{"category":"comfort","price":350,"open":true,"pickup_eta_min":7}]
                            }""")
                        }
                        path == "/instant/orders/close-attempt/v1" -> {
                            val key = JSONObject(request.body.readUtf8()).getString("request_key")
                            if (key != committedReplacementKey) json("""{"status":"closed","order_id":null}""")
                            else {
                                replacementChecks.add(key)
                                if (loseReplacementReplies) MockResponse().setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AFTER_REQUEST)
                                else json("""{"status":"committed","order_id":72}""")
                            }
                        }
                        path == "/instant/orders/attempt/v2" && request.method == "POST" -> {
                            val body = request.body.readUtf8()
                            creates.add(body)
                            val isReplacement = JSONObject(body).optDouble("from_lat") == 54.744
                            if (rejectReplacementPriceOnce && isReplacement) {
                                rejectReplacementPriceOnce = false
                                json("""{"detail":{"code":"price_changed"}}""", 409)
                            } else if (loseReplacementReplies && isReplacement) {
                                committedReplacementKey = JSONObject(body).getString("request_key")
                                MockResponse().setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AFTER_REQUEST)
                            } else if (changedPrice && creates.size == 1) json("""{"detail":{"code":"price_changed"}}""", 409)
                            else if (rejectFirst && creates.size == 1) json("""{"detail":"Тестовый временный отказ заказа"}""", 503)
                            else json(order(), 201)
                        }
                        path == "/instant/scheduled/v2" && request.method == "POST" && loseScheduledReply -> {
                            scheduledReplacements.add(request.body.readUtf8())
                            MockResponse().setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AFTER_REQUEST)
                        }
                        path == "/instant/orders/71/price-consent" && request.method == "POST" -> {
                            consents.add(request.body.readUtf8())
                            proposal = false
                            if (status == "scheduled") {
                                status = "searching"
                                json(order())
                            } else json("{}", 503)
                        }
                        path == "/instant/orders/71" -> {
                            polls.add(status)
                            json(if (selectedReservationFixture) JSONObject(order())
                                .put("scheduled_at", "2026-12-14T12:00:00Z").toString() else order())
                        }
                        path == "/instant/orders/72" && committedReplacementKey != null -> json(
                            JSONObject(order()).apply {
                                put("id", 72); put("status", if (status == "done") "searching" else status)
                                remove("early_finish_reason"); remove("breakdown_stop")
                            }.toString(),
                        )
                        path == "/instant/orders/72" && liveRideFixture -> json(otherActiveOrder())
                        path == "/instant/orders/71/rate" && request.method == "POST" -> {
                            ratings.add(request.body.readUtf8())
                            if (ratingResponseGate?.await(15, TimeUnit.SECONDS) == false) json("{}", 503)
                            else json("{}")
                        }
                        path == "/places/saved/10/used" || path == "/places/recent" -> json("{}")
                        else -> json("{}", 404)
                    }
                }
            }
            start()
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        LocationPrefs.lastLat = null
        LocationPrefs.lastLng = null
        LocationPrefs.sharingEnabled = false
        NavSignals.openTaxiReceipt.value = 0
        ApiClient.logout()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    private fun draftTitle(language: AppLanguage) = if (language == AppLanguage.Ru)
        "Сохранять черновик на этом устройстве" else "Ҡараламаны ошо ҡоролмала һаҡларға"

    @Test fun latePinLabelsCannotReplaceManualPointRepeatedPinOrNewSession() {
        val generation = ApiClient.queueSessionGeneration()
        val pickup = TaxiPinLabel(generation)
        val destination = TaxiPinLabel(generation)
        var from = "Точка на карте"
        var to = "Ручной выбор"
        val oldPickup = pickup.request { from = it }
        val oldDestination = destination.request { to = it }
        destination.invalidate()
        pickup.request { from = it }("Новый адрес")
        oldPickup("Старый адрес")
        oldDestination("Старое назначение")
        assertEquals("Новый адрес", from)
        assertEquals("Ручной выбор", to)
        to = "Точка на карте"
        destination.request { to = it }("")
        assertEquals("Точка на карте", to)
        val previousSession = pickup.request { from = it }
        ApiClient.logout()
        previousSession("Адрес прошлого входа")
        assertEquals("Новый адрес", from)
    }

    @Test fun routeDraftRestoresAndRepricesWithoutOrdering() {
        chooseAddress()
        compose.onNodeWithContentDescription("Детали заказа").performClick()
        val label = draftTitle(AppLanguage.Ru)
        val draft = compose.onNode(hasText(label) and hasRoleSwitch())
        draft.performScrollTo().assertIsOff().performClick().assertIsOn()
        compose.onNode(hasText("Нужно кресло, коляска, животное?") and hasClickAction())
            .performScrollTo().performClick()
        compose.onNode(hasText("Кресло 1–4") and SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Checkbox))
            .performScrollTo().performClick().assertIsSelected()
        compose.waitUntil(15000) {
            JSONObject(estimates.last()).optJSONArray("options")?.optString(0) == "seat_1_4"
        }
        fun reopen() {
            compose.runOnIdle { mounted.value = false }
            compose.waitForIdle()
            compose.runOnIdle { mounted.value = true }
        }
        val before = estimates.size
        reopen()
        waitForText("Заказать")
        compose.waitUntil(15000) { estimates.size > before }
        val recalculated = JSONObject(estimates.last())
        assertEquals(54.751, recalculated.getDouble("to_lat"), 0.000001)
        assertEquals(56.001, recalculated.getDouble("to_lng"), 0.000001)
        assertEquals("seat_1_4", recalculated.getJSONArray("options").getString(0))
        compose.onNodeWithContentDescription("Детали заказа").performClick()
        compose.onNode(hasText("Выбрано: 1") and hasClickAction()).performScrollTo().performClick()
        compose.onNode(hasText("Кресло 1–4") and SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Checkbox))
            .performScrollTo().assertIsSelected()
        draft.performScrollTo().assertIsOn()
        compose.onNodeWithText("Изменить").assertIsDisplayed().performClick()
        waitForText("Дом")
        draft.performScrollTo().assertIsOn().performClick()
        draft.assertDoesNotExist()
        reopen()
        waitForText("Дом")
        compose.onNodeWithText("Заказать").assertDoesNotExist()
        assertTrue(creates.isEmpty())
    }

    private fun hasRoleSwitch() = SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Switch)

    private fun seatOptionRu(header: String = "Нужно кресло, коляска, животное?"): SemanticsNodeInteraction {
        compose.onNode(hasText(header) and hasClickAction())
            .performScrollTo().performClick()
        return compose.onNode(hasText("Кресло 1–4") and
            SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Checkbox)).performScrollTo()
    }

    @Test fun orderFromSavedAddressTracksDriverAndCanBeRated() {
        chooseAddress()
        compose.onNodeWithContentDescription("Детали заказа").performClick()
        compose.onNode(hasText(draftTitle(AppLanguage.Ru)) and hasRoleSwitch())
            .performScrollTo().performClick().assertIsOn()
        seatOptionRu().performClick().assertIsSelected()
        compose.waitUntil(15000) {
            JSONObject(estimates.last()).optJSONArray("options")?.optString(0) == "seat_1_4"
        }
        waitForText("13 мин в пути", substring = true)
        val generation = ApiClient.queueSessionGeneration()
        assertNotNull(ApiClient.taxiDraft(generation)?.initial)
        compose.onNodeWithText("Заказать").assertIsEnabled().performClick()
        waitForText("Ищем машину")
        assertNull(checkNotNull(ApiClient.taxiDraft(generation)).initial)
        verifyCreate()
        assertEquals("seat_1_4", JSONObject(creates.single()).getJSONArray("options").getString(0))
        advanceDriver("accepted", "Тестовый водитель едет")
        advanceDriver("arriving", "Водитель отметил прибытие")
        waitForText("Ожидание пока бесплатно")
        compose.onNodeWithText("Машина на месте").assertDoesNotExist()
        advanceDriver("onboard", "В пути")
        advanceDriver("done", "Поездка завершена")
        compose.onNodeWithContentDescription("5 звёзд").performScrollTo().performClick()
        compose.onNodeWithText("Отправить оценку").performScrollTo().performClick()
        waitForText("Спасибо за оценку")
        assertEquals(5, JSONObject(ratings.single()).getInt("stars"))
        compose.onNodeWithText("Чек и детали").performScrollTo().performClick()
        compose.runOnIdle { assertEquals(71, NavSignals.openTaxiReceipt.value) }
        assertTrue(polls.containsAll(listOf("accepted", "arriving", "onboard", "done")))
    }

    @Test fun completedOrderShowsSavedRatingWithoutAllowingAnotherSubmission() {
        savedRating = 4
        completeRideForRating()

        compose.onNodeWithText("4 звезды").performScrollTo().assertIsDisplayed()
        compose.onAllNodes(hasText("Отправить оценку") and isEnabled()).assertCountEquals(0)
        assertTrue(ratings.isEmpty())
    }

    @Test fun sendingRatingLocksTheSelectedStarsUntilServerReply() {
        ApiClient.testTimeoutMs = 20_000
        val releaseResponse = CountDownLatch(1)
        ratingResponseGate = releaseResponse
        try {
            completeRideForRating()
            compose.onNodeWithContentDescription("5 звёзд").performScrollTo().performClick()
            compose.onNodeWithText("Отправить оценку").performScrollTo().performClick()
            compose.waitUntil(15_000) { ratings.isNotEmpty() }

            compose.onAllNodes(
                hasContentDescription("2 звезды") and hasClickAction() and isEnabled(),
            ).assertCountEquals(0)
        } finally {
            releaseResponse.countDown()
        }

        waitForText("Спасибо за оценку")
        compose.onNodeWithText("5 звёзд").performScrollTo().assertIsDisplayed()
        assertEquals(5, JSONObject(ratings.single()).getInt("stars"))
    }

    private fun completeRideForRating() {
        chooseAddress()
        compose.onNodeWithText("Заказать").assertIsEnabled().performClick()
        waitForText("Ищем машину")
        advanceDriver("onboard", "В пути")
        advanceDriver("done", "Поездка завершена")
    }

    @Test fun dueScheduledOrderWaitsForConsentBeforeOpeningSearch() {
        status = "scheduled"
        proposal = true
        var opened = 0
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                ScheduledOrdersScreen(onBack = {}, onActivated = { opened++ })
            }
        }
        waitForText("Цена предзаказа изменилась")
        compose.onNodeWithText("Начать поиск сейчас").assertDoesNotExist()
        compose.onNodeWithText("Отменить").assertIsEnabled()
        assertEquals(0, opened)
        compose.onNodeWithText("Согласиться на 310 ₽").performScrollTo().assertIsEnabled().performClick()
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            opened == 1
        }
        assertEquals(31000, JSONObject(consents.single()).getInt("max_price_kop"))
    }

    @Test fun changedQuoteRequiresAnotherTapAndLostConsentReplyOnlyRefreshes() {
        changedPrice = true
        proposal = true
        chooseAddress()
        compose.onNodeWithText("Заказать").assertIsEnabled().performClick()
        waitForText("К оплате 275 ₽")
        assertEquals(25000, JSONObject(creates.single()).getInt("max_price_kop"))
        compose.onNodeWithText("Заказать").assertIsEnabled().performClick()
        waitForText("Согласиться на 310 ₽")
        assertEquals(27500, JSONObject(creates.last()).getInt("max_price_kop"))
        assertEquals(2, creates.size)
        assertTrue(consents.isEmpty())
        compose.onNodeWithText("Согласиться на 310 ₽").assertIsEnabled().performClick()
        waitForText("Подтверждено до 310 ₽. Ждём водителя.")
        assertEquals("pickup1", JSONObject(consents.single()).getString("proposal_id"))
        assertEquals(31000, JSONObject(consents.single()).getInt("max_price_kop"))
    }

    @Test fun failedCreationKeepsAddressesAndRetryCreatesOrder() {
        rejectFirst = true
        chooseAddress()
        compose.onNodeWithText("Заказать").performClick()
        waitForText("Тестовый временный отказ заказа")
        compose.onNodeWithText("Тестовый временный отказ заказа").assertIsDisplayed()
        compose.onAllNodesWithText("Ищем машину").assertCountEquals(0)
        compose.onNodeWithText("Заказать").assertIsEnabled().performClick()
        waitForText("Ищем машину")
        assertEquals(2, creates.size)
        val requests = creates.map(::JSONObject)
        assertTrue(requests[0].remove("request_key") != requests[1].remove("request_key"))
        assertEquals(requests[0].toString(), requests[1].toString())
    }

    @Test fun scheduledQuoteDoesNotShowCurrentPickupMinutesRu() =
        verifyPickupTiming(AppLanguage.Ru, "На время", "Сейчас", "Детали заказа", "мин в пути")

    @Test fun scheduledQuoteDoesNotShowCurrentPickupMinutesBa() =
        verifyPickupTiming(AppLanguage.Ba, "Ваҡытҡа", "Хәҙер", "Заказ деталдәре", "мин юлда")

    private fun verifyPickupTiming(language: AppLanguage, later: String, now: String, details: String, trip: String) {
        nearbyPickupFixture = true
        val mapBadge = if (language == AppLanguage.Ru) "Машина за 3 минуты" else "Машина 3 минутта"
        chooseAddress(language)
        waitForText(mapBadge)
        compose.onNodeWithContentDescription(details).performClick()
        waitForText("12 $trip", substring = true)
        compose.onNodeWithText(later).performScrollTo().performClick()
        pickTomorrow()
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeBy(100)
            estimates.any { JSONObject(it).has("scheduled_at") }
        }
        waitForText("12 $trip", substring = true)
        compose.onAllNodesWithText(mapBadge, useUnmergedTree = true).assertCountEquals(0)
        // The quote still describes a 12-minute trip, but not a car arriving in 2/7/9 minutes.
        for (eta in listOf("2 мин", "7 мин", "≈2 мин", "≈7 мин", "≈9 мин", "≈2 минуттан", "≈7 минуттан", "≈9 минуттан")) {
            compose.onAllNodesWithText(eta, substring = true, useUnmergedTree = true)
                .fetchSemanticsNodes().filter { node ->
                    // "12 мин" is the legitimate time in the car.
                    node.config.getOrNull(androidx.compose.ui.semantics.SemanticsProperties.Text)
                        .orEmpty().any { Regex("(?<![0-9])" + Regex.escape(eta)).containsMatchIn(it.text) }
                }.let { assertTrue("Scheduled quote showed pickup: $eta", it.isEmpty()) }
        }
        compose.onNodeWithText(now).performScrollTo().performClick()
        compose.waitUntil(15000) { estimates.size >= 3 && !JSONObject(estimates.last()).has("scheduled_at") }
        waitForText("≈ 2 мин")
        assertTrue(creates.isEmpty())
    }

    @Test fun unfilteredPickupMinutesAreNotShownForRestrictedOrderRu() =
        verifyRestrictedPickupTiming(AppLanguage.Ru, "Детали заказа", "мин в пути",
            "Нужно кресло, коляска, животное?", "Кресло 1–4", "Заказать")

    @Test fun unfilteredPickupMinutesAreNotShownForRestrictedOrderBa() =
        verifyRestrictedPickupTiming(AppLanguage.Ba, "Заказ деталдәре", "мин юлда",
            "Ултырғыс, арба, хайуан кәрәкме?", "Ултырғыс 1–4", "Заказ итеү")

    private fun waitSavingsHint(language: AppLanguage) = if (language == AppLanguage.Ru)
        "Машина освободится рядом через 7 мин" else "Машина 7 минуттан бушай"

    private fun verifyRestrictedPickupTiming(
        language: AppLanguage, details: String, trip: String, optionsLabel: String,
        seatLabel: String, orderLabel: String,
    ) {
        nearbyPickupFixture = true
        val mapBadge = if (language == AppLanguage.Ru) "Машина за 3 минуты" else "Машина 3 минутта"
        chooseAddress(language)
        waitForText(mapBadge)
        compose.onNodeWithContentDescription(details).performClick()
        waitForText("12 $trip", substring = true)
        waitForText("≈ 2 мин")
        val savings = waitSavingsHint(language)
        waitForText(savings)
        val driverFilter = compose.onNode(hasRoleSwitch() and !hasText(draftTitle(language)))
        val oldEstimates = estimates.size
        val wrongPromises = mutableListOf<String>()
        val pickupLabels = listOf(mapBadge, savings, "≈ 2 мин", "≈ 7 мин",
            if (language == AppLanguage.Ru) "машина через ≈2 мин" else "машина ≈2 минуттан")
        fun checkFilter(filter: String) {
            for (label in pickupLabels) {
                if (compose.onAllNodesWithText(label, substring = true, useUnmergedTree = true)
                        .fetchSemanticsNodes().isNotEmpty()) {
                    wrongPromises.add("$filter: $label")
                }
            }
        }
        driverFilter.performScrollTo().assertIsOff().performClick().assertIsOn()
        checkFilter("verified driver")
        assertEquals(oldEstimates, estimates.size)
        driverFilter.performScrollTo().performClick().assertIsOff()
        waitForText(savings)
        compose.onNode(hasText(optionsLabel) and hasClickAction()).performScrollTo().performClick()
        val seat = compose.onNode(hasText(seatLabel) and SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Checkbox))
        seat.performScrollTo().performClick().assertIsSelected()
        compose.waitUntil(15000) {
            estimates.size > oldEstimates && JSONObject(estimates.last()).optJSONArray("options")?.optString(0) == "seat_1_4"
        }
        checkFilter("seat")
        waitForText("13 $trip", substring = true)
        checkFilter("seat after estimate")
        compose.onNodeWithText(orderLabel).assertIsEnabled()
        seat.performScrollTo().performClick().assertIsNotSelected()
        waitForText(savings)
        assertTrue(creates.isEmpty())
        assertTrue("Unfiltered ETA under a restriction: $wrongPromises", wrongPromises.isEmpty())
    }

    @Test fun stalePickupMinutesDoNotRefreshFareRu() = verifyStalePickupTiming(AppLanguage.Ru,
        "Машина за 3 минуты", "Детали заказа", "мин в пути", "Заказать")

    @Test fun stalePickupMinutesDoNotRefreshFareBa() = verifyStalePickupTiming(AppLanguage.Ba,
        "Машина 3 минутта", "Заказ деталдәре", "мин юлда", "Заказ итеү")

    private fun verifyStalePickupTiming(
        language: AppLanguage, map: String, details: String, trip: String, orderLabel: String,
    ) {
        nearbyPickupFixture = true
        val owner = object : LifecycleOwner {
            override val lifecycle = LifecycleRegistry.createUnsafe(this).apply {
                currentState = Lifecycle.State.RESUMED
            }
        }
        chooseAddress(language, owner)
        waitForText(map)
        compose.onNodeWithContentDescription(details).performClick()
        waitForText("12 $trip", substring = true)
        waitForText("≈ 2 мин")
        val savings = waitSavingsHint(language)
        waitForText(savings)
        val expectedEstimateCount = estimates.size
        compose.runOnIdle { owner.lifecycle.currentState = Lifecycle.State.STARTED }
        compose.waitForIdle()
        nearbyPickupFixture = false
        compose.runOnIdle {
            ShadowSystemClock.advanceBy(Duration.ofMinutes(7))
            owner.lifecycle.currentState = Lifecycle.State.RESUMED
        }
        compose.onAllNodesWithText("≈ 2 мин", useUnmergedTree = true).assertCountEquals(0)
        compose.onAllNodesWithText(map, useUnmergedTree = true).assertCountEquals(0)
        compose.onAllNodesWithText(savings, useUnmergedTree = true).assertCountEquals(0)
        compose.onAllNodesWithText(if (language == AppLanguage.Ru) "Рядом машин нет" else "Яҡында машина юҡ",
            substring = true, useUnmergedTree = true).assertCountEquals(0)
        waitForText("12 $trip", substring = true)
        compose.onNodeWithText(orderLabel).assertIsEnabled()
        assertEquals(expectedEstimateCount, estimates.size)
        assertTrue(creates.isEmpty())
    }

    @Test fun opensSelectedReservationOutcomeOutsideMineWithoutDiscardingDraft() {
        selectedReservationFixture = true
        status = "expired"
        val session = ApiClient.queueSessionGeneration()
        val draft = TaxiRouteDraft(
            pickup = TaxiStop(54.735, 55.958, "Черновик подачи"), destination = null, stops = emptyList(),
            category = "standard", options = "", womenOnly = false, roundTrip = false, waitMinutes = 0, scheduled = null,
        )
        assertTrue(checkNotNull(ApiClient.taxiDraft(session)).save(draft))
        mountSelectedReservation()
        waitForText("Рядом пока никого")
        assertEquals(listOf("expired"), polls.toList())
        assertEquals(draft, ApiClient.taxiDraft(session)?.initial)
        assertTrue(creates.isEmpty())
    }

    @Test fun activeRideHasPriorityOverSelectedReservationOutcome() {
        selectedReservationFixture = true
        liveRideFixture = true
        mountSelectedReservation()
        waitForText("Тестовый водитель едет")
        compose.runOnIdle { assertEquals(72, TaxiNavigationState.currentTrip()?.orderId) }
        assertTrue(polls.isEmpty())
        assertTrue(creates.isEmpty())
    }

    @Test fun skippedBreakdownRatingStillRechecksZoneAndRecoversOneReplacementAfterLostReplies() {
        completeBreakdownTrip()
        rebookAreaAvailable = false
        compose.onNodeWithText("Пропустить").performScrollTo().performClick()
        waitForText("Зона пока закрыта")
        waitForText("Новый заказ не создан.")
        compose.onNodeWithText("Поддержка").assertExists()
        compose.onNodeWithText("Заказать").assertIsNotEnabled()
        assertTrue(estimates.none { JSONObject(it).optDouble("from_lat") == 54.744 })
        assertEquals(1, creates.size)

        rebookAreaAvailable = true
        compose.onNodeWithText("Повторить").performClick()
        waitForText("Свободных машин рядом не видно.")
        waitForText("Место остановки")
        waitForText("Уфа, Ленина 10")
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodes(hasText("Заказать") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(listOf("lat=54.744&lng=55.979", "lat=54.744&lng=55.979"), rebookAvailabilityChecks.toList())
        assertEquals(1, creates.size)

        rejectReplacementPriceOnce = true
        compose.onNodeWithText("Заказать").performClick()
        waitForText("Цена изменилась. Проверь сумму и нажми ещё раз.")
        compose.onNodeWithText("Новый заказ не создан.").assertExists()
        val requestsBeforeLostReply = creates.size
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodes(hasText("Заказать") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        loseReplacementReplies = true
        compose.onNodeWithText("Заказать").performClick()
        waitForText("Статус заказа неизвестен.", substring = true)
        compose.onNodeWithText("Новый заказ не создан.").assertDoesNotExist()
        compose.onNodeWithText("Поддержка").assertExists()
        val recordedRequests = creates.size
        val replacementKey = checkNotNull(committedReplacementKey)
        assertEquals(setOf(replacementKey), creates.drop(requestsBeforeLostReply).map { JSONObject(it).getString("request_key") }.toSet())

        compose.onNodeWithContentDescription("Детали заказа").performClick()
        compose.onNodeWithText("На время").performScrollTo().performClick()
        pickTomorrow()
        waitForText("К оплате", substring = true)
        compose.onNodeWithText("Заказать на", substring = true).assertIsNotEnabled()
        compose.onNodeWithText("Статус заказа неизвестен.", substring = true).assertExists()
        assertTrue(scheduledReplacements.isEmpty())
        compose.onNodeWithText("Сейчас").performScrollTo().performClick()
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodes(hasText("Заказать") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }

        loseReplacementReplies = false
        compose.onNodeWithText("Заказать").performClick()
        waitForText("Ищем машину")
        advanceDriver("accepted", "Тестовый водитель едет")
        compose.runOnIdle { assertEquals(72, TaxiNavigationState.currentTrip()?.orderId) }
        assertEquals(recordedRequests, creates.size)
        assertEquals(setOf(replacementKey), replacementChecks.toSet())
    }

    @Test fun lostScheduledReplacementOffersHistoryWithoutAnotherSubmit() {
        var openedHistory = false
        completeBreakdownTrip { openedHistory = true }
        compose.onNodeWithText("Новый заказ").performScrollTo().performClick()
        waitForText("Место остановки")
        compose.onNodeWithContentDescription("Детали заказа").performClick()
        compose.onNodeWithText("На время").performScrollTo().performClick()
        pickTomorrow()
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodes(hasText("Заказать на", substring = true) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        loseScheduledReply = true
        compose.onNodeWithText("Заказать на", substring = true).performClick()
        waitForText("Не удалось проверить заказ")
        compose.onNodeWithText("Заказать на", substring = true).assertIsNotEnabled()
        compose.onNodeWithText("Новый заказ не создан.").assertDoesNotExist()
        compose.onNodeWithText("Мои предзаказы").performClick()
        compose.runOnIdle { assertTrue(openedHistory) }
        assertEquals(1, scheduledReplacements.toSet().size)
    }

    @Test fun lostPreorderFromRestoredBreakdownDraftKeepsItsSourceAndReview() {
        val session = ApiClient.queueSessionGeneration()
        val context = ApplicationProvider.getApplicationContext<Context>()
        val draft = TaxiRouteDraft(
            pickup = TaxiStop(54.744, 55.979, "Остановка"),
            destination = TaxiStop(54.751, 56.001, "Уфа, Ленина 10"),
            stops = emptyList(), category = "standard", options = "", womenOnly = false,
            roundTrip = false, waitMinutes = 60, scheduled = System.currentTimeMillis() + 24 * 60 * 60 * 1000L,
            breakdownSourceId = 71,
        )
        assertTrue(checkNotNull(ApiClient.taxiDraft(session)).save(draft))
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                InstantOrderScreen(onBack = {}, onLoginRequired = {}, renderNativeMap = false)
            }
        }
        val preorder = hasText("Заказать на", substring = true)
        compose.waitUntil(15000) {
            compose.mainClock.advanceTimeBy(100)
            compose.onAllNodes(preorder and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        loseScheduledReply = true
        compose.onNode(preorder).performClick()
        waitForText("Не удалось проверить заказ")
        assertTrue(TaxiOrderAttempt.breakdownSchedulePending(context, session, 71))
        assertEquals(71, ApiClient.taxiDraft(session)?.initial?.breakdownSourceId)

        restoration.emulateSavedInstanceStateRestore()
        waitForText("Мои предзаказы")
        compose.onNode(preorder).assertIsNotEnabled()
        compose.onNodeWithContentDescription("Детали заказа").performClick()
        compose.onNodeWithText("Сейчас").performScrollTo().performClick()
        waitForText("Заказать")
        compose.onNodeWithText("Заказать").assertIsNotEnabled()
        assertEquals(1, scheduledReplacements.toSet().size)
        assertTrue(creates.isEmpty())
    }

    private fun completeBreakdownTrip(onOpenScheduled: () -> Unit = {}) {
        breakdownFixture = true
        chooseAddress(onOpenScheduled = onOpenScheduled)
        compose.onNodeWithText("Заказать").performClick()
        waitForText("Ищем машину")
        advanceDriver("accepted", "Тестовый водитель едет")
        advanceDriver("onboard", "В пути")
        advanceDriver("done", "Поездка завершена досрочно. Машина сломалась.")
    }

    private fun pickTomorrow() {
        compose.runOnIdle {
            val tomorrow = java.util.Calendar.getInstance().apply { add(java.util.Calendar.DAY_OF_YEAR, 1) }
            val dialog = ShadowDialog.getLatestDialog() as DatePickerDialog
            dialog.datePicker.updateDate(tomorrow.get(java.util.Calendar.YEAR), tomorrow.get(java.util.Calendar.MONTH),
                tomorrow.get(java.util.Calendar.DAY_OF_MONTH))
            dialog.getButton(BUTTON_POSITIVE).performClick()
        }
        compose.runOnIdle {
            (ShadowDialog.getLatestDialog() as TimePickerDialog).getButton(BUTTON_POSITIVE).performClick()
        }
    }

    private fun mountSelectedReservation() {
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                InstantOrderScreen(onBack = {}, onLoginRequired = {}, renderNativeMap = false, scheduledResultId = 71)
            }
        }
    }

    private fun chooseAddress(
        language: AppLanguage = AppLanguage.Ru,
        lifecycle: LifecycleOwner? = null,
        onOpenScheduled: () -> Unit = {},
    ) {
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(
                LocalAppLanguage provides language, LocalLifecycleOwner provides (lifecycle ?: LocalLifecycleOwner.current),
            ) {
                InstantOrderScreen(onBack = {}, onLoginRequired = {}, embedded = true,
                    payMethod = PayMethods.CASH, renderNativeMap = false, onOpenScheduled = onOpenScheduled)
            }
        }
        val home = if (language == AppLanguage.Ru) "Дом" else "Өй"
        val order = if (language == AppLanguage.Ru) "Заказать" else "Заказ итеү"
        waitForText(home)
        compose.onNode(hasText(home) and hasClickAction()).performClick()
        waitForText(order)
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            estimates.isNotEmpty() && !compose.onNodeWithText(order).fetchSemanticsNode().config.contains(androidx.compose.ui.semantics.SemanticsProperties.Disabled)
        }
    }

    private fun advanceDriver(next: String, label: String) {
        status = next
        waitForText(label)
    }
    private fun waitForText(value: String, substring: Boolean = false) {
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeBy(100)
            compose.onAllNodesWithText(value, substring = substring, useUnmergedTree = true).fetchSemanticsNodes().isNotEmpty()
        }
    }
    private fun verifyCreate() {
        assertEquals(1, creates.size)
        val body = JSONObject(creates.single())
        assertEquals(54.735, body.getDouble("from_lat"), 0.000001)
        assertEquals(55.958, body.getDouble("from_lng"), 0.000001)
        assertEquals(54.751, body.getDouble("to_lat"), 0.000001)
        assertEquals(56.001, body.getDouble("to_lng"), 0.000001)
        assertEquals("Уфа, Ленина 10", body.getString("to_text"))
        assertEquals("cash", body.getString("payment_method"))
    }
    private fun order(): String {
        val consent = when {
            proposal && status == "scheduled" -> """"scheduled_at":"2026-01-01T10:00:00Z","price_consent":{"id":"scheduled1","reason":"scheduled","previous_kop":27500,"total_kop":31000},"""
            proposal -> """"price_consent":{"id":"pickup1","reason":"pickup","previous_kop":27500,"total_kop":31000},"""
            consents.isNotEmpty() -> """"price_consent_approved_kop":31000,"""
            else -> ""
        }
        val rating = if (status == "done" && savedRating > 0)
            """"my_stars":$savedRating,"can_rate":false""" else """"can_rate":true"""
        val breakdown = if (breakdownFixture && status == "done")
            """"early_finish_reason":"breakdown","breakdown_stop":{"lat":54.744,"lng":55.979},""" else ""
        return """{${consent}$breakdown"id":71,"status":"$status","role":"passenger","from_lat":54.735,"from_lng":55.958,"to_lat":54.751,"to_lng":56.001,"from_text":"Моя позиция","to_text":"Уфа, Ленина 10","category":"standard","payment_method":"cash","price_estimate":250,"price_final":250,"driver_name":"Тестовый водитель","driver_car":"Тестовая машина","driver_plate":"А001АА",$rating}"""
    }
    private fun otherActiveOrder() = JSONObject(order()).put("id", 72).put("status", "accepted").toString()
    private fun json(body: String, code: Int = 200) = MockResponse().setResponseCode(code)
        .setHeader("Content-Type", "application/json").setBody(body)
}
