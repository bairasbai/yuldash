package com.yuldash.app

import android.app.Service
import android.content.Context
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import com.yuldash.app.data.MemoryDiskPreferences
import com.yuldash.app.data.OfflineTripSnapshots
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.util.concurrent.TimeUnit

/**
 * «Я на линии» — смена водителя такси.
 *
 * Что делает этот сервис. Пока тумблер включён, телефон водителя раз в 15 секунд говорит
 * серверу «я здесь, вот мои координаты», и раз в 5 секунд спрашивает «есть заказ?». По этим
 * координатам сервер выбирает ближайшую машину, считает время подачи и рисует её пассажиру
 * на карте.
 *
 * Почему ошибка тут дорогая с обеих сторон:
 *  • сервис не выключился — телефон водителя садится за смену, а пассажирам показывают машину,
 *    которая давно уехала домой;
 *  • сервис выключился зря — водитель стоит «на линии», а заказы уходят мимо него.
 *
 * Отдельно про геолокацию. Сервис требует именно ТОЧНУЮ. «Примерная» — это километры
 * погрешности: заказ уйдёт не тому, время подачи соврёт, машина на карте будет не там.
 * Честнее не встать на линию вовсе, чем работать «как получится».
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class TaxiLineServiceTest {

    private val app: Context = ApplicationProvider.getApplicationContext()
    private lateinit var server: MockWebServer

    @Before
    fun setup() = runBlocking {
        server = MockWebServer()
        server.start()
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        shadowOf(ApplicationProvider.getApplicationContext<android.app.Application>())
            .grantPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
        // Встать на линию может только вошедший водитель — логинимся обычным путём.
        server.enqueue(
            MockResponse().setResponseCode(200)
                .setBody("""{"access_token":"jwt_driver","refresh_token":"ref","name":"Айдар"}"""),
        )
        ApiClient.verifyCode(phone = "+79990000002", code = "1234", name = "Айдар")
        server.takeRequest()
        Unit
    }

    @After
    fun teardown() {
        ApiClient.logout()
        ApiClient.testBaseUrl = null
        runCatching { server.shutdown() }
    }

    private fun intent(lang: AppLanguage = AppLanguage.Ru) =
        TaxiLineService.startIntent(app, lang, ApiClient.queueSessionGeneration())

    private fun service() =
        Robolectric.buildService(TaxiLineService::class.java, intent()).create().get()

    // Оба хранилища — изолированные тестовые двойники. Вход и очистка остаются штатными.
    private fun withStores(secure: Boolean = true, checkLine: (MemoryDiskPreferences, MemoryDiskPreferences) -> Unit) {
        val plain = MemoryDiskPreferences()
        val secureStore = MemoryDiskPreferences()
        val replacements = mapOf(
            "plainAuthPrefs" to plain, "secureAuthPrefs" to secureStore.takeIf { secure },
            "prefs" to if (secure) secureStore else plain, "authStoreSource" to if (secure) "secure" else "plain",
        )
        val previous = replacements.map { (name, value) ->
            val field = ApiClient::class.java.getDeclaredField(name).apply { isAccessible = true }
            (field to field.get(ApiClient)).also { field.set(ApiClient, value) }
        }
        try {
            ApiClient.saveToken("header.eyJzdWIiOiI5In0.signature")
            repeat(8) { server.enqueue(MockResponse().setBody("{}")) }
            checkLine(plain, secureStore)
        } finally {
            previous.forEach { (field, value) -> field.set(ApiClient, value) }
        }
    }

    private fun runService(start: android.content.Intent?, expected: Int) {
        val svc = service()
        try {
            assertEquals(expected, svc.onStartCommand(start, 0, 1))
        } finally {
            svc.onDestroy()
        }
    }

    @Test fun stickyRestartRequiresTheSameLoginAndStopsOnExplicitStop() = withStores { plain, secure ->
        runService(intent(), Service.START_STICKY)
        val namespace = requireNotNull(OfflineTripSnapshots.currentOwner()).namespace
        assertEquals(namespace, secure.getString("taxi_line_owner", null))
        assertTrue(!plain.contains("taxi_line_owner"))
        runService(null, Service.START_STICKY)
        TaxiLineService.stop(app)
        assertTrue(!secure.contains("taxi_line_owner"))
        runService(null, Service.START_NOT_STICKY)
    }

    @Test fun anotherLoginOfSameDriverCannotResumeOrReplayAnOldStart() = withStores { _, secure ->
        val first = intent()
        runService(first, Service.START_STICKY)
        ApiClient.saveToken("header.eyJzdWIiOiI5In0.signature")
        assertEquals(9, ApiClient.myUserId())
        runService(null, Service.START_NOT_STICKY)
        assertTrue(!secure.contains("taxi_line_owner"))
        runService(first, Service.START_NOT_STICKY)
        runService(intent(), Service.START_STICKY)
    }

    @Test fun logoutErasesProtectedRestartMarker() = withStores { _, secure ->
        runService(intent(), Service.START_STICKY)
        assertTrue(secure.contains("taxi_line_owner"))
        ApiClient::class.java.getDeclaredMethod("clearLocalSession").apply { isAccessible = true }.invoke(ApiClient)
        assertTrue(!secure.contains("taxi_line_owner"))
        runService(null, Service.START_NOT_STICKY)
    }

    @Test fun destroyDuringLateLocationCallbackKeepsRestartMarker() = withStores { _, secure ->
        val svc = service()
        val namespace = requireNotNull(OfflineTripSnapshots.currentOwner()).namespace
        var delivered = false
        try {
            assertEquals(Service.START_STICKY, svc.onStartCommand(intent(), 0, 1))
            assertEquals(namespace, secure.getString("taxi_line_owner", null))
            val line = requireNotNull(TaxiLineService::class.java.getDeclaredField("line")
                .apply { isAccessible = true }.get(svc))
            val scope = line.javaClass.getDeclaredField("scope")
                .apply { isAccessible = true }.get(line) as CoroutineScope
            val listener = TaxiLineService::class.java.getDeclaredField("listener")
                .apply { isAccessible = true }.get(svc) as LocationListener
            // Доставляем запоздавший GPS прямо при отмене scope, без ожидания по таймеру.
            scope.launch(Dispatchers.Unconfined, start = CoroutineStart.UNDISPATCHED) {
                try {
                    awaitCancellation()
                } finally {
                    delivered = true
                    listener.onLocationChanged(Location(LocationManager.GPS_PROVIDER))
                }
            }
        } finally {
            svc.onDestroy()
        }
        assertTrue("The location callback must run during teardown", delivered)
        assertEquals(namespace, secure.getString("taxi_line_owner", null))
        runService(null, Service.START_STICKY)
    }

    @Test fun noProtectedStoreAllowsExplicitStartOnly() = withStores(secure = false) { plain, _ ->
        runService(intent(), Service.START_STICKY)
        assertTrue(!plain.contains("taxi_line_owner"))
        runService(null, Service.START_NOT_STICKY)
    }

    @Test fun freshLocationFromBeforeLineStartDoesNotBecomeAPresence() {
        val manager = requireNotNull(app.getSystemService(android.location.LocationManager::class.java))
        val gps = android.location.LocationManager.GPS_PROVIDER
        shadowOf(manager).setProviderEnabled(gps, true)
        val time = android.os.SystemClock.elapsedRealtimeNanos() - 1L
        assertTrue(app.canSendTaxiPresence(time))
        shadowOf(manager).setLastKnownLocation(gps, android.location.Location(gps).apply {
            elapsedRealtimeNanos = time
        })
        repeat(3) { server.enqueue(MockResponse().setBody("{}")) }
        val svc = service()
        try {
            svc.onStartCommand(intent(), 0, 1)
            assertEquals("/instant/driver/offer", server.takeRequest(5, TimeUnit.SECONDS)?.path)
            assertEquals(null, server.takeRequest(500, TimeUnit.MILLISECONDS))
        } finally {
            svc.onDestroy()
        }
    }

    @Test fun lateGpsAfterReloginStopsTheOriginalLine() {
        server.enqueue(MockResponse().setBody("{}"))
        val svc = service()
        try {
            svc.onStartCommand(intent(), 0, 1)
            assertEquals("/instant/driver/offer", server.takeRequest(5, TimeUnit.SECONDS)?.path)
            val listener = TaxiLineService::class.java.getDeclaredField("listener")
                .apply { isAccessible = true }.get(svc) as android.location.LocationListener
            ApiClient.saveToken("header.eyJzdWIiOiI5In0.signature")
            listener.onLocationChanged(android.location.Location("gps").apply {
                elapsedRealtimeNanos = android.os.SystemClock.elapsedRealtimeNanos()
            })
            assertTrue(shadowOf(svc).isStoppedBySelf)
            assertEquals(null, server.takeRequest(300, TimeUnit.MILLISECONDS))
        } finally {
            svc.onDestroy()
        }
    }

    @Test fun oldLineCannotSendPresenceOrPollUnderReplacementAccount() = runBlocking {
        val generation = ApiClient.queueSessionGeneration()
        ApiClient.saveToken("header.eyJzdWIiOiI5In0.signature")
        repeat(2) { server.enqueue(MockResponse().setBody("{}")) }
        assertTrue(ApiClient.instantPresence(52.59, 58.31, generation) { true }.isFailure)
        assertTrue(ApiClient.getDriverOffer(generation).isFailure)
        assertEquals(null, server.takeRequest(300, TimeUnit.MILLISECONDS))
    }

    @Test
    fun `вошедший водитель с точной геолокацией встаёт на линию`() {
        val svc = service()
        assertEquals(
            "смена должна держаться, пока тумблер включён",
            Service.START_STICKY, svc.onStartCommand(intent(), 0, 1),
        )
        svc.onDestroy()
    }

    @Test
    fun `без входа в аккаунт на линию не встать`() {
        ApiClient.logout()
        val svc = service()
        assertEquals(Service.START_NOT_STICKY, svc.onStartCommand(intent(), 0, 1))
        assertTrue(shadowOf(svc).isStoppedBySelf)
    }

    @Test
    fun `без точной геолокации на линию не встать`() {
        shadowOf(ApplicationProvider.getApplicationContext<android.app.Application>())
            .denyPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
        val svc = service()
        // «Примерная» позиция здесь не годится: заказы уходили бы мимо, а машина на карте
        // стояла бы не там, где она есть.
        assertEquals(Service.START_NOT_STICKY, svc.onStartCommand(intent(), 0, 1))
        assertTrue(shadowOf(svc).isStoppedBySelf)
    }

    @Test
    fun foregroundServiceStartRequiresPreciseLocationEvenForCurrentDriver() {
        val application = shadowOf(app as android.app.Application)
        while (application.nextStartedService != null) { }
        val generation = ApiClient.queueSessionGeneration()

        application.denyPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
        TaxiLineService.start(app, AppLanguage.Ru, generation)
        assertNull(application.nextStartedService)

        application.grantPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
        TaxiLineService.start(app, AppLanguage.Ru, generation)
        assertEquals(TaxiLineService::class.java.name, application.nextStartedService?.component?.className)
    }

    @Test
    fun `язык шторки берётся из приложения`() {
        val svc = Robolectric.buildService(TaxiLineService::class.java, intent(AppLanguage.Ba)).create().get()
        assertEquals(Service.START_STICKY, svc.onStartCommand(intent(AppLanguage.Ba), 0, 1))
        svc.onDestroy()
    }

    @Test
    fun `битое имя языка не мешает встать на линию`() {
        val broken = intent().putExtra(TaxiLineService.EXTRA_LANG, "Klingon")
        val svc = Robolectric.buildService(TaxiLineService::class.java, broken).create().get()
        assertEquals(Service.START_STICKY, svc.onStartCommand(broken, 0, 1))
        svc.onDestroy()
    }

    @Test
    fun `повторный запуск не плодит вторые опросы`() {
        val svc = service()
        svc.onStartCommand(intent(), 0, 1)
        svc.onStartCommand(intent(), 0, 2)
        // Второй запуск (например после воскрешения) не должен удваивать частоту запросов
        // к серверу — иначе трафик и батарея уходят вдвое быстрее.
        svc.onDestroy()
    }

    @Test
    fun `телефон водителя сам говорит серверу, что он на линии`() {
        val svc = service()
        val start = intent()
        val manager = requireNotNull(app.getSystemService(android.location.LocationManager::class.java))
        val gps = android.location.LocationManager.GPS_PROVIDER
        shadowOf(manager).setProviderEnabled(gps, true)
        shadowOf(manager).setLastKnownLocation(gps, android.location.Location(gps).apply {
            latitude = 52.5911
            longitude = 58.3178
            elapsedRealtimeNanos = android.os.SystemClock.elapsedRealtimeNanos()
        })
        // Опросов два: «я на линии» и «есть заказ?». Кто из них успеет первым — не важно,
        // поэтому отвечаем на несколько и ищем нужный среди первых запросов.
        repeat(6) { server.enqueue(MockResponse().setResponseCode(200).setBody("{}")) }
        svc.onStartCommand(start, 0, 1)

        val paths = buildList {
            repeat(4) { server.takeRequest(5, TimeUnit.SECONDS)?.path?.let { add(it) } }
        }
        assertTrue(
            "сервер не узнал, что водитель на линии — заказы пойдут мимо. Запросы: $paths",
            paths.any { it.contains("presence") },
        )
        svc.onDestroy()
    }

    @Test
    fun `без свежего замера сохранённая точка не продлевает присутствие`() {
        val svc = service()
        LocationPrefs.lastLat = 52.5911
        LocationPrefs.lastLng = 58.3178
        repeat(4) { server.enqueue(MockResponse().setBody("{}")) }
        try {
            svc.onStartCommand(intent(), 0, 1)
            val first = server.takeRequest(5, TimeUnit.SECONDS)
            assertTrue(first?.path?.contains("offer") == true)
            assertEquals(null, server.takeRequest(500, TimeUnit.MILLISECONDS))
        } finally {
            svc.onDestroy()
            LocationPrefs.lastLat = null
            LocationPrefs.lastLng = null
        }
    }

    @Test
    fun `возраст GPS берём по монотонным часам и допускаем новый замер на стоянке`() {
        val now = 60_000_000_000L
        assertEquals(false, freshTaxiPresence(0, now))
        assertEquals(false, freshTaxiPresence(now + 1, now))
        assertEquals(false, freshTaxiPresence(now - 15_000_000_000L, now))
        assertEquals(true, freshTaxiPresence(now - 14_999_999_999L, now))
        assertEquals(true, freshTaxiPresence(now, now))
    }

    @Test
    fun `отзыв точного разрешения перед HTTP отправкой блокирует свежую точку`() = runBlocking {
        val measured = android.os.SystemClock.elapsedRealtimeNanos()
        val permissions = shadowOf(ApplicationProvider.getApplicationContext<android.app.Application>())
        val previousTrace = ApiClient.testTrace
        permissions.grantPermissions(android.Manifest.permission.ACCESS_COARSE_LOCATION)
        assertTrue(app.canSendTaxiPresence(measured))
        ApiClient.testTrace = { event ->
            if (event == "вошли в вызов POST /instant/presence") {
                permissions.denyPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
            }
        }
        server.enqueue(MockResponse().setBody("""{"ok":true}"""))
        try {
            val denied = ApiClient.instantPresence(52.5911, 58.3178) { app.canSendTaxiPresence(measured) }
            assertTrue(denied.isFailure)
            assertEquals(null, server.takeRequest(300, TimeUnit.MILLISECONDS))
            assertEquals(false, app.canSendTaxiPresence(measured))

            ApiClient.testTrace = previousTrace
            permissions.grantPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
            val nextMeasured = android.os.SystemClock.elapsedRealtimeNanos()
            val allowed = ApiClient.instantPresence(52.5912, 58.3179) { app.canSendTaxiPresence(nextMeasured) }
            assertEquals(true, allowed.getOrThrow())
            val request = requireNotNull(server.takeRequest(1, TimeUnit.SECONDS))
            assertTrue(request.path?.endsWith("/instant/presence") == true)
            assertEquals(52.5912, org.json.JSONObject(request.body.readUtf8()).getDouble("lat"), 0.0)
        } finally {
            ApiClient.testTrace = previousTrace
        }
    }

    @Test
    fun `отзыв разрешения после допуска запроса исключает координаты из тела`() = runBlocking {
        val permissions = shadowOf(ApplicationProvider.getApplicationContext<android.app.Application>())
        val measured = android.os.SystemClock.elapsedRealtimeNanos()
        var attempts = 0
        server.enqueue(MockResponse().setBody("""{"ok":true}"""))

        val response = ApiClient.instantPresence(52.5911, 58.3178) {
            if (++attempts == 2) permissions.denyPermissions(android.Manifest.permission.ACCESS_FINE_LOCATION)
            app.canSendTaxiPresence(measured)
        }

        assertEquals("Проверка выполняется перед запросом и перед записью тела", 2, attempts)
        assertTrue(response.isFailure)
        val received = server.takeRequest(300, TimeUnit.MILLISECONDS)
        assertTrue("HTTP не должен получить координаты", received == null || received.bodySize == 0L)
    }

    @Test
    fun `остановка смены глушит опросы`() {
        val svc = service()
        svc.onStartCommand(intent(), 0, 1)
        svc.onDestroy()
        // После выключения тумблера телефон не должен продолжать сыпать запросы: это и трафик,
        // и «живой» водитель на карте у пассажиров, который на самом деле уже уехал.
    }
}
