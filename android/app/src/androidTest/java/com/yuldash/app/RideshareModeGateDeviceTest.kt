package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.isDisplayed
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertFalse
import org.junit.Test

class RideshareModeGateDeviceTest : RequestFeedHttpDeviceTest() {
    override fun reply(request: RecordedRequest): MockResponse =
        if (request.method == "GET" && request.path == "/bookings/47/details") MockResponse().setBody(
            """{"booking_id":47,"ride_id":84,"role":"passenger","status":"confirmed","from_city":"Баймак","to_city":"Сибай"}""",
        ) else MockResponse().setResponseCode(404)

    @Test fun russianLight() = verify(AppLanguage.Ru, false)
    @Test fun russianDark() = verify(AppLanguage.Ru, true)
    @Test fun bashkirLight() = verify(AppLanguage.Ba, false)
    @Test fun bashkirDark() = verify(AppLanguage.Ba, true)

    private fun verify(language: AppLanguage, dark: Boolean) {
        ApiClient.saveToken("e30.eyJzdWIiOiIxMSJ9.fixture")
        ApiClient.saveRole("passenger")
        val off = FeatureSet(setOf(Feature.Parcels), known = true, fetchedAtMs = 1)
        FeatureFlags.setForTest(off)
        val page = mutableIntStateOf(0)
        val ride = bookingLinkStubRide(47).copy(id = "84", seats = 2, category = "regular")
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    if (page.intValue == 0) {
                        PassengerModeHome(
                            rides = emptyList(), activeTrip = null, ads = emptyList(), adStats = emptyMap(),
                            onBookRide = {}, onShareRide = {}, onAdImpression = {}, onAdClick = {},
                            onSos = {}, onTrips = { page.intValue = 1 }, onDriver = {}, onBoost = {},
                            onInstantLogin = {},
                        )
                    } else if (page.intValue == 3) {
                        CreateRideScreen(onBack = {}, onPublish = {}, onMyTrips = { page.intValue = 1 })
                    } else if (page.intValue == 4) {
                        CreatePassengerRequestScreen(onBack = {}, onMyTrips = { page.intValue = 1 }, onCreateRequest = {})
                    } else BookingScreen(
                        ride, bookingId = 47.takeIf { page.intValue == 1 },
                        ads = emptyList(), adStats = emptyMap(), onBack = {}, onMessage = {},
                        onAdImpression = {}, onAdClick = {}, bookingStatus = if (page.intValue == 1) "confirmed" else "",
                        onConfirmRide = { _, _, _, _, _, _, _, _ -> },
                    )
                }
            }
        }

        val ru = language == AppLanguage.Ru
        val mine = if (ru) "Мои поездки" else "Минең сәфәрҙәр"
        val book = if (ru) "Забронировать место" else "Урынды бронләү"
        val existing = if (ru) "Открыть поездку" else "Сәфәрҙе асыу"
        compose.waitUntil(15_000) { compose.onNodeWithText(mine).isDisplayed() }
        compose.onNodeWithText(mine).performClick()
        compose.waitUntil(15_000) { compose.onNodeWithText(existing).isDisplayed() }
        compose.onNodeWithText(existing).assertIsDisplayed()
        compose.runOnIdle { page.intValue = 2 }
        compose.waitUntil(15_000) { compose.onNodeWithText(mine).isDisplayed() }
        compose.onNodeWithText(book).assertDoesNotExist()
        assertFalse(requests.any { it.startsWith("POST /bookings") })

        compose.runOnIdle { FeatureFlags.setForTest(off.copy(on = off.on + Feature.Rides)) }
        compose.waitUntil(15_000) { compose.onNodeWithText(book).isDisplayed() }
        compose.onNodeWithText(book).assertIsDisplayed()

        for (closedEntry in listOf(3, 4)) {
            compose.runOnIdle {
                FeatureFlags.setForTest(off.copy(on = emptySet()))
                page.intValue = closedEntry
            }
            compose.waitUntil(15_000) { compose.onNodeWithText(mine).isDisplayed() }
            compose.onNodeWithText(mine).performClick()
            compose.waitUntil(15_000) { compose.onNodeWithText(existing).isDisplayed() }
        }
    }
}
