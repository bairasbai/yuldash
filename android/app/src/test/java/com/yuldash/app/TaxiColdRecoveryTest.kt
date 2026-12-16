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

    private fun coldLaunch(target: Screen) {
        lateinit var vm: YuldashViewModel
        compose.setContent {
            vm = viewModel()
            // Проверяем переход корня из Splash без Bundle. Карта SDK здесь не нужна.
            if (mounted.value && vm.screen.value != target) {
                CompositionLocalProvider(LocalPoolingNativeMapEnabled provides false) {
                    YuldashTheme { YuldashApp(recoverTaxiOnLaunch = true) }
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
        val prefs = context.getSharedPreferences("yuldash_prefs", 0)
        val frames = CopyOnWriteArrayList<Pair<Screen, Boolean>>()
        val launch = TaxiLaunch.cold { true }
        try {
            compose.setContent {
                if (mounted.value) {
                    val pending = rememberTaxiLaunchPending(vm, prefs, launch) { error("unexpected driver") }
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
        val prefs = context.getSharedPreferences("yuldash_prefs", 0)
        val launch = requireNotNull(TaxiLaunch.afterLogin(vm, generation, context))
        assignment = """{"order_id":71}"""
        val opened = CopyOnWriteArrayList<Int>()
        compose.setContent {
            if (mounted.value) rememberTaxiLaunchPending(vm, prefs, launch) { opened.add(it) }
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

    @Test fun explicitNavigationAndTouchTakePriority() {
        val vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.Sos
        assertNull(TaxiLaunch.afterLogin(vm, generation, context))
        vm.screen.value = Screen.Home
        var untouched = true
        val launch = TaxiLaunch.cold { untouched }
        assertTrue(vm.canRestoreTaxi(launch, 11))
        untouched = false
        assertFalse(vm.canRestoreTaxi(launch, 11))
        val login = requireNotNull(TaxiLaunch.afterLogin(vm, generation, context))
        vm.requestPublicRide(30)
        assertFalse(vm.canRestoreTaxi(login, 11))
    }

    @Test fun laterNavigationAndSessionChangeInvalidatePendingLaunch() {
        val vm = YuldashViewModel(SavedStateHandle())
        vm.screen.value = Screen.Home
        val launch = TaxiLaunch.cold { true }
        assertTrue(vm.canRestoreTaxi(launch, 11))
        vm.navigateLocally { vm.startHomeTab.value = HomeTab.Profile }
        vm.startHomeTab.value = HomeTab.Map
        assertFalse(vm.canRestoreTaxi(launch, 11))
        ApiClient.saveToken("header.eyJzdWIiOiIxMiJ9.signature")
        val other = YuldashViewModel(SavedStateHandle())
        other.screen.value = Screen.Home
        assertFalse(other.canRestoreTaxi(launch, 11))
    }
}
