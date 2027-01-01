package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isToggleable
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.SemanticsMatcher
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.BookingCommandApi
import com.yuldash.app.data.BookingCreatedDto
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.CommandIntent
import com.yuldash.app.data.RoadwayBookingReceipt
import com.yuldash.app.data.RoadwayPinRole
import com.yuldash.app.data.RoadwayPinVersion
import com.yuldash.app.data.RoadwayPoint
import com.yuldash.app.ui.theme.YuldashTheme
import java.net.URI
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/** Isolated fixture supplies one open market ride and its passenger. Only map coordinates are faked. */
@RunWith(AndroidJUnit4::class)
class RoadwayPinBookingInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    @Test fun passengerKeepsOnlyOpenRoadwayPointsAndRoutes() = verifyPausedPoints(driver = false)

    @Test fun driverKeepsOnlyOpenRoadwayPoints() = verifyPausedPoints(driver = true)

    private fun verifyPausedPoints(driver: Boolean) {
        val pickupName = "Карман у посадки"
        val dropoffName = "Остановка у высадки"
        val receipt = RoadwayBookingReceipt(
            RoadwayPinVersion("pilot-v1", 9),
            RoadwayPoint("pickup", true, pickupName, "Ултырыу кеҫәһе", "2030-04-10T12:00:00Z"),
            RoadwayPoint("dropoff", true, dropoffName, "Төшөү туҡталышы", "2030-04-10T13:00:00Z"),
            priceRub = 150, surchargeRub = 0, extraMeters = "1000",
        )
        val passenger = BookingDetailsDto(
            bookingId = 41, rideId = 80, role = "passenger", status = "confirmed", contactUnlocked = true,
            fromCity = "Сибай", toCity = "Баймак", departAt = "", seats = 1, price = 150,
            driverName = "", driverVerified = true, driverPhone = "", driverCar = "",
            pickup = "", pickupLat = null, pickupLng = null, fromLat = null, fromLng = null, toLat = null, toLng = null,
            meetLat = 52.2, meetLng = 58.1, alightLat = 52.3, alightLng = 58.2, roadwayPin = receipt,
        )
        var paused by mutableStateOf(emptySet<String>())
        compose.setContent {
            YuldashTheme {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                    if (driver) RoadwayConfirmedPoints(receipt, paused)
                    else OwnMeetingPoints(passenger.copy(pausedMeetingPoints = paused), isCurrent = { true })
                }
            }
        }
        fun checkSide(name: String, route: String, open: Boolean) {
            val label = compose.onNodeWithText(name, substring = true)
            if (open) label.assertExists() else label.assertDoesNotExist()
            if (!driver) {
                val action = compose.onNodeWithText(route)
                if (open) action.assertExists() else action.assertDoesNotExist()
            }
        }
        for (pausedSides in listOf(setOf("pickup"), setOf("dropoff"), setOf("pickup", "dropoff"), emptySet())) {
            compose.runOnIdle { paused = pausedSides }
            checkSide(pickupName, "Маршрут к месту посадки", "pickup" !in pausedSides)
            checkSide(dropoffName, "Маршрут к месту высадки", "dropoff" !in pausedSides)
        }
    }

    @Test fun consentBindsTheQuotedPointsAndPrice() {
        val args = InstrumentationRegistry.getArguments()
        assumeTrue("Explicit isolated roadway fixture only", args.getString("roadwayPinFixture") == "true")
        fun arg(name: String): String = requireNotNull(args.getString(name)).also { require(it.isNotBlank()) }
        val base = URI(arg("roadwayApiBase"))
        require(base.scheme == "http" && base.host in setOf("127.0.0.1", "10.0.2.2") && base.port in 1..65535 &&
            base.rawPath == "/api/v1" && base.userInfo == null && base.rawQuery == null && base.rawFragment == null)
        val rideId = arg("roadwayRideId").toInt().also { require(it > 0) }
        val pickup = arg("roadwayPickupLat").toDouble() to arg("roadwayPickupLng").toDouble()
        val dropoff = arg("roadwayDropoffLat").toDouble() to arg("roadwayDropoffLng").toDouble()
        val pickupName = arg("roadwayPickupName")
        val dropoffName = arg("roadwayDropoffName")
        val expectedPrice = arg("roadwayPriceRub").toInt()
        val language = if (args.getString("roadwayLanguage") == "ba") AppLanguage.Ba else AppLanguage.Ru
        fun t(ru: String, ba: String) = if (language == AppLanguage.Ru) ru else ba
        val expectedPost = AtomicReference<Result<BookingCreatedDto>?>(null)
        val recoveredBooking = AtomicReference<BookingCreatedDto?>(null)
        val loseReply = args.getString("roadwayLostReply") == "true"
        ApiClient.testBaseUrl = base.toString()
        ApiClient.testTimeoutMs = 5000
        ApiClient.init(InstrumentationRegistry.getInstrumentation().targetContext)
        assertFalse(ApiClient.secureStorageUnavailable)
        ApiClient.saveToken(arg("roadwayToken"))
        try {
            val generation = ApiClient.queueSessionGeneration()
            val ride = runBlocking { ApiClient.getRide(rideId, expectedGeneration = generation).getOrThrow().toUiRide() }
            compose.setContent {
                YuldashTheme(darkTheme = args.getString("roadwayTheme") == "dark") {
                    CompositionLocalProvider(LocalAppLanguage provides language) {
                        val scope = rememberCoroutineScope()
                        val recovery = rememberBookingRecovery(rideId, generation) { ApiClient.isCurrentSession(generation) }
                        BookingScreen(
                            ride = ride, ads = emptyList(), adStats = emptyMap(),
                            onBack = {}, onMessage = {}, onAdImpression = {}, onAdClick = {}, recovery = recovery,
                            onOpenRecoveredBooking = { recoveredBooking.set(it) },
                            roadwayPicker = { role, _, _, onPin ->
                                Button(onClick = {
                                    val point = if (role == RoadwayPinRole.Pickup) pickup else dropoff
                                    onPin(point.first, point.second)
                                }) { Text("Fixture pin") }
                            },
                            onConfirmRide = { _, _, _, _, _, _, _, _ -> error("Unexpected ordinary booking") },
                            onConfirmRoadwayRide = { consent ->
                                assertEquals(expectedPrice, consent.quote.priceRub)
                                assertEquals(pickupName, if (language == AppLanguage.Ru) consent.quote.pickup.nameRu else consent.quote.pickup.nameBa)
                                assertEquals(dropoffName, if (language == AppLanguage.Ru) consent.quote.dropoff.nameRu else consent.quote.dropoff.nameBa)
                                scope.launch {
                                    var prepared: PreparedBookingRequest? = null
                                    val submitted = submitDisplayedBooking(
                                        ride, rideId, generation, recovery, null, consent.seats, consent.payMethod, null,
                                        false, "", "", consent.frontSeat, null, null, null, null, null,
                                        false, false, false, 0, consent.mode, null, consent, { ApiClient.isCurrentSession(generation) },
                                    ) { key, body -> prepared = PreparedBookingRequest(rideId, key, body) }
                                    submitted.onFailure { recovery.failed(it, prepared) }
                                    expectedPost.set(submitted)
                                }
                            },
                        )
                    }
                }
            }
            scrollTo(t("Найти проверенные точки", "Тикшерелгән нөктәләрҙе табыу")).performClick()
            compose.onNodeWithText("Fixture pin").performClick()
            choosePoint(pickupName, RoadwayPinRole.Pickup)
            scrollTo(t("Искать высадку на карте", "Төшөү урынын картала эҙләү")).performClick()
            compose.onNodeWithText("Fixture pin").performClick()
            choosePoint(dropoffName, RoadwayPinRole.Dropoff)
            scrollTo(t("Проверить точки и цену", "Нөктәләрҙе һәм хаҡты тикшереү")).performClick()
            scrollTo(t("Цена за место", "Урын хаҡы") + " · " + fareAmount(expectedPrice.toLong()), clickable = false)
                .assertExists()
            val primary = t("с безопасной точкой", "Хәүефһеҙ нөктә менән")
            compose.onNodeWithText(primary, substring = true, ignoreCase = true).assertIsNotEnabled()
            assertEquals(null, expectedPost.get())
            val agree = t("Согласен с точками и ценой", "Нөктәләр һәм хаҡ менән ризамын")
            scrollTo(agree, clickable = false)
            compose.onNode(hasText(agree) and isToggleable()).performClick()
            compose.onNodeWithText(primary, substring = true, ignoreCase = true).performClick()
            compose.waitUntil(10_000) { expectedPost.get() != null }
            val posted = checkNotNull(expectedPost.get())
            fun currentSlot() = runBlocking { BookingCommandApi.savedBookingCommands(generation).getOrThrow().single { it.rideId == rideId } }
            val created = if (loseReply && posted.isFailure) {
                val pending = currentSlot()
                assertEquals(CommandIntent.State.Unknown, pending.state)
                assertTrue(pending.bookingTerms?.roadwayPin == true)
                scrollTo(t("Проверить запрос", "Һорауҙы тикшереү")).performClick()
                scrollTo(t("Открыть бронь", "Бронде асыу")).performClick()
                assertEquals(pending.key, currentSlot().key)
                checkNotNull(recoveredBooking.get())
            } else posted.getOrThrow()
            assertEquals(CommandIntent.State.Applied, currentSlot().state)
            val stored = runBlocking { ApiClient.getBookingDetails(created.id, expectedGeneration = generation).getOrThrow() }
            assertEquals(rideId, stored.rideId)
            assertEquals(expectedPrice, stored.price)
            assertTrue(stored.status in setOf("pending", "confirmed"))
            assertTrue(stored.meetLat != null || stored.alightLat != null)
            assertEquals(expectedPrice, stored.roadwayPin?.priceRub)
            assertEquals(0, stored.roadwayPin?.surchargeRub)
        } finally {
            ApiClient.logout()
            ApiClient.testTimeoutMs = null
            ApiClient.testBaseUrl = null
        }
    }

    private fun scrollTo(text: String, substring: Boolean = false, clickable: Boolean = true): androidx.compose.ui.test.SemanticsNodeInteraction {
        val label = hasText(text, substring = substring)
        return scrollTo(if (clickable) label and hasClickAction() else label)
    }

    private fun choosePoint(name: String, role: RoadwayPinRole) {
        scrollTo(hasText(name, substring = true) and hasClickAction() and
            hasAnyAncestor(hasTestTag("roadway-pin-${role.wire}"))).performClick()
    }

    private fun scrollTo(node: SemanticsMatcher): androidx.compose.ui.test.SemanticsNodeInteraction {
        // The list creates the card lazily, and the live lookup may publish options after one search through it.
        compose.waitUntil(10_000) { runCatching { compose.onNode(hasScrollToIndexAction()).performScrollToNode(node) }.isSuccess }
        return compose.onNode(node)
    }
}
