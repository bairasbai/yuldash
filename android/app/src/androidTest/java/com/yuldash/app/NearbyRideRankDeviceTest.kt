package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasAnyDescendant
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollToKey
import androidx.compose.ui.test.performScrollToNode
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Test

class NearbyRideRankDeviceTest : RequestFeedHttpDeviceTest() {
    override fun reply(request: RecordedRequest): MockResponse {
        val body = when (request.requestUrl?.encodedPath) {
            "/rides/near" -> """{"items":[${ride(401, LATER, "09")},${ride(402, EARLIER, "08")}],"total":2}"""
            else -> "[]"
        }
        return MockResponse().setHeader("Content-Type", "application/json").setBody(body)
    }

    @Test fun russianLightRetainsRankAndShowsSoonerDeparture() = checkOrder(AppLanguage.Ru, false)
    @Test fun russianDarkRetainsRankAndShowsSoonerDeparture() = checkOrder(AppLanguage.Ru, true)
    @Test fun bashkirLightRetainsRankAndShowsSoonerDeparture() = checkOrder(AppLanguage.Ba, false)
    @Test fun bashkirDarkRetainsRankAndShowsSoonerDeparture() = checkOrder(AppLanguage.Ba, true)

    private fun checkOrder(language: AppLanguage, dark: Boolean) {
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    MapScreen(
                        rides = emptyList(), activeTrip = null, ads = emptyList(), adStats = emptyMap(),
                        onBookRide = {}, onShareRide = {}, onAdImpression = {}, onAdClick = {},
                        onSos = {}, onDriver = {}, onBoost = {}, onClinicRides = {},
                    )
                }
            }
        }
        compose.waitUntil(8000) { requests.any { it.startsWith("GET /rides/near?") } }
        val vertical = hasScrollToIndexAction() and SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange)
        val horizontal = hasScrollToIndexAction() and SemanticsMatcher.keyIsDefined(SemanticsProperties.HorizontalScrollAxisRange)
        compose.onNode(vertical).performScrollToNode(hasText(LATER))
        val carousel = compose.onNode(horizontal and hasAnyDescendant(hasText(LATER)))
        compose.onNodeWithText(LATER).assertIsDisplayed()
        val indexForKey = carousel.fetchSemanticsNode().config[SemanticsProperties.IndexForKey]
        assertEquals(0, indexForKey("401#0"))
        assertEquals(1, indexForKey("402#1"))
        carousel.performScrollToKey("402#1")
        val badge = if (language == AppLanguage.Ru) "ближайшая" else "иң яҡыны"
        val earlierCard = hasClickAction() and hasAnyDescendant(hasText(EARLIER))
        compose.onNode(hasText(badge) and hasAnyAncestor(earlierCard), useUnmergedTree = true).assertIsDisplayed()
    }

    private fun ride(id: Int, driver: String, hour: String) = """
        {"id":$id,"driver_id":$id,"driver_name":"$driver","driver_verified":true,"category":"regular",
        "from_city":"Сибай","to_city":"Акъяр","depart_at":"2030-05-20T$hour:00:00Z",
        "seats_total":3,"seats_left":3,"price":450}
    """.trimIndent()

    companion object {
        private const val LATER = "Поздний рейс QA"
        private const val EARLIER = "Ранний рейс QA"
    }
}
