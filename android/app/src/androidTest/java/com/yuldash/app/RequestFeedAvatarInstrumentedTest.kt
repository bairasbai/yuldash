package com.yuldash.app

import android.graphics.Bitmap
import android.graphics.Color
import android.os.Bundle
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.RequestFeedDto
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import okio.Buffer
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayOutputStream
import java.util.concurrent.CopyOnWriteArrayList

/** The passenger photo on the actual driver's card is public media, even while the feed is authenticated. */
@RunWith(AndroidJUnit4::class)
class RequestFeedAvatarInstrumentedTest : RequestFeedHttpDeviceTest() {
    private val color = Color.rgb(207, 19, 225)
    private val publicMediaRequests = CopyOnWriteArrayList<String>()
    @Volatile private var authenticatedFeed = false

    override fun reply(request: RecordedRequest): MockResponse {
        val path = request.path.orEmpty()
        if (path.startsWith("/media/") && request.getHeader("Authorization") == null) publicMediaRequests += path
        return when ("${request.method} $path") {
            "GET /requests/feed" -> {
                authenticatedFeed = request.getHeader("Authorization") == "Bearer synthetic-request-feed-driver"
                MockResponse().setHeader("Content-Type", "application/json").setBody(
                    """[{"id":101,"from_city":"Уфа","to_city":"Баймак","seats":2,"passenger_name":"Тест фото","passenger_avatar":"/media/pax.png","responded":true,"my_response_id":7103}]"""
                )
            }
            "GET /media/pax.png" -> {
                val png = ByteArrayOutputStream()
                val bitmap = Bitmap.createBitmap(16, 16, Bitmap.Config.ARGB_8888)
                bitmap.eraseColor(color)
                try {
                    check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, png))
                } finally { bitmap.recycle() }
                MockResponse().setHeader("Content-Type", "image/png").setBody(Buffer().write(png.toByteArray()))
            }
            "GET /media/corrupt.png" -> MockResponse().setHeader("Content-Type", "image/png").setBody("invalid PNG")
            else -> MockResponse().setResponseCode(404)
        }
    }

    @Test fun publicPassengerAvatarLoadsInsideAuthenticatedFeed() {
        compose.setContent { if (mounted.value) RequestsFeedScreen({}) }
        val list = SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange)
        compose.waitUntil(45000) {
            runCatching { compose.onNode(list).performScrollToNode(hasText("Тест фото")) }.isSuccess
        }
        compose.onNodeWithText("Тест фото").performScrollTo().assertIsDisplayed()
        assertPhotoDisplayed()
        assertTrue(authenticatedFeed)
        assertEquals(listOf("/media/pax.png"), publicMediaRequests.toList())
        assertEquals(listOf("GET /requests/feed", "GET /media/pax.png"), requests.toList())
        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
            putString("avatarRequests", requests.joinToString(" | "))
            putString("avatarAuthorization", "absent")
            putString("avatarPixels", "confirmed")
        })
    }

    @Test fun failedPhotosShowInitialAndChangedCardLoadsValidPhoto() {
        val row = mutableStateOf(RequestFeedDto(
            id = 101, passengerName = "  әлиә", from = "Уфа", to = "Баймак", seats = 2,
            comment = "", responded = false, passengerAvatar = "/media/missing.png",
        ))
        compose.setContent {
            if (mounted.value) RequestsFeedContent(false, false, listOf(row.value), {}, {})
        }
        val list = SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange)
        compose.onNode(list).performScrollToNode(hasText(row.value.passengerName))
        compose.onNodeWithText(row.value.passengerName).performScrollTo().assertIsDisplayed()
        fun assertInitial(text: String, path: String) {
            compose.waitUntil(45000) {
                path in publicMediaRequests && compose.onAllNodesWithText(text, useUnmergedTree = true)
                    .fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithText(text, useUnmergedTree = true).assertIsDisplayed()
            compose.onNodeWithText(row.value.passengerName, useUnmergedTree = true).assertIsDisplayed()
        }
        assertInitial("Ә", "/media/missing.png")
        compose.runOnIdle { row.value = row.value.copy(passengerName = "Рәмил") }
        assertInitial("Р", "/media/missing.png")
        compose.onNodeWithText("Ә", useUnmergedTree = true).assertDoesNotExist()
        compose.runOnIdle { row.value = row.value.copy(passengerName = "Гөл", passengerAvatar = "/media/corrupt.png") }
        assertInitial("Г", "/media/corrupt.png")
        compose.onNodeWithText("Р", useUnmergedTree = true).assertDoesNotExist()
        compose.runOnIdle { row.value = row.value.copy(passengerAvatar = "/media/pax.png") }
        assertPhotoDisplayed()
        compose.onNodeWithText("Г", useUnmergedTree = true).assertDoesNotExist()
        compose.runOnIdle { row.value = row.value.copy(passengerName = "   ", passengerAvatar = "") }
        compose.onNodeWithText("?", useUnmergedTree = true).assertIsDisplayed()
        val expected = listOf("/media/missing.png", "/media/corrupt.png", "/media/pax.png")
        assertEquals(expected, publicMediaRequests.toList())
        assertEquals(expected.map { "GET $it" }, requests.toList())
        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
            putString("avatarFallback", "404=Ә, undecodable=Г, replacement=pixels, blank=?")
            putString("avatarFallbackRequests", requests.joinToString(" | "))
        })
    }

    private fun assertPhotoDisplayed() {
        compose.waitUntil(45000) {
            if ("/media/pax.png" !in publicMediaRequests) return@waitUntil false
            val pixels = compose.onRoot().captureToImage().toPixelMap()
            var matching = 0
            for (y in 0 until pixels.height step 4) for (x in 0 until pixels.width step 4) {
                val pixel = pixels[x, y]
                if (pixel.red in 0.79f..0.83f && pixel.green in 0.05f..0.10f && pixel.blue in 0.86f..0.90f) matching++
            }
            matching >= 32
        }
    }
}
