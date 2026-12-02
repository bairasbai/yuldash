package com.yuldash.app

import android.graphics.Bitmap
import android.graphics.Color
import android.os.Bundle
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import okio.Buffer
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayOutputStream

/** The passenger photo on the actual driver's card is public media, even while the feed is authenticated. */
@RunWith(AndroidJUnit4::class)
class RequestFeedAvatarInstrumentedTest : RequestFeedHttpDeviceTest() {
    private val color = Color.rgb(207, 19, 225)
    @Volatile private var publicImage = false
    @Volatile private var authenticatedFeed = false

    override fun reply(request: RecordedRequest): MockResponse = when ("${request.method} ${request.path}") {
        "GET /requests/feed" -> {
            authenticatedFeed = request.getHeader("Authorization") == "Bearer synthetic-request-feed-driver"
            MockResponse().setHeader("Content-Type", "application/json").setBody(
                """[{"id":101,"from_city":"Уфа","to_city":"Баймак","seats":2,"passenger_name":"Тест фото","passenger_avatar":"/media/pax.png","responded":true,"my_response_id":7103}]"""
            )
        }
        "GET /media/pax.png" -> {
            publicImage = request.getHeader("Authorization") == null
            val png = ByteArrayOutputStream()
            val bitmap = Bitmap.createBitmap(16, 16, Bitmap.Config.ARGB_8888)
            bitmap.eraseColor(color)
            try {
                check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, png))
            } finally { bitmap.recycle() }
            MockResponse().setHeader("Content-Type", "image/png").setBody(Buffer().write(png.toByteArray()))
        }
        else -> MockResponse().setResponseCode(404)
    }

    @Test fun publicPassengerAvatarLoadsInsideAuthenticatedFeed() {
        compose.setContent { if (mounted.value) RequestsFeedScreen({}) }
        val list = SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange)
        compose.waitUntil(45000) {
            runCatching { compose.onNode(list).performScrollToNode(hasText("Тест фото")) }.isSuccess
        }
        compose.onNodeWithText("Тест фото").performScrollTo().assertIsDisplayed()
        compose.waitUntil(45000) {
            if (!publicImage) return@waitUntil false
            val pixels = compose.onRoot().captureToImage().toPixelMap()
            var matching = 0
            for (y in 0 until pixels.height step 4) for (x in 0 until pixels.width step 4) {
                val pixel = pixels[x, y]
                if (pixel.red in 0.79f..0.83f && pixel.green in 0.05f..0.10f && pixel.blue in 0.86f..0.90f) matching++
            }
            matching >= 32
        }
        assertTrue(authenticatedFeed)
        assertTrue(publicImage)
        assertEquals(listOf("GET /requests/feed", "GET /media/pax.png"), requests.toList())
        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
            putString("avatarRequests", requests.joinToString(" | "))
            putString("avatarAuthorization", "absent")
            putString("avatarPixels", "confirmed")
        })
    }
}
