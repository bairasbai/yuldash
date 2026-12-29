package com.yuldash.app

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import androidx.lifecycle.ViewModelStoreOwner
import androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.net.InetAddress
import java.util.concurrent.CopyOnWriteArrayList

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class, qualifiers = "w360dp-h800dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TaxiPassengerEntryParityTest {
    @get:Rule val compose = createComposeRule()
    private val owner = object : ViewModelStoreOwner { override val viewModelStore = ViewModelStore() }
    private val mounted = mutableStateOf(true)
    private val requests = CopyOnWriteArrayList<Pair<String, String>>()
    private lateinit var server: MockWebServer
    private lateinit var viewModel: YuldashViewModel

    @Before fun setUp() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        context.getSharedPreferences("yuldash_prefs", Context.MODE_PRIVATE).edit().clear()
            .putBoolean("onboarding_completed", true).commit()
        ApiClient.resetForTest()
        ApiClient.init(context)
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.synthetic")
        LocationPrefs.lastLat = 54.735
        LocationPrefs.lastLng = 55.958
        LocationPrefs.sharingEnabled = false
        NavSignals.activeTaxiTrip.value = 0
        FeatureFlags.setForTest(FeatureSet(setOf(Feature.Rides, Feature.Taxi), true, 0L))
        server = MockWebServer().apply {
            dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    val method = checkNotNull(request.method)
                    val path = checkNotNull(request.requestUrl).encodedPath
                    requests.add(method to path)
                    val body = when (path) {
                        "/me" -> """{"id":11,"role":"passenger","name":"Синтетический пассажир"}"""
                        "/instant/availability" -> """{"enabled":true}"""
                        "/instant/nearby-drivers" -> """{"drivers":[]}"""
                        "/places/saved" -> """{"items":[{"id":10,"kind":"home","label":"Дом","address":"Тестовый адрес","lat":54.751,"lng":56.001}]}"""
                        "/instant/estimate" -> """{"price":250,"distance_km":4,"eta_min":12,"category":"standard","tariff_id":1,"pricing_version":"v2"}"""
                        else -> """{"items":[]}"""
                    }
                    return MockResponse().setHeader("Content-Type", "application/json").setBody(body)
                }
            }
            start(InetAddress.getLoopbackAddress(), 0)
        }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 1000
        viewModel = ViewModelProvider(owner, object : ViewModelProvider.Factory {
            @Suppress("UNCHECKED_CAST")
            override fun <T : ViewModel> create(modelClass: Class<T>): T =
                YuldashViewModel(SavedStateHandle(mapOf("yuldash_screen" to Screen.PassengerCabinet.name))) as T
        })[YuldashViewModel::class.java]
    }

    @After fun tearDown() {
        compose.runOnIdle { mounted.value = false }
        compose.waitForIdle()
        owner.viewModelStore.clear()
        ApiClient.logout()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        LocationPrefs.lastLat = null
        LocationPrefs.lastLng = null
        LocationPrefs.sharingEnabled = false
        NavSignals.activeTaxiTrip.value = 0
        FeatureFlags.resetForTest()
        server.shutdown()
    }

    @Test fun savedAddressesOpenFromTheCabinetOrderForm() {
        openCabinetOrder()
        val places = textButton("Мои адреса")
        places.performScrollTo().performClick()
        compose.runOnIdle { assertEquals(Screen.SavedPlaces, viewModel.screen.value) }
        compose.onNodeWithContentDescription("Назад").performClick()
        compose.runOnIdle { assertEquals(Screen.InstantOrder, viewModel.screen.value) }
        textButton("Мои адреса").assertHasClickAction()
        assertNoTripWasSubmitted()
    }

    @Test fun cabinetOrderUsesSavedMethodAndReturnsToTheRouteRu() = verifyPaymentNavigation(AppLanguage.Ru)

    @Test fun cabinetOrderUsesSavedMethodAndReturnsToTheRouteBa() = verifyPaymentNavigation(AppLanguage.Ba)

    @Test fun staleCabinetActionCannotOpenSavedPlacesForAnotherAccount() {
        openCabinetOrder()
        val oldClick = requireNotNull(textButton("Мои адреса").fetchSemanticsNode()
            .config[SemanticsActions.OnClick].action)
        compose.runOnIdle {
            ApiClient.saveToken("header.eyJzdWIiOiIxMiJ9.synthetic")
            oldClick()
            assertEquals(Screen.InstantOrder, viewModel.screen.value)
        }
        assertNoTripWasSubmitted()
    }

    private fun verifyPaymentNavigation(language: AppLanguage) {
        val ru = language == AppLanguage.Ru
        val order = if (ru) "Заказать" else "Заказ итеү"
        val back = if (ru) "Назад" else "Артҡа"
        mountCabinet(language)
        textButton(if (ru) "Быстрый заказ" else "Тиҙ заказ").assertHasClickAction()
        compose.runOnIdle { viewModel.navigateLocally { viewModel.screen.value = Screen.PaymentMethods } }
        textButton(if (ru) "Переводом по СБП" else "СБП аша күсереү").performScrollTo().performClick()
        compose.runOnIdle {
            val context = ApplicationProvider.getApplicationContext<Context>()
            assertEquals(PayMethods.SBP, context.getSharedPreferences("yuldash_prefs", Context.MODE_PRIVATE)
                .getString(PAY_METHOD_PREF, null))
        }
        compose.onNodeWithContentDescription(back).performClick()
        compose.runOnIdle { assertEquals(Screen.PassengerCabinet, viewModel.screen.value) }
        clickCabinetOrder(language)
        textButton(if (ru) "Дом" else "Өй").performClick()
        assertOrderReady(order)
        compose.onNodeWithText("СБП").assertIsDisplayed()
        val payment = if (ru) "Способ оплаты" else "Түләү ысулы"
        compose.onNode(hasContentDescription(payment) and hasClickAction()).performClick()
        compose.runOnIdle { assertEquals(Screen.PaymentMethods, viewModel.screen.value) }
        textButton(if (ru) "Наличными" else "Наличный менән").performScrollTo().performClick()
        compose.onNodeWithContentDescription(back).performClick()
        compose.runOnIdle { assertEquals(Screen.InstantOrder, viewModel.screen.value) }
        assertOrderReady(order)
        compose.onNodeWithText(if (ru) "Наличные" else "Наличный").assertIsDisplayed()
        assertNoTripWasSubmitted()
    }

    private fun openCabinetOrder() {
        mountCabinet(AppLanguage.Ru)
        clickCabinetOrder(AppLanguage.Ru)
    }

    private fun mountCabinet(language: AppLanguage) {
        AppPrefs.setLanguage(ApplicationProvider.getApplicationContext(), language)
        compose.setContent {
            if (mounted.value) {
                CompositionLocalProvider(
                    LocalViewModelStoreOwner provides owner,
                    LocalPoolingNativeMapEnabled provides false,
                ) { YuldashTheme { YuldashApp() } }
            }
        }
    }

    private fun clickCabinetOrder(language: AppLanguage) {
        textButton(if (language == AppLanguage.Ru) "Быстрый заказ" else "Тиҙ заказ").performScrollTo().performClick()
        compose.runOnIdle { assertEquals(Screen.InstantOrder, viewModel.screen.value) }
    }

    private fun assertOrderReady(label: String) {
        val order = textButton(label)
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeBy(100)
            !order.fetchSemanticsNode().config.contains(SemanticsProperties.Disabled)
        }
        order.assertIsEnabled()
    }

    private fun textButton(label: String): SemanticsNodeInteraction {
        val action = hasText(label) and hasClickAction()
        compose.waitUntil(15000) {
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeBy(100)
            compose.onAllNodes(action).fetchSemanticsNodes().isNotEmpty()
        }
        return compose.onNode(action)
    }

    private fun assertNoTripWasSubmitted() {
        assertFalse(requests.any { (method, path) ->
            method == "POST" && (path.startsWith("/instant/orders") || path.startsWith("/instant/scheduled"))
        })
    }
}
