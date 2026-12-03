package com.yuldash.app

import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasScrollToNodeAction
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.performScrollToNode
import androidx.lifecycle.ViewModelProvider
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.OfflineTripSnapshots
import androidx.compose.ui.test.isDisplayed
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList

class AgreedDetourReportDeviceTest : RequestFeedHttpDeviceTest() {
    private val sent = CopyOnWriteArrayList<JSONObject>()
    private val readAgain = mutableIntStateOf(0)
    @Volatile private var refreshFails = false
    @Volatile private var reportRecorded = false
    @Volatile private var opened = 0
    @Volatile private var observedCancelled = false
    @Volatile private var appEntry: Screen? = null

    override fun reply(request: RecordedRequest): MockResponse = when ("${request.method} ${request.path}") {
        "GET /bookings/47/role" -> {
            val empty = reportRecorded
            val appStatus = when {
                appEntry == Screen.Booking || empty -> "cancelled"
                appEntry == Screen.ActiveTrip -> "onboard"
                else -> "confirmed"
            }
            if (refreshFails) MockResponse().setResponseCode(503)
            else MockResponse().setBody(JSONObject().apply {
                put("role", "passenger")
                put("status", appStatus)
                if (appStatus == "onboard") put("onboard_at", "2026-11-01T10:00:00")
                put("driver_phase", "departed")
                put("peer_id", 19)
                put("cancelled_in_transit", empty && appEntry != Screen.Booking)
                if (!empty) put("detour_report_options", org.json.JSONArray(if (appEntry == Screen.Booking)
                    """[{"kind":"pickup","proposal_id":"before","proposal_version":1}]"""
                else if (sent.isEmpty())
                    """[{"kind":"pickup","proposal_id":"before","proposal_version":1},
                        {"kind":"dropoff","proposal_id":"drop","proposal_version":2}]"""
                else """[{"kind":"pickup","proposal_id":"after","proposal_version":3}]"""))
            }.toString())
        }
        "GET /bookings/47/details" -> {
            val cancelled = appEntry == Screen.Booking || reportRecorded
            val status = if (cancelled) "cancelled" else "onboard"
            MockResponse().setBody(JSONObject().apply {
                put("booking_id", 47)
                put("ride_id", 84)
                put("role", "passenger")
                put("status", status)
                put("detour_report_available", appEntry == Screen.Booking && !reportRecorded)
                put("driver_name", "Тестовый водитель")
                put("cancelled_in_transit", reportRecorded && appEntry == Screen.ActiveTrip)
                if (!cancelled) put("onboard_at", "2026-11-01T10:00:00")
            }.toString())
        }
        "GET /incidents/91" -> MockResponse().setBody("""
            {"id":91,"booking_id":47,"type":"rideshare_agreed_detour","status":"under_review",
             "description":"Заезд сорвался у остановки.","my_role":"reporter"}
        """.trimIndent())
        "GET /me" -> MockResponse().setBody("""{"id":11,"role":"passenger","name":"Тестовый пассажир"}""")
        "GET /bookings/47/messages", "GET /bookings/mine", "GET /rides" ->
            MockResponse().setBody("""{"items":[]}""")
        "POST /incidents" -> {
            sent += JSONObject(request.body.readUtf8())
            if (appEntry != null) {
                if (appEntry == Screen.ActiveTrip && sent.size == 1) {
                    reportRecorded = true
                    MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                } else MockResponse().setBody("""{"id":91,"booking_id":47,"type":"rideshare_agreed_detour","status":"under_review"}""")
            } else when (sent.size) {
                1 -> MockResponse().setResponseCode(409).setBody("""
                    {"detail":{"ru":"Условия заезда изменились.","ba":"Өҫтәмә инеү шарттары үҙгәрҙе.",
                    "code":"detour_case_terms_changed"}}
                """.trimIndent())
                2 -> {
                    reportRecorded = true
                    MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
                }
                else -> MockResponse().setBody("""{"id":91,"booking_id":47,"type":"rideshare_agreed_detour","status":"under_review"}""")
            }
        }
        else -> MockResponse().setResponseCode(404)
    }

    @Test fun russianLight() = verify(AppLanguage.Ru, false)
    @Test fun russianDark() = verify(AppLanguage.Ru, true)
    @Test fun bashkirLight() = verify(AppLanguage.Ba, false)
    @Test fun bashkirDark() = verify(AppLanguage.Ba, true)

    @Test fun activeTripCancellationKeepsTheExactRetryAndOpensTheReturnedIncident() {
        appEntry = Screen.ActiveTrip
        val vm = mountApp(Screen.ActiveTrip)
        openAppReport()
        compose.onNodeWithTag("detourReportChoicepickup").performClick()
        compose.onNodeWithTag("detourReportDescription").performTextInput("Заезд сорвался у остановки.")
        compose.onNodeWithTag("detourReportSubmit").performClick()
        compose.waitUntil(10_000) { compose.onNodeWithText("Повторить отправку").isDisplayed() }
        assertEquals(1, sent.size)
        compose.waitUntil(25_000) {
            OfflineTripSnapshots.terminal(47)?.inTransit == true &&
                compose.onAllNodesWithTag("cancelledInTransit").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(Screen.ActiveTrip, vm.screen.value)
        compose.onNodeWithText("Повторить отправку").performClick()
        assertOpenedIncident(vm)
        assertEquals(2, sent.size)
        assertEquals(sent[0].toString(), sent[1].toString())
    }

    @Test fun cancelledBeforeBoardingOpensTheReturnedIncidentFromBookingDetails() {
        appEntry = Screen.Booking
        val vm = mountApp(Screen.Booking)
        openAppReport()
        compose.onNodeWithTag("detourReportChoicedropoff").assertDoesNotExist()
        compose.onNodeWithTag("detourReportChoicepickup").performClick()
        compose.onNodeWithTag("detourReportDescription").performTextInput("Заезд сорвался у остановки.")
        compose.onNodeWithTag("detourReportSubmit").performClick()
        assertOpenedIncident(vm)
        assertEquals(1, sent.size)
        assertEquals("pickup", sent.single().getJSONObject("detour").getString("kind"))
    }

    private fun mountApp(screen: Screen): YuldashViewModel {
        ApiClient.saveToken("e30.eyJzdWIiOiIxMSJ9.fixture")
        ApiClient.saveRole("passenger")
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        AppPrefs.setLanguage(context, AppLanguage.Ru)
        context.getSharedPreferences("yuldash_prefs", 0).edit().putBoolean("onboarding_completed", false).commit()
        val vm = ViewModelProvider(compose.activity)[YuldashViewModel::class.java]
        compose.runOnUiThread {
            vm.screen.value = screen
            vm.activeBookingId.value = 47
            vm.selectedRide.value = bookingLinkStubRide(47).copy(id = "84")
        }
        compose.setContent { YuldashTheme { if (mounted.value) YuldashApp() } }
        return vm
    }

    private fun openAppReport() {
        val scroll = hasScrollToNodeAction() and SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange)
        compose.waitUntil(15_000) { compose.onAllNodes(scroll).fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodes(scroll)[0].performScrollToNode(hasTestTag("detourReportOpen"))
        compose.onNodeWithTag("detourReportOpen").performClick()
    }

    private fun assertOpenedIncident(vm: YuldashViewModel) {
        compose.waitUntil(10_000) {
            vm.screen.value == Screen.IncidentDetail && vm.incidentId.value == 91 &&
                requests.contains("GET /incidents/91")
        }
        compose.onNodeWithText("Заезд сорвался у остановки.").assertExists()
    }

    private fun verify(language: AppLanguage, dark: Boolean) {
        ApiClient.saveToken("e30.eyJzdWIiOiIxMSJ9.fixture")
        ApiClient.saveRole("passenger")
        val ru = language == AppLanguage.Ru
        val generation = ApiClient.queueSessionGeneration()
        val draft = "Водитель не приехал к согласованной остановке."
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    val state = remember { AgreedDetourReportState(47, generation) }
                    LaunchedEffect(readAgain.intValue) {
                        val access = readAgreedDetourOptions(47, generation).getOrThrow()
                        state.accept(access)
                        observedCancelled = access.options.isEmpty()
                    }
                    if (observedCancelled) Text(appText("Поездку отменили в пути", "Сәфәр юлда кире алынды"))
                    AgreedDetourReportButton(state)
                    AgreedDetourReportDialog(state, { true }, { opened = it })
                }
            }
        }
        compose.waitUntil(10_000) { compose.onNodeWithTag("detourReportOpen").isDisplayed() }
        compose.onNodeWithTag("detourReportOpen").performClick()
        compose.onNodeWithTag("detourReportChoicedropoff").assertExists()
        compose.onNodeWithTag("detourReportDescription").performTextInput(draft)
        val submit = compose.onNodeWithTag("detourReportSubmit")
        submit.assertIsNotEnabled()
        compose.onNodeWithTag("detourReportChoicepickup").performClick()
        submit.performClick()
        val refreshLabel = if (ru) "Обновить бронь" else "Бронде яңыртыу"
        compose.waitUntil(10_000) { compose.onNodeWithText(refreshLabel).isDisplayed() }
        assertEquals(1, sent.size)

        refreshFails = true
        compose.onNodeWithText(refreshLabel).performClick()
        val refreshError = if (ru) "Не получилось обновить бронь. Попробуй ещё раз." else "Бронде яңыртып булманы. Тағы бер тапҡыр ҡара."
        compose.waitUntil(10_000) { compose.onNodeWithText(refreshError).isDisplayed() }
        compose.onNodeWithText(refreshLabel).assertExists()
        assertEquals(1, sent.size)
        refreshFails = false
        compose.onNodeWithText(refreshLabel).performClick()
        compose.waitUntil(10_000) { !compose.onNodeWithTag("detourReportChoicedropoff").isDisplayed() }
        submit.assertIsNotEnabled()
        compose.onNodeWithTag("detourReportChoicepickup").performClick()
        submit.performClick()
        val retryLabel = if (ru) "Повторить отправку" else "Ҡабат ебәреү"
        compose.waitUntil(10_000) { compose.onNodeWithText(retryLabel).isDisplayed() }
        assertTrue(reportRecorded)
        assertEquals(2, sent.size)
        compose.runOnIdle { readAgain.intValue++ }
        compose.waitUntil(10_000) { observedCancelled }
        compose.onNodeWithTag("detourReportOpen").assertDoesNotExist()
        compose.onNodeWithText(retryLabel).performClick()
        compose.waitUntil(10_000) { opened > 0 }
        assertEquals(91, opened)
        assertEquals(3, sent.size)
        sent.forEach {
            assertEquals(setOf("booking_id", "respondent_id", "type", "description", "detour"), it.keys().asSequence().toSet())
            assertEquals(47, it.getInt("booking_id"))
            assertEquals(19, it.getInt("respondent_id"))
            assertEquals(draft, it.getString("description"))
            assertEquals("rideshare_agreed_detour", it.getString("type"))
        }
        assertEquals(1, sent[0].getJSONObject("detour").getInt("proposal_version"))
        assertEquals(3, sent[1].getJSONObject("detour").getInt("proposal_version"))
        assertEquals("after", sent[1].getJSONObject("detour").getString("proposal_id"))
        assertEquals("pickup", sent[1].getJSONObject("detour").getString("kind"))
        assertEquals(sent[1].toString(), sent[2].toString())
        compose.onNodeWithTag("detourReportDialog").assertDoesNotExist()
    }
}
