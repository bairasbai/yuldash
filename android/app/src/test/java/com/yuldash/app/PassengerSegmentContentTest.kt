package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.EventSeat
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import com.yuldash.app.data.parseRequestFeedDto
import java.io.File
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import com.yuldash.app.data.ChildRestraintCount
import com.yuldash.app.data.RequestChildRestraintOffer
import com.yuldash.app.data.RequestFeedDto
import com.yuldash.app.data.parseResponseDto
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], qualifiers = "w411dp-h1000dp")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PassengerSegmentContentTest {
    @get:Rule val compose = createComposeRule()
    private fun ride() = Ride(id="7", from="Сибай", to="Акъяр", time="", driver="Водитель", car="", price=500,
        seats=3, rating=5.0, verified=true, boosted=false, waypoints=listOf("Ургаза", "Бурибай"))
    private fun request() = RequestFeedDto(id=5, passengerName="Пассажир", from="Ургаза", to="Бурибай", seats=1, comment="", responded=false,
        matchedRideId=7, matchedRideFromCity="Сибай", matchedRideToCity="Акъяр", matchedRideDepartAt="2030-01-02T10:00:00Z",
        matchedPickupStop="Ургаза", matchedDropoffStop="Бурибай", detourKm=42)

    @Test fun fullFeedCardRussian() = checkFullFeedCard(AppLanguage.Ru)
    @Test fun fullFeedCardBashkir() = checkFullFeedCard(AppLanguage.Ba)

    private fun checkFullFeedCard(language: AppLanguage) {
        fun text(ru: String, ba: String) = if (language == AppLanguage.Ru) ru else ba
        val fixture = File("../../webapp/tests/browser/request-feed-withdraw/full-card.json")
        val card = parseRequestFeedDto(JSONObject(fixture.readText()))
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides language) {
                RequestsFeedContent(false, false, listOf(card), {}, {})
            }
        }
        val labels = listOf(
            "Ургаза → Акъяр", text("По пути · крюк ≈ 39 км", "Юл ыңғайында · урау ≈ 39 км"),
            text("Рейс: Сибай → Акъяр", "Сәфәр: Сибай → Акъяр"),
            text("Участок: Ургаза → Акъяр", "Юл өлөшө: Ургаза → Акъяр"),
            text("Посадка: Ургаза", "Ултырыу: Ургаза"), text("Высадка: Акъяр", "Төшөү: Акъяр"),
            text("Участок заявки: 500 ₽ за место", "Заявка участкаһы: бер урын 500 ₽"),
            "2", "750 ₽", "≈ 108 км", text("В больницу", "Дауаханаға"), "Пассажир проверки",
            text("★ 4.5 · 2 оценки", "★ 4.5 · 2 баһа"), text("Проверен", "Тикшерелгән"),
            "Встречаемся у остановки.", text("Детское кресло", "Балалар ултырғысы"), text("Багаж", "Йөк"),
            text("Без курения", "Тәмәке тартмаҫҡа"), text("Отклик отправлен", "Яуап ебәрелде"), text("Отозвать", "Кире алыу"),
        )
        labels.forEach { label -> compose.onNodeWithText(label).performScrollTo().assertIsDisplayed() }
    }

    @Test fun changingBoardingClearsBackwardDropoffAndRequiresNewExplicitChoice() {
        val r=ride(); val pickup=mutableStateOf<String?>(null); val dropoff=mutableStateOf<String?>(null)
        compose.setContent { CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                BookingSegmentPicker(r,pickup.value,dropoff.value,{ pickup.value=it;dropoff.value=keepValidDropoff(r,it,dropoff.value) },{dropoff.value=it})
            }
        } }
        compose.onNodeWithText("Сначала выбери место посадки.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Ургаза").performScrollTo().performClick()
        compose.onAllNodesWithText("Бурибай").onLast().performScrollTo().performClick()
        compose.runOnIdle { assertTrue(segmentReady(r,pickup.value,dropoff.value)) }
        compose.onAllNodesWithText("Бурибай").onFirst().performScrollTo().performClick()
        compose.runOnIdle { assertNull(dropoff.value); assertFalse(segmentReady(r,pickup.value,dropoff.value)) }
        compose.onNodeWithText("Конец маршрута · Акъяр").performScrollTo().performClick()
        compose.runOnIdle { assertTrue(segmentReady(r,pickup.value,dropoff.value)) }
    }

    @Test fun routeFilterUsesServerMatchEvenWhenDetourIsLarge() {
        val matched=request(); val unMatched=matched.copy(id=6, from="Чужой город", to="Другое место", matchedRideId=null, detourKm=1)
        compose.setContent { CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
            RequestsFeedContent(false,false,listOf(matched,unMatched),{}, {}, selectedFilter=RequestsFeedFilter.AlongTheWay)
        } }
        compose.onNodeWithText("Ургаза → Бурибай").assertExists()
        compose.onNodeWithText("Чужой город → Другое место").assertDoesNotExist()
    }

    @Test fun openingOfferDoesNotSubmitAndRequiresExplicitBindingChoice() {
        val bind=mutableStateOf<Boolean?>(null); var sends=0
        compose.setContent { CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
            RequestOfferSheet(request(),"500","","",false,{},{},{},{sends++},bind.value,{bind.value=it})
        } }
        compose.runOnIdle { assertEquals(0,sends);assertFalse(requestOfferReady(request(),bind.value)) }
        compose.onNodeWithText("Отправить предложение").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Место в моём рейсе").performScrollTo().performClick()
        compose.runOnIdle { assertEquals(true,bind.value);assertEquals(0,sends) }
        compose.onNodeWithText("Отправить предложение").performScrollTo().assertIsEnabled().performClick()
        compose.runOnIdle { assertEquals(1,sends) }
    }

    @Test fun childRestraintOfferRequiresAcknowledgementOfReviewedRide() {
        val count = ChildRestraintCount(1, 0)
        val request = request().copy(childSeat = true, childRestraintRequest = count)
        val review = RequestChildRestraintOffer("version", 7, count, "Ургаза", "Бурибай", "Lada Vesta", 500)
        val confirmed = mutableStateOf(false)
        assertFalse(requestOfferReady(request.copy(childRestraintRequest = null), true, true))
        assertFalse(requestOfferReady(request.copy(matchedRideId = null), true, true))
        compose.setContent {
            CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
                RequestOfferSheet(
                    request, "500", "", "", false, {}, {}, {}, {},
                    bindToRide = true, restraintOffer = review, restraintConfirmed = confirmed.value,
                    onRestraintConfirmed = { confirmed.value = it },
                )
            }
        }
        compose.onNodeWithText("Lada Vesta").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Отправить предложение").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Подтверждаю подходящие кресла и бустеры в этой машине").performScrollTo().performClick()
        compose.onNodeWithText("Отправить предложение").performScrollTo().assertIsEnabled()
    }

    @Test fun passengerCannotAcceptChildRestraintWithoutCurrentDriverPromise() {
        val response = parseResponseDto(JSONObject("""
            {"id":9,"ride_id":7,"request_seats":2,"child_seat":true,
             "child_restraint_request":{"seats":1,"boosters":1},"child_restraint_confirmed":true,
             "offer_version":"current","last_offer_by":"driver"}
        """.trimIndent()))
        assertEquals(ChildRestraintCount(1, 1), response.childRestraintRequest)
        assertTrue(response.canAcceptChildRestraint)
        assertFalse(response.copy(offerVersion = null).canAcceptChildRestraint)
        assertFalse(response.copy(lastOfferBy = "passenger").canAcceptChildRestraint)
        assertFalse(response.copy(childRestraintRequest = null).canAcceptChildRestraint)
    }

    @Test fun passengerSeesSegmentAndParentRideBeforeAcceptAndUnknownLegacyIsNotEnd() {
        val response=parseResponseDto(JSONObject("""{"id":9,"ride_id":7,"ride_from_city":"Сибай","ride_to_city":"Акъяр","ride_depart_at":"2030-01-02T10:00:00Z","pickup_stop":"Ургаза","dropoff_stop":"Бурибай"}"""))
        compose.setContent { CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ru) {
            Column { BoundResponseRouteNote(response); DropoffStopNote(null,"Акъяр") }
        } }
        compose.onNodeWithText("Участок: Ургаза → Бурибай").assertExists()
        compose.onNodeWithText("Рейс: Сибай → Акъяр").assertExists()
        compose.onNodeWithText("Место высадки не указано — уточни в чате").assertExists()
        compose.onNodeWithText("Высадка: конец маршрута · Акъяр").assertDoesNotExist()
    }

    @Test fun bashkirRouteEmptyDistinguishesNoOwnRides() {
        compose.setContent { CompositionLocalProvider(LocalAppLanguage provides AppLanguage.Ba) {
            RequestsFeedContent(false,false,emptyList(),{},{},selectedFilter=RequestsFeedFilter.AlongTheWay,hasOwnRides=false)
        } }
        compose.onNodeWithText("Баҫтырылған сәфәрҙәр юҡ").assertExists()
    }

    @Test fun realLegacyBookingStillWarnsAboutUnknownDropoff() = legacyBookingWarns(AppLanguage.Ru)
    @Test fun bashkirRealLegacyBookingStillWarnsAboutUnknownDropoff() = legacyBookingWarns(AppLanguage.Ba)

    private fun legacyBookingWarns(language: AppLanguage) {
        compose.setContent { CompositionLocalProvider(LocalAppLanguage provides language) {
            MyTripCard(ride(), status = appText("Ожидает", "Көтә"), statusColor = CanonMint, icon = Icons.Default.EventSeat,
                primaryAction = appText("Подробнее", "Ентекле"), secondaryAction = appText("Написать", "Яҙыу"),
                onPrimary = {}, onSecondary = {}, pickupStop = null, dropoffStop = null, rideHasStops = true,
                showBookingSegment = true)
        } }
        compose.onNodeWithText(if (language == AppLanguage.Ru) "Место высадки не указано — уточни в чате"
            else "Төшөү урыны күрһәтелмәгән — чатта асыҡла").assertIsDisplayed()
        compose.onNodeWithText(if (language == AppLanguage.Ru) "Высадка: конец маршрута · Акъяр"
            else "Төшөү: юлдың аҙағы · Акъяр").assertDoesNotExist()
    }
}
