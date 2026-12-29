package com.yuldash.app

import android.os.Bundle
import android.os.Process
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ColdTripPassport
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.SnapshotPersistence
import com.yuldash.app.data.TripPassStore
import com.yuldash.app.ui.theme.YuldashTheme
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TestRule
import org.junit.runner.RunWith
import java.net.InetAddress
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

@RunWith(AndroidJUnit4::class)
class ColdTripPassportProcessInstrumentedTest {
    private val compose by lazy { createAndroidComposeRule<ComponentActivity>() }

    @get:Rule val coldActivity = TestRule { base, description ->
        if (InstrumentationRegistry.getArguments().getString("v5206PassportPhase") == "cold") {
            compose.apply(base, description)
        } else base
    }

    @Test fun runOwnedPhase() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        val phase = args.getString("v5206PassportPhase")
        assumeTrue(phase in setOf("prepare", "cold"))
        val context = instrumentation.targetContext.applicationContext
        require(ApiClient.apiBase() == "http://127.0.0.1:$port") { "Use only the isolated local APK" }
        ApiClient.init(context)
        OfflineTripSnapshots.init(context)
        TripPassStore.init(context)
        if (phase == "prepare") {
            runBlocking { prepare() }
        } else {
            val passport = runBlocking { restore() }
            val language = if (args.getString("v5206Language") == "ba") AppLanguage.Ba else AppLanguage.Ru
            val dark = args.getString("v5206Dark") == "true"
            compose.setContent {
                YuldashTheme(darkTheme = dark) {
                    CompositionLocalProvider(LocalAppLanguage provides language) {
                        ColdTripPassportCard(passport, isCurrent = { OfflineTripSnapshots.canDrawCold(passport) }, onHide = {})
                    }
                }
            }
            compose.onNodeWithText(if (language == AppLanguage.Ba) "Сәфәр паспорты" else "Паспорт поездки")
                .assertIsDisplayed()
            compose.onNodeWithText("Уфа → Сибай").assertIsDisplayed()
            compose.onNodeWithText("QA-plate").assertIsDisplayed()
            compose.onNodeWithText(if (language == AppLanguage.Ba) "Ултырыу коды" else "Код посадки",
                useUnmergedTree = true).assertDoesNotExist()
            compose.onNodeWithText(code, useUnmergedTree = true).assertDoesNotExist()
        }
        instrumentation.sendStatus(0, Bundle().apply {
            putString("passport_phase", phase)
            putInt("passport_pid", Process.myPid())
            putBoolean("used_code_absent", true)
        })
    }

    private suspend fun prepare() {
        check(!ApiClient.isLoggedIn()) { "Use only a fresh, isolated Android install" }
        val boarded = AtomicBoolean(false)
        val codeReads = AtomicInteger()
        val context = InstrumentationRegistry.getInstrumentation().targetContext.applicationContext
        MockWebServer().use { server ->
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (request.getHeader("Authorization") != "Bearer $token") return MockResponse().setResponseCode(401)
                    val status = if (boarded.get()) "onboard" else "confirmed"
                    val state = JSONObject().put("role", "passenger").put("status", status)
                    if (boarded.get()) state.put("onboard_at", "2026-12-27T18:00:00Z")
                    val body = when (request.path) {
                        "/me" -> JSONObject().put("id", 7).put("created_at", "2026-01-01T00:00:00Z")
                        "/bookings/$id/role" -> state
                        "/bookings/$id/details" -> state.put("booking_id", id).put("ride_id", 33)
                            .put("contact_unlocked", true).put("from_city", "Уфа").put("to_city", "Сибай")
                            .put("depart_at", "2026-12-27T17:30:00Z").put("seats", 1)
                            .put("driver_car", "QA Car").put("driver_plate", "QA-plate")
                            .put("driver_phone", "+70000000000")
                        "/bookings/$id/boarding-code" -> JSONObject().put("code", code).also { codeReads.incrementAndGet() }
                        else -> return MockResponse().setResponseCode(404)
                    }
                    return MockResponse().setHeader("Content-Type", "application/json").setBody(body.toString())
                }
            }
            server.start(InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1)), port)
            ApiClient.saveToken(token)
            val owner = requireNotNull(OfflineTripSnapshots.currentOwner())
            ApiClient.getBookingDetails(id).getOrThrow()
            assertEquals(code, ApiClient.getBoardingCode(id).getOrThrow())
            var pass = requireNotNull(OfflineTripSnapshots.privatePass(id))
            assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.saveColdPassport(context, pass))
            assertEquals(code, TripPassStore.readSecureCandidate(context, owner, id)?.pass?.boardingCode)
            boarded.set(true)
            assertEquals("onboard", ApiClient.getTripState(id).getOrThrow().status)
            assertEquals("", TripPassStore.readSecureCandidate(context, owner, id)?.pass?.boardingCode)
            assertNull(OfflineTripSnapshots.currentBoardingCode(id))
            ApiClient.getBookingDetails(id).getOrThrow()
            pass = requireNotNull(OfflineTripSnapshots.privatePass(id))
            assertEquals(SnapshotPersistence.COMMITTED, OfflineTripSnapshots.saveColdPassport(context, pass))
            assertEquals(1, codeReads.get())
        }
    }

    private suspend fun restore(): ColdTripPassport {
        val owner = requireNotNull(OfflineTripSnapshots.currentOwner())
        val restored = requireNotNull(OfflineTripSnapshots.loadColdPassport(owner, id))
        assertTrue(OfflineTripSnapshots.canDrawCold(restored))
        assertFalse(OfflineTripSnapshots.allowsLive(id))
        assertEquals("Уфа" to "Сибай", restored.pass.fromCity to restored.pass.toCity)
        assertEquals("QA-plate", restored.pass.driverPlate)
        assertEquals("+70000000000", restored.pass.driverPhone)
        assertEquals("", restored.pass.boardingCode)
        return restored
    }

    private companion object {
        const val port = 8000
        const val id = 11
        const val code = "4821"
        const val token = "e30.eyJzdWIiOiI3In0.qa"
    }
}
