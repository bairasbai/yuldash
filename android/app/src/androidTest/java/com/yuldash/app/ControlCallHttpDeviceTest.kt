package com.yuldash.app

import android.os.SystemClock
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.ComposeTimeoutException
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.isDisplayed
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToIndex
import androidx.compose.ui.test.printToString
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.parseNoShowTerms
import com.yuldash.app.data.parseBookingDetailsDto
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.NoShowTerms
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicInteger

class ControlCallHttpDeviceTest : RequestFeedHttpDeviceTest() {
    private data class RoleReply(
        val code: Int,
        val status: String? = null,
        val epoch: Int? = null,
        val started: Boolean = false,
        val waitSeconds: Int? = null,
    )

    private val roleReplies = CopyOnWriteArrayList<RoleReply>()
    @Volatile private var coldMountObserved = false
    @Volatile private var coldHoldNoShow: Boolean? = null
    @Volatile private var confirmedEpoch: Int? = null
    @Volatile private var dialed: String? = null
    @Volatile private var minorPassenger = false
    @Volatile private var guardianPhone = "+7 (999) 000-33-44"
    @Volatile private var changeEpochOnContactRead = false
    @Volatile private var contactBlocked = false
    @Volatile private var loseConfirmationResponse = false
    @Volatile private var roleUnavailable = false
    @Volatile private var serverAccepted = false
    @Volatile private var serverEpoch = 3
    @Volatile private var serverStatus = "confirmed"
    @Volatile private var recordedReview: Pair<Int, Boolean>? = null

    @Before fun authenticateDriver() {
        ApiClient.saveToken("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIn0.synthetic-signature")
        ApiClient.saveRole("driver")
    }

    override fun reply(request: RecordedRequest): MockResponse = when ("${request.method} ${request.path}") {
        "GET /bookings/47/control-call/contact?epoch=3" -> {
            if (changeEpochOnContactRead) serverEpoch = 4
            val number = if (minorPassenger) guardianPhone else "+7 (999) 000-11-22"
            if (serverEpoch != 3 || contactBlocked || number.isBlank()) MockResponse().setResponseCode(409)
            else MockResponse().setBody(JSONObject()
                .put("number", number.filter { it in '0'..'9' || it == '+' })
                .put("guardian", minorPassenger).toString())
        }
        "GET /bookings/47/details" -> MockResponse().setBody(
            guardianDetails(if (contactBlocked) "" else guardianPhone).toString(),
        )
        "POST /bookings/47/control-call" -> {
            confirmedEpoch = JSONObject(request.body.readUtf8()).getInt("epoch")
            if (loseConfirmationResponse) MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
            else MockResponse().setBody(accepted().toString())
        }
        "GET /bookings/47/role" -> role()
        "POST /bookings/47/control-call/reconciliation" -> {
            val body = JSONObject(request.body.readUtf8())
            assertEquals(setOf("epoch", "continued"), body.keys().asSequence().toSet())
            recordedReview = body.getInt("epoch") to body.getBoolean("continued")
            MockResponse().setBody("""{"state":"pending","continued":${recordedReview?.second}}""")
        }
        else -> MockResponse().setResponseCode(404)
    }

    @Test fun russianLight() = verify(AppLanguage.Ru, false)
    @Test fun russianDark() = verify(AppLanguage.Ru, true)
    @Test fun bashkirLight() = verify(AppLanguage.Ba, false)
    @Test fun bashkirDark() = verify(AppLanguage.Ba, true)

    @Test fun minorUsesGuardianAndRequiresSeparateConfirmation() {
        minorPassenger = true
        mount()
        dialAndConfirm("+79990003344")
        compose.waitUntil(6000) { confirmedEpoch == 3 }
    }

    @Test fun minorWithoutGuardianNeverFallsBackToPassengerPhone() {
        minorPassenger = true
        guardianPhone = ""
        mount()
        assertContactStaysClosed()
    }

    @Test fun changedEpochAtContactReadKeepsDialerClosed() {
        changeEpochOnContactRead = true
        mount()
        assertContactStaysClosed()
        assertEquals(4, serverEpoch)
    }

    @Test fun blockAtContactReadKeepsDialerClosedWithoutChangingEpoch() {
        minorPassenger = true
        contactBlocked = true
        mount()
        assertContactStaysClosed()
        assertEquals(3, serverEpoch)
    }

    @Test fun ordinaryGuardianCardRussianLight() = guardianCardChecksBookingAfterBlock(AppLanguage.Ru, false)
    @Test fun ordinaryGuardianCardRussianDark() = guardianCardChecksBookingAfterBlock(AppLanguage.Ru, true)
    @Test fun ordinaryGuardianCardBashkirLight() = guardianCardChecksBookingAfterBlock(AppLanguage.Ba, false)
    @Test fun ordinaryGuardianCardBashkirDark() = guardianCardChecksBookingAfterBlock(AppLanguage.Ba, true)

    private fun guardianCardChecksBookingAfterBlock(lang: AppLanguage, dark: Boolean) {
        val previous = parseBookingDetailsDto(guardianDetails(guardianPhone))
        val owner = ApiClient.queueSessionGeneration()
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides lang) {
                    DriverGuardianContactCard(previous, owner, isCurrent = { true },
                        canDial = { driverGuardianContact(it, "confirmed") != null })
                }
            }
        }
        val label = if (lang == AppLanguage.Ru) "Позвонить взрослому" else "Оло кешегә шылтыратырға"
        val error = if (lang == AppLanguage.Ru) "Не удалось открыть контакт. Попробуй ещё раз."
            else "Бәйләнеште асып булманы. Ҡабатлап ҡара."
        val call = compose.onNodeWithText(label)
        call.assertIsDisplayed()
        assertEquals(0, requests.count { it == "GET /bookings/47/details" })
        contactBlocked = true
        call.performClick()
        compose.waitUntil(6000) { compose.onNodeWithText(error).isDisplayed() }
        assertEquals(1, requests.count { it == "GET /bookings/47/details" })
        assertEquals(0, requests.count { it == "POST /bookings/47/control-call" })
    }

    private fun guardianDetails(number: String) = JSONObject()
        .put("booking_id", 47).put("ride_id", 84).put("role", "driver").put("status", "confirmed")
        .put("contact_unlocked", true).put("minor_passenger", true)
        .put("minor_guardian_name", if (number.isBlank()) "" else "Тестовый взрослый")
        .put("minor_guardian_phone", number)

    @Test fun activeTripRestoresNoShowAfterLiveAccessAndReopening() {
        val liveAccess = mutableStateOf(false)
        val reopened = mutableStateOf(false)
        val showItem = mutableStateOf(true)
        val bookingId = mutableStateOf(47)
        val sends = AtomicInteger()
        val sentBooking = AtomicInteger()
        val generation = ApiClient.queueSessionGeneration()
        val waiting = parseNoShowTerms(accepted().put("no_show_wait_sec", 600))
        val eligible = parseNoShowTerms(accepted().put("no_show_wait_sec", 0))
        val decisions = DriverDecisionUi(
            blocked = { false }, confirm = {}, confirmAssisted = {}, confirmChildRestraint = { _, _ -> },
            confirmBaggage = { _, _ -> }, decline = {}, noShow = {
                sentBooking.set(it)
                sends.incrementAndGet()
                Result.failure(IllegalStateException("Synthetic no-show reply"))
            },
            driverStatus = { _, _ -> error("Unexpected driver status command") }, hasPending = false, recovery = null,
        )
        compose.setContent {
            YuldashTheme(darkTheme = false) {
                CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                    key(reopened.value) {
                        val content = rememberActiveControlCallContent(
                            bookingId.value, "confirmed", if (reopened.value) eligible else waiting, decisions,
                            isCurrent = { liveAccess.value }, owner = generation, liveAccess = liveAccess.value,
                        ) { error("Unexpected applied no-show") }
                        content?.confirmation?.invoke()
                        LazyColumn(Modifier.testTag("activeTripControlCallList")) {
                            items(12) { Text("Участок $it", Modifier.height(112.dp)) }
                            if (showItem.value) item(key = "trip-control-call") { content?.item?.invoke() }
                            item { Text("Поделиться поездкой с близким") }
                        }
                    }
                }
            }
        }
        val list = compose.onNodeWithTag("activeTripControlCallList")
        val noShow = compose.onNodeWithText("Не пришёл")
        list.performScrollToIndex(12)
        noShow.assertDoesNotExist()
        compose.runOnIdle { liveAccess.value = true }
        compose.waitUntil(10_000) { noShow.isDisplayed() }
        noShow.assertIsNotEnabled()

        list.performScrollToIndex(0)
        compose.runOnIdle { reopened.value = true }
        list.performScrollToIndex(12)
        compose.waitUntil(10_000) { noShow.isDisplayed() }
        noShow.assertIsEnabled()

        val confirmation = compose.onNodeWithText("Точно не пришёл?")
        noShow.performClick()
        confirmation.assertIsDisplayed()
        compose.runOnIdle { showItem.value = false }
        confirmation.assertIsDisplayed()
        assertEquals(0, sends.get())

        compose.runOnIdle { liveAccess.value = false }
        confirmation.assertDoesNotExist()
        noShow.assertDoesNotExist()
        compose.runOnIdle {
            liveAccess.value = true
            showItem.value = true
        }
        list.performScrollToIndex(12)
        compose.waitUntil(10_000) { noShow.isDisplayed() }
        confirmation.assertDoesNotExist()
        assertEquals(0, sends.get())

        noShow.performClick()
        confirmation.assertIsDisplayed()
        compose.runOnIdle { bookingId.value = 48 }
        confirmation.assertDoesNotExist()
        compose.waitUntil(10_000) { noShow.isDisplayed() }
        assertEquals(0, sends.get())

        noShow.performClick()
        compose.onNodeWithText("Да, не пришёл").performClick()
        compose.waitUntil(10_000) { sends.get() == 1 }
        compose.waitForIdle()
        assertEquals(1, sends.get())
        assertEquals(48, sentBooking.get())
        assertEquals(0, requests.count { it == "POST /bookings/47/control-call" })
    }

    @Test fun acceptedCallRecoversOriginalDeadlineAfterRemount() {
        loseConfirmationResponse = true
        mount()
        dialAndConfirm {
            roleUnavailable = true
            serverAccepted = true
        }
        waitForButton("rideshareRetryControlCall")
        assertEquals(3, confirmedEpoch)
        assertEquals(RoleReply(503), roleReplies.lastOrNull())
        compose.onNodeWithText("Не пришёл").assertDoesNotExist()
        val repliesBeforeRemount = roleReplies.size
        remount()
        val deadline = SystemClock.elapsedRealtime() + 10_000
        recoveryStage("cold mount", deadline) { coldMountObserved }
        recoveryStage("fresh role response", deadline) { roleReplies.size > repliesBeforeRemount }
        assertEquals("First role response after remount", RoleReply(200, "confirmed", 3, true, 600),
            roleReplies[repliesBeforeRemount])
        recoveryStage("server deadline published", deadline) {
            val terms = shownTerms
            val call = terms?.controlCall
            terms?.noShowAt == "2090-04-10T07:10:00" && call?.epoch == 3 &&
                call.started && !call.reviewPending && call.eligibleAtElapsedMs != null
        }
        recoveryStage("no-show released by local gate", deadline) { coldHoldNoShow == false }
        recoveryStage("no-show semantics", deadline) { compose.onNodeWithText("Не пришёл").isDisplayed() }
        compose.onNodeWithText("Не пришёл").assertIsNotEnabled()
        assertEquals(1, requests.count { it == "POST /bookings/47/control-call" })
        assertEquals(null, recordedReview)
        assertEquals("2090-04-10T07:10:00", shownTerms?.noShowAt)
    }

    @Test fun explicitOfflineContinuationIsRecoveredAndSentWithoutReplayingCall() {
        loseConfirmationResponse = true
        mount()
        dialAndConfirm { roleUnavailable = true }
        waitForButton("rideshareContinueControlCall")
        compose.onNodeWithTag("rideshareContinueControlCall").performClick()
        compose.waitUntil(10_000) {
            compose.onNodeWithText("Можно продолжить с остальными. Отметка ждёт связи, место за пассажиром.").isDisplayed()
        }
        assertEquals(null, recordedReview)
        remount()
        compose.waitUntil(10_000) {
            compose.onNodeWithText("Поездку можно продолжить с остальными. Место пассажира сохранено, звонок на сверке.").isDisplayed()
        }
        assertEquals(3 to true, recordedReview)
        assertEquals(1, requests.count { it == "POST /bookings/47/control-call" })
        compose.onNodeWithText("Не пришёл").assertDoesNotExist()
    }

    @Test fun changedMeetingEpochDoesNotReconcileTheOldAttempt() {
        loseConfirmationResponse = true
        mount()
        dialAndConfirm { roleUnavailable = true }
        waitForButton("rideshareRetryControlCall")
        serverEpoch = 4
        remount()
        compose.waitUntil(10_000) { shownTerms?.controlCall?.epoch == 4 }
        assertEquals(1, requests.count { it == "POST /bookings/47/control-call" })
        assertEquals(null, recordedReview)
        compose.onNodeWithText("Не пришёл").assertDoesNotExist()
    }

    @Test fun offlineContinuationReachesTheSameReviewAfterAnotherDeviceBoardsPassenger() {
        loseConfirmationResponse = true
        mount()
        dialAndConfirm()
        compose.waitUntil(10_000) { requests.count { it == "GET /bookings/47/role" } >= 2 }
        waitForButton("rideshareContinueControlCall")
        assertEquals(3 to false, recordedReview)

        roleUnavailable = true
        compose.onNodeWithTag("rideshareContinueControlCall").performClick()
        compose.waitUntil(10_000) {
            compose.onNodeWithText("Можно продолжить с остальными. Отметка ждёт связи, место за пассажиром.").isDisplayed()
        }
        assertEquals(3 to false, recordedReview)

        serverStatus = "onboard"
        remount(onboard = true)
        compose.waitUntil(10_000) { compose.onNodeWithText("Продолжение записано в дело о посадке.").isDisplayed() }
        assertEquals(3 to true, recordedReview)
        assertEquals(2, requests.count { it == "POST /bookings/47/control-call/reconciliation" })
        assertEquals(1, requests.count { it == "POST /bookings/47/control-call" })
        assertEquals(1, requests.count { it == "GET /bookings/47/control-call/contact?epoch=3" })
        compose.onNodeWithTag("rideshareContinueControlCall").assertDoesNotExist()
        compose.onNodeWithTag("rideshareControlCall").assertDoesNotExist()
        compose.onNodeWithText("Не пришёл").assertDoesNotExist()
    }

    @Volatile private var shownTerms: NoShowTerms? = null
    private val coldTerms = mutableStateOf(false)
    private val onboardTrip = mutableStateOf(false)

    private fun verify(lang: AppLanguage, dark: Boolean) {
        val ru = lang == AppLanguage.Ru
        mount(lang, dark)
        dialAndConfirm()
        compose.waitUntil(6000) { confirmedEpoch != null }
        assertEquals(3, confirmedEpoch)
        assertEquals(1, requests.count { it == "POST /bookings/47/control-call" })
        compose.waitUntil(6000) { compose.onNodeWithText(if (ru) "Не пришёл" else "Килмәне").isDisplayed() }
        compose.onNodeWithText(if (ru) "Не пришёл" else "Килмәне").assertIsNotEnabled()
    }

    private fun mount(lang: AppLanguage = AppLanguage.Ru, dark: Boolean = false) {
        val initial = parseNoShowTerms(required(3))
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides lang) {
                    if (onboardTrip.value) {
                        val content = rememberActiveControlCallContent(
                            47, "onboard", null, null, { true }, ApiClient.queueSessionGeneration(), liveAccess = true,
                        ) { error("No-show must be disabled") }
                        LazyColumn {
                            item(key = "trip-control-call") { content?.item?.invoke() }
                        }
                        return@CompositionLocalProvider
                    }
                    var terms by remember { mutableStateOf<NoShowTerms?>(initial.takeUnless { coldTerms.value }) }
                    val call = terms?.controlCall
                    var holdNoShow by remember { mutableStateOf(true) }
                    SideEffect {
                        if (coldTerms.value) {
                            coldMountObserved = true
                            coldHoldNoShow = holdNoShow
                        }
                    }
                    ControlCallAction(47, terms, false, { result ->
                        shownTerms = result
                        terms = result
                    }, launchDialer = { dialed = it; true }, onHoldNoShow = { holdNoShow = it })
                    if (call?.started == true && !call.reviewPending && !holdNoShow) {
                        NoShowButton(47, send = { error("No-show must be disabled") }, onSent = {}, onBoarded = {},
                            locked = !rememberControlCallOpen(call.eligibleAtElapsedMs))
                    }
                }
            }
        }
    }

    private fun assertContactStaysClosed() {
        waitForButton("rideshareControlCall")
        compose.onNodeWithTag("rideshareControlCall").performClick()
        compose.waitUntil(6000) {
            compose.onNodeWithText("Не удалось открыть контакт. Попробуй ещё раз.").isDisplayed()
        }
        assertEquals(null, dialed)
        compose.onNodeWithTag("rideshareConfirmControlCall").assertDoesNotExist()
        assertEquals(0, requests.count { it == "POST /bookings/47/control-call" })
    }

    private fun dialAndConfirm(expectedPhone: String = "+79990001122", beforeConfirm: () -> Unit = {}) {
        val dial = compose.onNodeWithTag("rideshareControlCall")
        compose.onNodeWithTag("rideshareConfirmControlCall").assertDoesNotExist()
        waitForButton("rideshareControlCall")
        dial.performClick()
        compose.waitUntil(6000) { dialed != null }
        assertEquals(expectedPhone, dialed)
        assertEquals(0, requests.count { it == "POST /bookings/47/control-call" })
        beforeConfirm()
        compose.onNodeWithTag("rideshareConfirmControlCall").performClick()
    }

    private fun waitForButton(tag: String) {
        compose.waitUntil(10_000) { compose.onAllNodes(hasTestTag(tag) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
    }

    private fun recoveryStage(stage: String, deadline: Long, ready: () -> Boolean) {
        try {
            compose.waitUntil((deadline - SystemClock.elapsedRealtime()).coerceAtLeast(1L)) { ready() }
        } catch (failure: ComposeTimeoutException) {
            val tree = runCatching { compose.onRoot().printToString() }.getOrDefault("<no semantics root>")
            throw AssertionError(
                "$stage; coldMount=$coldMountObserved; roleReplies=$roleReplies; terms=$shownTerms; " +
                    "hold=$coldHoldNoShow; review=$recordedReview; requests=$requests\n$tree",
                failure,
            )
        }
    }

    private fun remount(onboard: Boolean = false) {
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        roleUnavailable = false
        compose.runOnIdle {
            coldTerms.value = true
            onboardTrip.value = onboard
            mounted.value = true
        }
    }

    private fun role(): MockResponse {
        if (roleUnavailable) {
            roleReplies += RoleReply(503)
            return MockResponse().setResponseCode(503)
        }
        val review = recordedReview
        val terms = when {
            review != null -> JSONObject().put("control_call_epoch", review.first)
                .put("control_call_review_pending", true).put("control_call_review_continued", review.second)
            serverAccepted -> accepted()
            else -> required(serverEpoch)
        }
        val body = terms.put("role", "driver").put("status", serverStatus)
        roleReplies += RoleReply(200, body.getString("status"),
            body.optInt("control_call_epoch", -1).takeIf { it >= 0 }, body.optBoolean("control_call_started"),
            body.optInt("no_show_wait_sec", -1).takeIf { it >= 0 })
        return MockResponse().setBody(body.toString())
    }

    private fun required(epoch: Int) = JSONObject().put("control_call_required", true)
        .put("control_call_epoch", epoch).put("control_call_wait_sec", 0)

    private fun accepted() = JSONObject().put("control_call_started", true).put("control_call_epoch", 3)
        .put("no_show_wait_sec", 600).put("no_show_at", "2090-04-10T07:10:00")
}
