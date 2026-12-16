package com.yuldash.app

import android.app.Application
import android.content.Context
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiColdRecoveryTest {
    @get:Rule val compose = createComposeRule()
    private val server = MockWebServer()
    private val calls = CopyOnWriteArrayList<String>()
    private val context get() = ApplicationProvider.getApplicationContext<Context>()
    private val mounted = mutableStateOf(true)
    private val generation get() = ApiClient.queueSessionGeneration()
    private val driver = """{"id":71,"role":"driver","driver_id":11,"status":"arriving"}"""
    private val passenger = """{"id":92,"role":"passenger","driver_id":12,"status":"onboard"}"""
    @Volatile private var assignment = """{"order_id":null}"""
    @Volatile private var assignmentStatus = 200
    @Volatile private var detail = driver
    @Volatile private var detailStatus = 200
    @Volatile private var mine = "[]"
    @Volatile private var holdMine: CountDownLatch? = null

    @Before fun setup() {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.requestUrl!!.encodedPath
                if (path.startsWith("/instant/")) calls += "${request.method} ${request.path}"
                val response = MockResponse().setHeader("Content-Type", "application/json")
                return when (path) {
                    "/instant/driver/assignment" -> response.setResponseCode(assignmentStatus).setBody(assignment)
                    "/instant/orders/70" -> response.setResponseCode(404).setBody("{}")
                    "/instant/orders/71" -> response.setResponseCode(detailStatus).setBody(detail)
                    "/instant/orders/mine" -> {
                        holdMine?.await(10, TimeUnit.SECONDS)
                        response.setBody(mine)
                    }
                    else -> response.setBody("""{"items":[],"unread":0,"role":"passenger"}""")
                }
            }
        }
        server.start()
        ApiClient.resetForTest()
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.init(context)
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
        context.getSharedPreferences("yuldash_prefs", 0).edit()
            .putString("mode_last", "pooling").putBoolean("mode_hint_shown", true).commit()
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        ApiClient.resetForTest()
        server.shutdown()
    }

    private val prefs get() = context.getSharedPreferences("yuldash_prefs", 0)
    private fun coldRecovery() = TaxiRecovery().apply {
        requestCold()
        sessionReady(prefs)
    }

    private fun coldLaunch(target: Screen) {
        val recovery = coldRecovery()
        lateinit var vm: YuldashViewModel
        compose.setContent {
            vm = viewModel()
            // Проверяем переход корня из Splash без Bundle. Карта SDK здесь не нужна.
            if (mounted.value && vm.screen.value != target) {
                CompositionLocalProvider(LocalPoolingNativeMapEnabled provides false) {
                    YuldashTheme { YuldashApp(recovery) }
                }
            }
        }
        compose.waitUntil(15000) { vm.screen.value == target }
        assertTrue(calls.all { it.startsWith("GET ") })
    }

    @Test fun homePermissionPromptWaitsUntilServerChoosesTheTrip() {
        val gate = CountDownLatch(1)
        holdMine = gate
        mine = "[$passenger]"
        val vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.Home
        val frames = CopyOnWriteArrayList<Pair<Screen, Boolean>>()
        val recovery = coldRecovery()
        try {
            compose.setContent {
                if (mounted.value) {
                    val pending = rememberTaxiLaunchPending(vm, prefs, recovery) { error("unexpected driver") }
                    val screen = vm.screen.value
                    androidx.compose.runtime.SideEffect { frames.add(screen to pending) }
                }
            }
            compose.waitUntil(10_000) { calls.any { "/mine" in it } }
            assertTrue((Screen.Home to true) in frames)
            gate.countDown()
            compose.waitUntil(10_000) { (Screen.InstantOrder to false) in frames }
            assertFalse((Screen.Home to false) in frames)
        } finally { gate.countDown() }
    }

    @Test fun passengerReturnsFromPoolingWithoutCreatingAnOrder() {
        mine = "[$passenger]"
        coldLaunch(Screen.InstantOrder)
        assertTrue(calls.any { it.startsWith("GET /instant/orders/mine?") && "active_first=true" in it })
    }

    @Test fun driverReturnsFromSplashWithoutOpeningCabinetOrAcceptingAgain() {
        runBlocking { assertTrue(ApiClient.rememberTaxiDriverOrder(generation, 71)) }
        ApiClient.init(context)
        coldLaunch(Screen.InstantDriverTrip)
        assertTrue("GET /instant/orders/71" in calls)
    }

    @Test fun reassignmentAndTerminalOrdersDoNotRestoreTheDriver() = runBlocking {
        assertTrue(ApiClient.rememberTaxiDriverOrder(generation, 71))
        detail = driver.replace("11", "12")
        assertNull(readColdTaxi(generation, 11, false).destination)
        detail = driver.replace("arriving", "done")
        assertNull(readColdTaxi(generation, 11, false).destination)
        mine = "[$driver]"
        assertNull(readColdTaxi(generation, 11, false).destination)
    }

    @Test fun unavailableDriverReadPreservesIdUntilNetworkReturns() = runBlocking {
        assertTrue(ApiClient.rememberTaxiDriverOrder(generation, 71))
        detailStatus = 503
        val first = readColdTaxi(generation, 11, false)
        assertNull(first.destination)
        assertTrue(first.retry)
        assertEquals(71, ApiClient.recoverableTaxiDriverOrder(generation))
        detailStatus = 200
        assertEquals(71, readColdTaxi(generation, 11, false).destination?.orderId)
        assertTrue(calls.all { it.startsWith("GET ") })
    }

    @Test fun lostAssignmentClearsOnlyTheRejectedDriverHint() = runBlocking {
        assertTrue(ApiClient.rememberTaxiDriverOrder(generation, 71))
        detailStatus = 403
        mine = "[$passenger]"
        assertEquals(Screen.InstantOrder, readColdTaxi(generation, 11, false).destination?.screen)
        assertNull(ApiClient.recoverableTaxiDriverOrder(generation))
    }

    @Test fun expiredSessionDoesNotFallThroughToPassengerRead() = runBlocking {
        assertTrue(ApiClient.rememberTaxiDriverOrder(generation, 71))
        detailStatus = 401
        val result = readColdTaxi(generation, 11, false)
        assertNull(result.destination)
        assertFalse(result.retry)
        assertFalse(ApiClient.isLoggedIn())
        assertFalse(calls.any { "/mine" in it })
    }

    @Test fun assignmentAfterLoginOpensCabinetTripAndRestoresOnlyItsNumber() {
        val vm = YuldashViewModel(SavedStateHandle())
        vm.navigateLocally {
            vm.startHomeTab.value = HomeTab.Profile
            vm.screen.value = Screen.DriverCabinet
        }
        val recovery = TaxiRecovery().apply { afterLogin(vm, generation, prefs) }
        assignment = """{"order_id":71}"""
        val opened = CopyOnWriteArrayList<Int>()
        compose.setContent {
            if (mounted.value) rememberTaxiLaunchPending(vm, prefs, recovery) { opened.add(it) }
        }
        compose.waitUntil(15_000) { vm.screen.value == Screen.InstantDriverTrip }
        assertEquals(listOf(71), opened.toList())
        assertEquals(71, ApiClient.recoverableTaxiDriverOrder(generation))
        assertEquals(listOf("GET /instant/driver/assignment", "GET /instant/orders/71"), calls.toList())
    }

    @Test fun newLoginUsesOnlyNewAccountAndRechecksDriver() = runBlocking {
        assertTrue(ApiClient.rememberTaxiDriverOrder(generation, 70))
        ApiClient.saveToken("header.eyJzdWIiOiIxMiJ9.signature")
        assignment = """{"order_id":71}"""
        assertNull(readColdTaxi(generation, 12, false).destination)
        assertNull(ApiClient.recoverableTaxiDriverOrder(generation))
        assertFalse(calls.any { it.endsWith("/70") })
        detail = driver.replace("11", "12")
        assertEquals(71, readColdTaxi(generation, 12, false).destination?.orderId)
    }

    @Test fun completionAndRevocationDuringLookupNeverReopenOrder() = runBlocking {
        assignment = """{"order_id":71}"""
        detail = driver.replace("arriving", "done")
        assertNull(readColdTaxi(generation, 11, false).destination)
        detailStatus = 403
        assertNull(readColdTaxi(generation, 11, false).destination)
        assertNull(ApiClient.recoverableTaxiDriverOrder(generation))
    }

    @Test fun expiredDriverHintFallsThroughToCurrentAssignmentImmediately() = runBlocking {
        assertTrue(ApiClient.rememberTaxiDriverOrder(generation, 70))
        assignment = """{"order_id":71}"""
        val result = readColdTaxi(generation, 11, false)
        assertEquals(71, result.destination?.orderId)
        assertTrue(result.destination!!.discovered)
        assertEquals(listOf("GET /instant/orders/70", "GET /instant/driver/assignment", "GET /instant/orders/71"), calls.toList())
    }

    @Test fun recoveredNumberCannotReplaceConcurrentAcceptance() = runBlocking {
        assertTrue(ApiClient.rememberTaxiDriverOrder(generation, 97))
        assertFalse(ApiClient.rememberTaxiDriverOrder(generation, 71, onlyIfEmpty = true))
        assertEquals(97, ApiClient.recoverableTaxiDriverOrder(generation))
    }

    @Test fun unsupportedEndpointKeepsPassengerRecoveryAndDoesNotPollForever() = runBlocking {
        assignmentStatus = 404
        assertFalse(readColdTaxi(generation, 11, false).retry)
        mine = "[$passenger]"
        assertEquals(92, readColdTaxi(generation, 11, false).destination?.orderId)
        assignmentStatus = 503
        mine = "[]"
        assertTrue(readColdTaxi(generation, 11, false).retry)
    }

    @Test fun changingWindowAfterFailureKeepsOnlyTheUnfinishedAttempt() {
        val vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.Home
        val recovery = coldRecovery()
        val attempt = requireNotNull(recovery.pending)
        val opened = CopyOnWriteArrayList<Int>()
        assignmentStatus = 503
        val windows = CopyOnWriteArrayList<Boolean>()
        compose.setContent {
            if (mounted.value) {
                androidx.compose.runtime.DisposableEffect(Unit) {
                    windows.add(true)
                    onDispose { windows.add(false) }
                }
                rememberTaxiLaunchPending(vm, prefs, recovery) { opened.add(it) }
            }
        }
        compose.waitUntil(15_000) { calls.any { "/mine" in it } }
        compose.runOnIdle { mounted.value = false }
        compose.waitUntil(10_000) { windows.lastOrNull() == false }
        assertSame(attempt, recovery.pending)
        assignmentStatus = 200
        assignment = """{"order_id":71}"""
        compose.runOnIdle {
            recovery.sessionReady(prefs)
            mounted.value = true
        }
        compose.waitUntil(10_000) { windows.size == 3 }
        compose.waitUntil(15_000) { recovery.pending == null }
        assertEquals("После пересоздания: $calls", Screen.InstantDriverTrip, vm.screen.value)
        assertEquals(listOf(71), opened.toList())
        assertNull(recovery.pending)
        recovery.sessionReady(prefs)
        assertNull(recovery.pending)
    }

    @Test fun oldPassengerResponseCannotOpenAfterAccountChange() {
        val vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.Home
        val recovery = coldRecovery()
        val gate = CountDownLatch(1)
        holdMine = gate
        mine = "[$passenger]"
        try {
            compose.setContent {
                if (mounted.value) rememberTaxiLaunchPending(vm, prefs, recovery) { error("unexpected driver") }
            }
            compose.waitUntil(15_000) { calls.any { "/mine" in it } }
            compose.runOnIdle { ApiClient.saveToken("header.eyJzdWIiOiIxMiJ9.signature") }
            gate.countDown()
            compose.waitUntil(15_000) { recovery.pending == null }
            assertEquals(Screen.Home, vm.screen.value)
            assertEquals(12, ApiClient.myUserId())
        } finally { gate.countDown() }
    }

    @Test fun changeOfModeBetweenWindowsDoesNotResumeOldLookup() {
        val vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.Home
        val recovery = coldRecovery()
        prefs.edit().putString("mode_last", "taxi").commit()
        compose.setContent {
            if (mounted.value) rememberTaxiLaunchPending(vm, prefs, recovery) { error("unexpected driver") }
        }
        compose.waitUntil(10_000) { recovery.pending == null }
        assertTrue(calls.isEmpty())
    }

    @Test fun newInputCancelsEvenBeforeSessionReadyAndDoesNotResumeAfterRecreation() {
        val recovery = TaxiRecovery()
        recovery.requestCold()
        recovery.cancel()
        recovery.sessionReady(prefs)
        assertNull(recovery.pending)
        assertNull(TaxiRecovery().pending)
    }

    @Test fun lateCompletionCannotClearOrOpenAnotherAccountsAttempt() {
        val vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.Home
        val recovery = coldRecovery()
        val first = requireNotNull(recovery.pending)
        ApiClient.saveToken("header.eyJzdWIiOiIxMiJ9.signature")
        recovery.afterLogin(vm, generation, prefs)
        val second = requireNotNull(recovery.pending)
        recovery.finish(first)
        assertSame(second, recovery.pending)
        assertFalse(vm.canRestoreTaxi(first, recovery))
        assertTrue(vm.canRestoreTaxi(second, recovery))
        assertEquals(12, second.owner)
    }

    @Test fun explicitNavigationAndTouchTakePriority() {
        val vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.Sos
        val recovery = TaxiRecovery()
        recovery.afterLogin(vm, generation, prefs)
        assertNull(recovery.pending)
        vm.screen.value = Screen.Home
        recovery.requestCold()
        recovery.sessionReady(prefs)
        val launch = requireNotNull(recovery.pending)
        assertTrue(vm.canRestoreTaxi(launch, recovery))
        recovery.cancel()
        assertFalse(vm.canRestoreTaxi(launch, recovery))
        recovery.afterLogin(vm, generation, prefs)
        val login = requireNotNull(recovery.pending)
        vm.requestPublicRide(30)
        assertFalse(vm.canRestoreTaxi(login, recovery))
    }

    @Test fun laterNavigationAndSessionChangeInvalidatePendingLaunch() {
        val vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.Home
        val recovery = coldRecovery()
        val launch = requireNotNull(recovery.pending)
        assertTrue(vm.canRestoreTaxi(launch, recovery))
        vm.navigateLocally { vm.startHomeTab.value = HomeTab.Profile }
        vm.startHomeTab.value = HomeTab.Map
        assertFalse(vm.canRestoreTaxi(launch, recovery))
        ApiClient.saveToken("header.eyJzdWIiOiIxMiJ9.signature")
        val other = YuldashViewModel(SavedStateHandle())
        other.screen.value = Screen.Home
        assertFalse(other.canRestoreTaxi(launch, recovery))
    }
}
