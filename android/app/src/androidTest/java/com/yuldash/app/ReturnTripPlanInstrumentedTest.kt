package com.yuldash.app

import android.view.View
import android.widget.TimePicker
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.espresso.Espresso.onView
import androidx.test.espresso.UiController
import androidx.test.espresso.ViewAction
import androidx.test.espresso.action.ViewActions.click
import androidx.test.espresso.matcher.ViewMatchers.isAssignableFrom
import androidx.test.espresso.matcher.ViewMatchers.withId
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import java.net.InetAddress
import java.time.LocalDate
import java.time.ZoneId
import java.util.Base64
import java.util.concurrent.TimeUnit
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.hamcrest.Matcher
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class ReturnTripPlanInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private val mounted = mutableStateOf(true)
    private lateinit var server: MockWebServer

    @Before fun setup() {
        server = MockWebServer()
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        ApiClient.resetForTest()
        ApiClient.init(InstrumentationRegistry.getInstrumentation().targetContext.applicationContext)
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 5000
    }

    @After fun cleanup() {
        compose.runOnIdle { mounted.value = false }
        ApiClient.logout()
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    @Test fun russianLight() = checkPlan(AppLanguage.Ru, false)
    @Test fun russianDark() = checkPlan(AppLanguage.Ru, true)
    @Test fun bashkirLight() = checkPlan(AppLanguage.Ba, false)
    @Test fun bashkirDark() = checkPlan(AppLanguage.Ba, true)

    @Test fun seriesDatesOpenTheChosenActionAndShowSeparateBookings() {
        val subject = Base64.getUrlEncoder().withoutPadding().encodeToString("""{"sub":"7"}""".toByteArray())
        ApiClient.saveToken("e30.$subject.sig")
        val selected = Ride(
            "21", "Сибай", "Кусеево", "23:40", driver = "Тест", car = "", price = 500,
            seats = 3, seatsTotal = 3, rating = 5.0, verified = true, boosted = false,
            termsVersion = 4, departAtIso = "2031-06-02T18:40:00", seatsBooked = 0,
            seriesManaged = true, hasBookings = false,
        )
        server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setBody("""
            [
              {"id":21,"driver_id":7,"status":"active","from_city":"Сибай","to_city":"Кусеево","depart_at":"2031-06-02T18:40:00","seats_left":3,
               "terms_version":4,"seats_booked":0,"series_managed":true,"has_bookings":false},
              {"id":22,"driver_id":7,"status":"active","from_city":"Сибай","to_city":"Кусеево","depart_at":"2031-06-06T18:40:00","seats_left":2,
               "terms_version":4,"seats_booked":1,"series_managed":true,"has_bookings":true}
            ]
        """.trimIndent()))
        var openedEdit = 0
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                YuldashTheme {
                    DriverRideCabinetActions(
                        selected, onComplete = {}, onCancel = { error("Another action was selected") },
                        onEditPrice = { openedEdit += 1 }, onEditStops = {},
                    )
                }
            }
        }
        compose.onNodeWithText("Изменить рейс серии").performClick()
        awaitText("Есть брони")
        compose.onNodeWithText("Без броней").assertIsDisplayed()
        compose.onNodeWithText("02.06.2031, 23:40 · выбранный рейс").assertIsDisplayed()
        compose.onNodeWithText("06.06.2031, 23:40").assertIsDisplayed()
        val request = requireNotNull(server.takeRequest(10, TimeUnit.SECONDS))
        assertEquals("GET", request.method)
        assertEquals("/driver/rides/21/series", request.path)
        compose.runOnIdle { assertEquals(0, openedEdit) }
        compose.onNodeWithText("Продолжить для этого рейса").performClick()
        compose.runOnIdle { assertEquals(1, openedEdit) }
    }

    private fun checkPlan(language: AppLanguage, dark: Boolean) {
        val ru = language == AppLanguage.Ru
        val day = LocalDate.now(ZoneId.of("Asia/Yekaterinburg")).plusDays(2)
        val owner = ApiClient.queueSessionGeneration()
        server.enqueue(
            MockResponse().setHeader("Content-Type", "application/json")
                .setBody("""{"status":"no_offer","partial":false,"trip":null}"""),
        )
        compose.setContent {
            if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides language) {
                YuldashTheme(darkTheme = dark) {
                    Column(Modifier.verticalScroll(rememberScrollState())) {
                        ReturnTripPlanCard(
                            route = NearbyWatchRoute("Ургаза", "Сибай", day.toString()),
                            owner = owner, seats = 2, verifiedOnly = true, conditions = setOf("child"),
                            accepts = { mounted.value }, onOpenRide = { error("No ride was offered") },
                            onOpenBooking = { error("No booking was returned") }, onSupport = {},
                        )
                    }
                }
            }
        }
        compose.onNodeWithText(if (ru) "Нужна поездка обратно" else "Кире яҡҡа сәфәр кәрәк").performClick()
        compose.onNodeWithText("Сибай → Ургаза").performScrollTo().assertIsDisplayed()
        chooseTime(if (ru) "Посадка не раньше" else "Ултырыу ваҡыты, иртәрәк түгел", 16, 15)
        chooseTime(if (ru) "Вернуться до" else "Ошо ваҡытҡа тиклем ҡайтырға", 19, 45)
        compose.onNodeWithText(if (ru) "Проверить обратный рейс" else "Кире рейсты тикшерергә")
            .performScrollTo().performClick()
        val request = server.takeRequest(10, TimeUnit.SECONDS)
        assertNotNull(request)
        requireNotNull(request)
        assertEquals("POST", request.method)
        assertEquals("/rides/return-plan", request.path)
        val sent = JSONObject(request.body.readUtf8())
        assertEquals("Сибай", sent.getString("from_city"))
        assertEquals("Ургаза", sent.getString("to_city"))
        assertEquals(day.toString(), sent.getString("date"))
        assertEquals("16:15", sent.getString("earliest_time"))
        assertEquals("19:45", sent.getString("deadline"))
        assertEquals(2, sent.getInt("seats"))
        assertEquals(true, sent.getBoolean("verified_only"))
        assertEquals("child", sent.getJSONArray("conditions").getString(0))
        val noOffer = if (ru) "Подходящих рейсов пока нет" else "Әлегә яраҡлы рейстар юҡ"
        awaitText(noOffer)
        compose.onNodeWithText(noOffer).performScrollTo().assertIsDisplayed()
    }

    private fun awaitText(text: String) = compose.waitUntil(15000) {
        compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    }

    private fun chooseTime(label: String, hour: Int, minute: Int) {
        compose.onNodeWithContentDescription(label).performScrollTo().performClick()
        onView(isAssignableFrom(TimePicker::class.java)).perform(object : ViewAction {
            override fun getConstraints(): Matcher<View> = isAssignableFrom(TimePicker::class.java)
            override fun getDescription() = "Set the local return time"
            override fun perform(uiController: UiController, view: View) {
                val picker = view as TimePicker
                picker.hour = hour
                picker.minute = minute
                uiController.loopMainThreadUntilIdle()
            }
        })
        onView(withId(android.R.id.button1)).perform(click())
    }
}
