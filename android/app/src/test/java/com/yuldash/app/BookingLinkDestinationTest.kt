package com.yuldash.app

import android.app.Application
import androidx.lifecycle.SavedStateHandle
import com.yuldash.app.data.TripPassAuthorityFixture
import org.json.JSONObject
import org.junit.Before
import org.junit.After
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Куда ведёт пуш, ссылка и карточка уведомления про бронь (запуск волнами, 16.10.2026).
 *
 * Было: водитель, тапнув «новая бронь», попадал на пассажирскую «Бронь» — там «Ждём ответа
 * водителя» и красная «Отменить бронь», а «Подтвердить» нет. Теперь водитель с ожидающей
 * бронью идёт в кабинет (там «Ждут подтверждения»), с подтверждённой — сразу на экран поездки
 * («Я выехал / Подъезжаю»). Пассажир ведёт себя как раньше.
 *
 * `YuldashApp` после ответа сервера зовёт ровно `YuldashViewModel.applyBookingLink` — её и проверяем.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class BookingLinkDestinationTest {
    private val authority = TripPassAuthorityFixture()
    @Before fun setupAuthority() { authority.start() }
    @After fun closeAuthority() { authority.close() }
    private fun freshDriver(bookingId: Int, status: String = "confirmed") {
        authority.freshDetails(JSONObject().put("booking_id", bookingId).put("ride_id", bookingId + 1000)
            .put("role", "driver").put("status", status).put("contact_unlocked", true)
            .put("onboard_at", if (status == "onboard") "2031-02-03T09:00:00.123456Z" else JSONObject.NULL))
    }

    private fun newVm() = YuldashViewModel(SavedStateHandle())

    private val earlier = Ride(
        id = "5", from = "Уфа", to = "Сибай", time = "", driver = "Айрат", car = "",
        price = 500, seats = 2, rating = 4.9, verified = true, boosted = false,
    )

    // ── Решение по роли и статусу ──

    @Test
    fun `водитель с ожидающей бронью не попадает на пассажирскую Бронь`() {
        assertNotEquals(Screen.Booking, bookingLinkScreen("driver", "pending", completed = false))
        assertEquals(Screen.DriverCabinet, bookingLinkScreen("driver", "pending", completed = false))
    }

    @Test
    fun `водитель с подтверждённой или идущей бронью сразу на экран поездки`() {
        assertEquals(Screen.ActiveTrip, bookingLinkScreen("driver", "confirmed", completed = false))
        assertEquals(Screen.ActiveTrip, bookingLinkScreen("driver", "onboard", completed = false))
    }

    @Test
    fun `водитель с отменённой бронью идёт в кабинет а не на Бронь`() {
        assertEquals(Screen.DriverCabinet, bookingLinkScreen("driver", "cancelled", completed = false))
        assertEquals(Screen.DriverCabinet, bookingLinkScreen("driver", "", completed = false))
    }

    @Test
    fun `водитель с завершённой бронью видит итог на экране поездки`() {
        assertEquals(Screen.ActiveTrip, bookingLinkScreen("driver", "done", completed = false))
        assertEquals(Screen.ActiveTrip, bookingLinkScreen("driver", "done", completed = true))
    }

    @Test
    fun `пассажирский путь не изменился`() {
        for (status in listOf("pending", "confirmed", "onboard", "cancelled", "done", "")) {
            assertEquals("пассажир, статус «$status»", Screen.Booking, bookingLinkScreen("passenger", status, completed = false))
        }
        for (status in listOf("pending", "confirmed", "onboard", "done")) {
            assertEquals("пассажир, завершённая, статус «$status»", Screen.ActiveTrip, bookingLinkScreen("passenger", status, completed = true))
        }
    }

    // ── Что происходит с состоянием приложения ──

    @Test
    fun `пуш водителю про ожидающую бронь открывает кабинет и не трогает бронь пассажира`() {
        val vm = newVm()
        vm.selectedRide.value = earlier
        vm.activeBookingId.value = 5
        val target = vm.applyBookingLink(43, "driver", "pending", completed = false)
        assertEquals(Screen.DriverCabinet, target)
        assertEquals(Screen.DriverCabinet, vm.screen.value)
        assertNotEquals(Screen.Booking, vm.screen.value)
        assertSame(earlier, vm.selectedRide.value)
        assertEquals(5, vm.activeBookingId.value)
    }

    @Test
    fun `пуш водителю про подтверждённую бронь открывает экран поездки с живым гео`() {
        val vm = newVm()
        vm.applyBookingLink(43, "driver", "confirmed", completed = false)
        assertNull("A push alone is only a candidate", vm.activeTrip.value)
        freshDriver(43)
        val target = vm.applyBookingLink(43, "driver", "confirmed", completed = false)
        assertEquals(Screen.ActiveTrip, target)
        assertEquals(Screen.ActiveTrip, vm.screen.value)
        assertEquals(43, vm.activeBookingId.value)
        assertEquals("43", vm.selectedRide.value?.id)
        assertNotNull("живое гео водителя выключено", vm.activeTrip.value)
    }

    @Test
    fun `завершённая бронь водителя открывает итог без живого гео`() {
        val vm = newVm()
        vm.activeTrip.value = earlier
        vm.applyBookingLink(43, "driver", "done", completed = true)
        assertEquals(Screen.ActiveTrip, vm.screen.value)
        assertEquals(43, vm.activeBookingId.value)
        assertNull(vm.activeTrip.value)
    }

    @Test
    fun `пассажир по-прежнему попадает на Бронь и чужое живое гео не трогаем`() {
        val vm = newVm()
        vm.activeTrip.value = earlier
        val target = vm.applyBookingLink(43, "passenger", "pending", completed = false)
        assertEquals(Screen.Booking, target)
        assertEquals(Screen.Booking, vm.screen.value)
        assertEquals(43, vm.activeBookingId.value)
        assertEquals("43", vm.selectedRide.value?.id)
        assertSame(earlier, vm.activeTrip.value)
    }

    @Test
    fun `завершённая бронь пассажира открывает итог и гасит живое гео`() {
        val vm = newVm()
        vm.activeTrip.value = earlier
        vm.applyBookingLink(43, "passenger", "done", completed = true)
        assertEquals(Screen.ActiveTrip, vm.screen.value)
        assertNull(vm.activeTrip.value)
    }

    @Test
    fun `кнопка Открыть поездку в кабинете ведёт на экран поездки этой брони`() {
        val vm = newVm()
        vm.openDriverTrip(77)
        assertNull("A cabinet row alone is only a candidate", vm.activeTrip.value)
        freshDriver(77)
        vm.openDriverTrip(77)
        assertEquals(Screen.ActiveTrip, vm.screen.value)
        assertEquals(77, vm.activeBookingId.value)
        assertEquals("77", vm.selectedRide.value?.id)
        assertNotNull(vm.activeTrip.value)
    }

    @Test
    fun `пульс стоянки получает только водитель этой брони`() {
        // Живое гео шлёт пульс стоянки (раз в 45 с) только водителю: его точку сервер хранит для
        // ссылки близким и SOS. Пассажиру он не нужен (приёмка PR179) — роль привязана к номеру брони.
        val vm = newVm()
        vm.openDriverTrip(77)
        assertTrue("«Едут с тобой» — без роли водителя стоящая машина пропадёт у близких", vm.isDriverOf(77))
        vm.applyBookingLink(43, "passenger", "confirmed", completed = false)
        assertFalse("своя пассажирская бронь — пульс не нужен", vm.isDriverOf(43))
        vm.applyBookingLink(44, "driver", "onboard", completed = false)
        assertTrue("ссылка водителю на идущую поездку — роль водителя", vm.isDriverOf(44))
        assertFalse(vm.isDriverOf(null))
        assertTrue(
            "YuldashApp не передаёт владельцу гео текущую бронь, поездку, язык, роль и вход",
            src("YuldashApp.kt").contains("TripLocationPermissionEffect(activeBookingId, activeTrip.takeIf { tripAuthorized }, vm.language.value, vm.activeDriverBookingId.value.takeIf { tripAuthorized }, navigationSession)"),
        )
        assertTrue("GPS must require current live authority, not just a navigation candidate",
            src("YuldashApp.kt").contains("val tripAuthorized = activeBookingId?.let(com.yuldash.app.data.OfflineTripSnapshots::allowsLive) == true && vm.offlineTripSnapshot.value == null"))
        val locationOwner = src("TripLocationPermissionEffect.kt")
        assertTrue("пульс только у водителя именно этой брони",
            locationOwner.contains("start(bookingId, language, driverBookingId == bookingId)"))
        assertTrue("владелец не теряет роль при запуске настоящего сервиса",
            locationOwner.contains("TripLocationService.start(context, id, lang, driver)"))
    }

    @Test
    fun `заглушка поездки непустая и несёт номер брони`() {
        val stub = bookingLinkStubRide(43)
        assertEquals("43", stub.id)
        assertEquals(1, stub.seats)
    }

    // ── Проводка: решение принимается в одном месте и общее для пуша, центра уведомлений и повтора ──

    private val root = File("src/main/java/com/yuldash/app")
    private fun src(name: String): String = File(root, name).readText()

    @Test
    fun `YuldashApp применяет ссылку брони через applyBookingLink а не напрямую`() {
        val app = src("YuldashApp.kt")
        // + признак отмены в пути (23.10.2026): пассажира такой пуш ведёт на экран поездки с SOS.
        assertTrue("выбор экрана по роли пропал", app.contains("vm.applyBookingLink(bid, state.role, state.status, completed, state.cancelledInTransit)"))
        assertTrue("подсказка экрану поездки потеряла признак отмены в пути",
            app.contains("knownTerminalTripHint(bid, state.status, state.role, state.cancelledInTransit)"))
        assertTrue(
            "обе роли снова идут на «Бронь» без разбора",
            !app.contains("screen = if (completed) Screen.ActiveTrip else Screen.Booking"),
        )
    }

    @Test
    fun `пуш и центр уведомлений идут через ту же очередь брони`() {
        val main = src("MainActivity.kt")
        val bookingPushes = Regex("""requestBookingDestination\(id, ApiClient\.myUserId\(\), completed = false\)""").findAll(main).count()
        assertTrue("пуши «chat» и «booking» должны класть бронь в очередь: $bookingPushes", bookingPushes >= 2)
        val app = src("YuldashApp.kt")
        assertTrue(
            "центр уведомлений открывает бронь мимо общей очереди",
            Regex("""onOpenBooking = \{ bid ->\s*vm\.requestBookingDestination\(bid, ApiClient\.myUserId\(\), completed = false\)""")
                .containsMatchIn(app),
        )
    }

    @Test
    fun `кабинет водителя получает кнопку открытия поездки`() {
        assertTrue(
            "кабинет не знает, куда вести «Открыть поездку»",
            src("YuldashApp.kt").contains("onOpenTrip = { bid -> vm.openDriverTrip(bid) }"),
        )
        assertTrue(
            "в «Едут с тобой» пропала кнопка «Открыть поездку»",
            src("DriverActivePassengerBookings.kt").contains("AppButton(text = appText(\"Открыть поездку\", \"Сәфәрҙе асыу\"), onClick = { onOpenTrip(b.bookingId) })"),
        )
        val profile = src("ProfileScreen.kt")
        assertTrue(
            "секция «Едут с тобой» не подключена к callback кабинета",
            Regex("""val activePassengerBookings = rememberDriverActivePassengerBookings\([^)]*onOpenTrip = onOpenTrip,?\s*\)""")
                .containsMatchIn(profile) && profile.contains("activePassengerBookings()"),
        )
    }

    @Test
    fun `завершённая поездка кабинета использует отдельный callback без живого гео`() {
        val cabinetBranch = src("YuldashApp.kt").substringAfter("Screen.DriverCabinet ->").substringBefore("Screen.ScheduledOrders ->")
        val completedCallback = cabinetBranch.substringAfter("onOpenCompletedTrip = { bid ->").substringBefore("},")
        assertTrue(completedCallback.contains("knownTerminalTripHint(bid, \"done\", \"driver\")"))
        assertTrue(completedCallback.contains("vm.applyBookingLink(bid, \"driver\", \"done\", true)"))
        assertTrue("Known terminal UI must be seeded before navigation",
            completedCallback.indexOf("knownTerminalTripHint") < completedCallback.indexOf("vm.applyBookingLink"))
        val profile = src("ProfileScreen.kt")
        assertTrue(profile.contains("onOpenCompletedTrip = onOpenCompletedTrip"))
        val completed = profile.substringAfter("val ratableBookings =").substringBefore("// ─── Чаевые:")
        assertTrue(completed.contains("onClick = { onOpenCompletedTrip(b.bookingId) }"))
        assertFalse(completed.contains("onOpenTrip(b.bookingId)"))
    }

    @Test
    fun `мои отклики водителя открывают поездку через ту же точку`() {
        // Водительской брони нет в «Моих бронях» пассажира: открыть ActiveTrip без заглушки поездки
        // значит отправить водителя восстановлением на главную (приёмка волны 1, 16.10.2026).
        val app = src("YuldashApp.kt")
        assertTrue(
            "«Мои отклики» снова открывают поездку без заглушки",
            !app.contains("onOpenTrip = { bid -> activeBookingId = bid; activeTrip = null; screen = Screen.ActiveTrip }"),
        )
        assertTrue(
            "«Мои отклики» не ведут через openDriverTrip",
            Regex("""Screen\.DriverResponses -> DriverResponsesScreen\([\s\S]{0,600}?onOpenTrip = \{ bid -> vm\.openDriverTrip\(bid\) \}""")
                .containsMatchIn(app),
        )
    }
}
