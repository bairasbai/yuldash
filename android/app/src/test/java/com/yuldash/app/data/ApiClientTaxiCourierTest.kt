package com.yuldash.app.data

import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.launch
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.util.concurrent.TimeUnit

/**
 * Сетевой слой `ApiClient`: группа ТАКСИ (instant) и КУРЬЕР/ПОСЫЛКИ — на локальном MockWebServer.
 *
 * Зачем именно эти методы. Такси и курьер — самый нагруженный контракт клиента (деньги, статусы,
 * приватность), и до этого он не был покрыт НИ ОДНИМ тестом: соседние файлы `ApiClient*Test`
 * трогают auth/bookings/rides/ads/account и ни разу не заходят в instant/taxi/courier/parcel.
 * Ошибка в разборе одного поля здесь — это неверная сумма на экране или потерянный статус заказа.
 *
 * Что проверяем: путь и метод запроса, разбор snake_case-полей в DTO, обёртку голого массива
 * в `{items:[...]}`, значения по умолчанию (клиент новее сервера не должен падать) и ветки ошибок.
 * Базовый URL подменяется тест-хуком `ApiClient.testBaseUrl` (в проде он null).
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ApiClientTaxiCourierTest {

    private lateinit var server: MockWebServer

    @Before
    fun setup() {
        ApiClient.resetForTest()
        ApiClient.init(androidx.test.core.app.ApplicationProvider.getApplicationContext<android.content.Context>())
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
        server = MockWebServer()
        server.start()
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
    }

    @After
    fun teardown() {
        ApiClient.resetForTest()
        ApiClient.testBaseUrl = null
        server.shutdown()
    }

    private fun json(body: String) = MockResponse().setResponseCode(200).setBody(body)

    private fun breakdownOrder(role: String = "driver", status: String = "done") = JSONObject(
        """{"id":21,"driver_id":11,"status":"$status","role":"$role","from_lat":54.73,"from_lng":55.95,
            "to_lat":54.80,"to_lng":56.01,"boarding_revision":3,"reassigns":2}""",
    ).apply { if (status == "done") put("early_finish_reason", "breakdown") }

    @Test
    fun taxiBreakdownReadsAfterLostReplyWithoutASecondPost() = runBlocking {
        val shown = breakdownOrder(status = "onboard").toInstantOrderSnapshot()
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        server.enqueue(json(breakdownOrder().toString()))

        val ended = ApiClient.finishTaxiBreakdown(shown, ApiClient.queueSessionGeneration(), null, { true }, { false })
            .getOrThrow()
        val post = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        val read = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        assertEquals("POST", post.method)
        assertEquals("/instant/orders/21/breakdown", post.path)
        assertEquals("GET", read.method)
        assertEquals("/instant/orders/21", read.path)
        assertEquals(2, server.requestCount)
        val body = JSONObject(post.body.readUtf8())
        assertEquals(setOf("boarding_revision", "reassigns"), body.keys().asSequence().toSet())
        assertEquals(3, body.getInt("boarding_revision"))
        assertEquals(2, body.getInt("reassigns"))
        assertEquals("done", ended.status)
        assertEquals("breakdown", ended.earlyFinishReason)
    }

    @Test
    fun taxiBreakdownSendsOnlyConsentedFreshStopAndKeepsItPassengerOnly() = runBlocking {
        val shown = breakdownOrder(status = "onboard").toInstantOrderSnapshot()
        val point = JSONObject().put("lat", 54.75).put("lng", 55.98)
        val ended = breakdownOrder().put("breakdown_stop", point)
        server.enqueue(json(ended.toString()))
        val fix = TaxiArrivalFix(54.75, 55.98, System.currentTimeMillis(), android.os.SystemClock.elapsedRealtimeNanos())

        val driver = ApiClient.finishTaxiBreakdown(shown, ApiClient.queueSessionGeneration(), fix, { true }, { true })
            .getOrThrow()
        val request = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        assertEquals("/instant/orders/21/breakdown", request.path)
        val stop = JSONObject(request.body.readUtf8()).getJSONObject("stop")
        assertEquals(fix.lat, stop.getDouble("lat"), 0.0)
        assertEquals(fix.lng, stop.getDouble("lng"), 0.0)
        assertEquals(true, stop.get("shared"))
        assertEquals(java.time.Instant.ofEpochMilli(fix.measuredAtMs), java.time.Instant.parse(stop.getString("measured_at")))
        assertNull(driver.breakdownStop)
        val passenger = ended.put("role", "passenger").toInstantOrderSnapshot()
        assertEquals(TaxiStop(fix.lat, fix.lng, ""), passenger.breakdownStop)
        assertNull(ended.put("breakdown_stop", point.put("lat", "54.75")).toInstantOrderSnapshot().breakdownStop)
        assertNull(ended.put("breakdown_stop", point.put("lat", 91)).toInstantOrderSnapshot().breakdownStop)
    }

    @Test
    fun taxiBreakdownWithAnExpiredStopOnlyReadsTheCurrentOrder() = runBlocking {
        val onboard = breakdownOrder(status = "onboard")
        val shown = onboard.toInstantOrderSnapshot()
        val expired = TaxiArrivalFix(
            54.75, 55.98, System.currentTimeMillis() - TimeUnit.MINUTES.toMillis(2),
            android.os.SystemClock.elapsedRealtimeNanos(),
        )
        server.enqueue(json(onboard.toString()))
        val current = ApiClient.finishTaxiBreakdown(shown, ApiClient.queueSessionGeneration(), expired, { true }, { true })
            .getOrThrow()
        val read = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        assertEquals("GET", read.method)
        assertEquals("/instant/orders/21", read.path)
        assertEquals(1, server.requestCount)
        assertEquals("onboard", current.status)
    }

    @Test
    fun taxiReceiptChecksTheAuthoritativeMinorUnitTotal() = runBlocking {
        val cases = listOf(
            """"amount":188""" to 18800,
            """"amount":21474836""" to 2147483600,
            """"amount":21474837""" to null,
            """"amount_kop":0,"amount":99""" to 0,
            """"amount_kop":2147483647""" to Int.MAX_VALUE,
            """"amount_kop":2147483648,"amount":99""" to null,
            """"amount_kop":null,"amount":99""" to null,
            """"amount_kop":"18850","amount":99""" to null,
            """"amount_kop":188.5,"amount":99""" to null,
            """"amount_kop":-1,"amount":99""" to null,
        )
        for ((fields, expected) in cases) {
            server.enqueue(json("""{"order_id":71,"role":"passenger",$fields}"""))
            val result = ApiClient.getInstantReceipt(orderId = 71)
            if (expected == null) {
                assertTrue("Receipt must reject $fields", result.isFailure)
            } else {
                assertEquals(fields, expected, result.getOrThrow().amountKop)
            }
            assertEquals("/instant/orders/71/receipt", server.takeRequest().path)
        }
    }

    @Test
    fun taxiReceiptRestoresBreakdownReasonForBothRoles() = runBlocking {
        for (role in listOf("driver", "passenger")) {
            server.enqueue(json("""{"order_id":71,"role":"$role","amount_kop":11000,"early_finish_reason":"breakdown"}"""))
            val receipt = ApiClient.getInstantReceipt(orderId = 71).getOrThrow()
            assertEquals("breakdown", receipt.earlyFinishReason)
            assertEquals(11000, receipt.amountKop)
            assertEquals("/instant/orders/71/receipt", server.takeRequest().path)
        }
        server.enqueue(json("""{"order_id":71,"role":"passenger","amount_kop":11000}"""))
        assertEquals("", ApiClient.getInstantReceipt(orderId = 71).getOrThrow().earlyFinishReason)
    }

    @Test fun taxiRatingLostReplyReadsTheSameOrderWithoutRepeatingTheWrite() = runBlocking {
        for (role in listOf("passenger", "driver")) {
            server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
            server.enqueue(json("""{"order_id":71,"role":"$role","amount_kop":35050,"my_stars":4,"my_rating_tags":"safe"}"""))
            assertTrue(ApiClient.rateInstantOrder(71, 4, "safe", expectedRole = role).isSuccess)
            val post = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
            val read = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
            assertEquals("POST", post.method)
            assertEquals("/instant/orders/71/rate", post.path)
            assertEquals("GET", read.method)
            assertEquals("/instant/orders/71/receipt", read.path)
            assertEquals(post.getHeader("Authorization"), read.getHeader("Authorization"))
        }
        assertEquals(4, server.requestCount)
    }

    @Test fun taxiRatingReconciliationRejectsUnrelatedOrMalformedReceipt() = runBlocking {
        for ((confirmed, order, role, stars, tags) in listOf(
            listOf("false", "72", "driver", "4", "safe"),
            listOf("false", "71.5", "driver", "4", "safe"),
            listOf("false", "\"71\"", "driver", "4", "safe"),
            listOf("false", "71", "guest", "4", "safe"),
            listOf("false", "71", "passenger", "4", "safe"),
            listOf("false", "71", "driver", "3", "safe"),
            listOf("false", "71", "driver", "\"4\"", "safe"),
            listOf("false", "71", "driver", "4", "clean"),
            listOf("true", "71", "driver", "4", "safe"),
        )) {
            server.enqueue(MockResponse().setResponseCode(500))
            server.enqueue(json("""{"order_id":$order,"role":"$role","amount_kop":35050,"my_stars":$stars,"my_rating_tags":"$tags"}"""))
            assertEquals(confirmed.toBoolean(), ApiClient.rateInstantOrder(71, 4, "safe", expectedRole = "driver").isSuccess)
        }
        assertEquals(18, server.requestCount)
    }

    @Test fun taxiRatingKeepsExistingTagsOnStarsOnlyUpdateAndNeverReadsAfterDenial() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(500))
        server.enqueue(json("""{"order_id":71,"role":"passenger","amount_kop":35050,"my_stars":4,"my_rating_tags":"polite"}"""))
        assertTrue(ApiClient.rateInstantOrder(71, 4).isSuccess)
        server.enqueue(MockResponse().setResponseCode(403))
        assertTrue(ApiClient.rateInstantOrder(71, 4).isFailure)

        assertEquals(3, server.requestCount)
    }

    @Test fun taxiRatingRefreshesExpiredLoginThenReconcilesAResponseLostAfterTheWrite() = runBlocking {
        val oldAccess = "header.eyJzdWIiOiIxMSJ9.old"
        val newAccess = "header.eyJzdWIiOiIxMSJ9.new"
        server.enqueue(json("""{"access_token":"$oldAccess","refresh_token":"fixture-old"}"""))
        assertTrue(ApiClient.verifyCode("+79990000001", "1234", "Пассажир стенда").isSuccess)
        assertEquals("/auth/verify", server.takeRequest(2, TimeUnit.SECONDS)?.path)
        val owner = ApiClient.queueSessionGeneration()

        server.enqueue(MockResponse().setResponseCode(401))
        server.enqueue(json("""{"access_token":"$newAccess","refresh_token":"fixture-new"}"""))
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        server.enqueue(json("""{"order_id":71,"role":"passenger","amount_kop":35050,"my_stars":5}"""))

        assertTrue(ApiClient.rateInstantOrder(71, 5, expectedGeneration = owner, expectedRole = "passenger").isSuccess)
        val denied = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        val refresh = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        val written = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        val confirmed = checkNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        assertEquals(listOf("/instant/orders/71/rate", "/auth/refresh", "/instant/orders/71/rate", "/instant/orders/71/receipt"),
            listOf(denied.path, refresh.path, written.path, confirmed.path))
        assertEquals("Bearer $oldAccess", denied.getHeader("Authorization"))
        assertEquals("Bearer $newAccess", written.getHeader("Authorization"))
        assertEquals("Bearer $newAccess", confirmed.getHeader("Authorization"))
        assertEquals(owner, ApiClient.queueSessionGeneration())
        assertEquals(5, server.requestCount)
    }

    @Test fun taxiRatingReceiptKeepsItsNetworkRetryLimitAfterLoginRefresh() = runBlocking {
        val oldAccess = "header.eyJzdWIiOiIxMSJ9.old"
        val newAccess = "header.eyJzdWIiOiIxMSJ9.new"
        server.enqueue(json("""{"access_token":"$oldAccess","refresh_token":"fixture-old"}"""))
        assertTrue(ApiClient.verifyCode("+79990000001", "1234", "Пассажир стенда").isSuccess)
        assertEquals("/auth/verify", server.takeRequest(2, TimeUnit.SECONDS)?.path)
        val owner = ApiClient.queueSessionGeneration()

        server.enqueue(MockResponse().setResponseCode(500))
        server.enqueue(MockResponse().setResponseCode(401))
        server.enqueue(json("""{"access_token":"$newAccess","refresh_token":"fixture-new"}"""))
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
        server.enqueue(json("""{"order_id":71,"role":"passenger","amount_kop":35050,"my_stars":5}"""))

        assertTrue(ApiClient.rateInstantOrder(71, 5, expectedGeneration = owner, expectedRole = "passenger").isFailure)
        val requests = List(4) { checkNotNull(server.takeRequest(2, TimeUnit.SECONDS)) }
        assertEquals(
            listOf("/instant/orders/71/rate", "/instant/orders/71/receipt", "/auth/refresh", "/instant/orders/71/receipt"),
            requests.map { it.path },
        )
        assertEquals("Bearer $oldAccess", requests[1].getHeader("Authorization"))
        assertEquals("Bearer $newAccess", requests[3].getHeader("Authorization"))
        assertEquals(5, server.requestCount)
    }

    @Test
    fun taxiRestoreDistinguishesEmptyListFromUnreadableOrder() = runBlocking {
        val generation = ApiClient.queueSessionGeneration()
        val path = "/instant/orders/mine?limit=5&active_first=true"
        for (malformed in listOf(
            """[{}]""",
            """[{"id":91,"role":"driver","status":"accepted"}]""",
            """[{"id":91,"role":"passenger","status":"new-unknown-state"}]""",
            """[{"id":91,"role":"passenger","status":"expired","wait_until":"garbage"}]""",
            """[{"id":91,"role":"passenger","status":"expired"}]""",
            """[{"id":91,"role":"passenger","passenger_id":9,"status":"accepted"}]""",
            """[{"id":91,"role":"passenger","status":"accepted","from_lat":"broken"}]""",
            """[{"id":91,"role":"passenger","status":"accepted","from_lat":null}]""",
            """[{"id":91,"role":"passenger","status":"accepted","to_lng":181}]""",
            """[{"id":-1,"role":"passenger","status":"accepted"}]""",
            """[null]""",
        )) {
            server.enqueue(json(malformed))
            val restored = ApiClient.restoreTaxiOrder(generation)
            assertTrue("Recovery must fail for $malformed", restored.isFailure)
            assertEquals(path, server.takeRequest().path)
        }

        server.enqueue(json("[]"))
        assertNull(ApiClient.restoreTaxiOrder(generation).getOrThrow())
        assertEquals(path, server.takeRequest().path)

        server.enqueue(json("""[{"id":90,"role":"passenger","status":"expired","wait_until":null}]"""))
        assertNull(ApiClient.restoreTaxiOrder(generation).getOrThrow())
        assertEquals(path, server.takeRequest().path)

        val ride = """{"id":91,"role":"passenger","status":"arriving","from_lat":52.51,"from_lng":58.11,
            "to_lat":52.52,"to_lng":58.12,"from_text":"Test pickup","to_text":"Test destination"}"""
        val scheduled = """{"id":92,"role":"passenger","status":"scheduled","scheduled_at":"2031-01-01T12:00:00Z"}"""
        server.enqueue(json("[$ride,$scheduled]"))
        val recovered = checkNotNull(ApiClient.restoreTaxiOrder(generation).getOrThrow()).order
        assertEquals(91, recovered.id)
        assertEquals("arriving", recovered.status)
        assertEquals(listOf(52.51, 58.11, 52.52, 58.12),
            listOf(recovered.fromLat, recovered.fromLng, recovered.toLat, recovered.toLng))
        assertEquals(path, server.takeRequest().path)

        server.enqueue(json("[$ride,$scheduled]"))
        val orders = ApiClient.getMyInstantOrders(activeFirst = true).getOrThrow()
        assertEquals(listOf("arriving", "scheduled"), orders.map { it.status })
        assertEquals(path, server.takeRequest().path)

        server.enqueue(json("""[{"id":93,"role":"passenger","status":"expired","wait_until":"2099-01-01T12:00:00"}]"""))
        val queued = checkNotNull(ApiClient.restoreTaxiOrder(generation).getOrThrow()).order
        assertEquals(93, queued.id)
        assertTrue(queued.isWaitingQueue)
        assertEquals(path, server.takeRequest().path)
    }

    @Test
    fun taxiRoutePointsRequireCompletePairsForRecoveryAndDetail() {
        fun row() = JSONObject().put("id", 91).put("role", "passenger").put("status", "accepted")
        fun recover(order: JSONObject) = JSONObject().put("items", org.json.JSONArray().put(order))
            .toMyInstantOrders(activeFirst = true, ownerId = 11).single()
        fun reject(order: JSONObject) {
            assertTrue("Recovery accepted $order", runCatching { recover(order) }.exceptionOrNull() is java.io.IOException)
            assertTrue("Detail accepted $order", runCatching { order.toInstantOrderSnapshot() }.exceptionOrNull() is java.io.IOException)
        }
        for (point in listOf("from", "to")) {
            val lat = "${point}_lat"
            val lng = "${point}_lng"
            reject(row().put(lat, 54.735))
            reject(row().put(lng, 55.958))
            reject(row().put(lat, JSONObject.NULL).put(lng, 55.958))
            reject(row().put(lat, 54.735).put(lng, JSONObject.NULL))
            reject(row().put(lat, -90.1).put(lng, 55.958))
            reject(row().put(lat, 54.735).put(lng, 180.1))
            val valid = row().put(lat, -90.0).put(lng, 180.0)
            for (order in listOf(recover(valid), valid.toInstantOrderSnapshot())) {
                val pair = if (point == "from") order.fromLat to order.fromLng else order.toLat to order.toLng
                assertEquals(-90.0 to 180.0, pair)
            }
        }
        assertEquals(91, recover(row()).id)
        assertEquals(91, row().toInstantOrderSnapshot().id)
    }

    @Test
    fun compatibleTaxiDecoderDropsOnlyTheInvalidPoint() {
        val order = JSONObject("""
            {"id":91,"role":"driver","status":"arriving","from_lat":52.51,"to_lat":0.0,"to_lng":58.12}
        """.trimIndent()).toInstantOrderDto()
        assertEquals(0.0 to 0.0, order.fromLat to order.fromLng)
        assertEquals(0.0 to 58.12, order.toLat to order.toLng)

        val invalid = JSONObject("""
            {"from_lat":52.51,"from_lng":"invalid","to_lat":-91.0,"to_lng":58.12}
        """.trimIndent()).toInstantOrderDto()
        assertEquals(0.0 to 0.0, invalid.fromLat to invalid.fromLng)
        assertEquals(0.0 to 0.0, invalid.toLat to invalid.toLng)
    }

    @Test
    fun partialTaxiCreateReplyRecoversCommittedOrderWithoutRepeatingCreate() = runBlocking {
        server.enqueue(json("""
            {"id":41,"role":"passenger","status":"searching","to_lat":52.6}
        """.trimIndent()))
        server.enqueue(json("""{"status":"committed","order_id":41}"""))
        server.enqueue(json("""
            {"id":41,"role":"passenger","status":"searching","to_lat":52.6,"to_lng":58.4}
        """.trimIndent()))

        val delivery = ApiClient.createInstantOrder(52.5, 58.3, 52.6, 58.4, maxPriceKop = 25000).getOrThrow()
        assertEquals(41, delivery.order.id)
        assertEquals(52.6 to 58.4, delivery.order.toLat to delivery.order.toLng)
        assertEquals(3, server.requestCount)
        val create = server.takeRequest()
        assertEquals("POST", create.method)
        assertEquals("/instant/orders/attempt/v2", create.path)
        val key = JSONObject(create.body.readUtf8()).getString("request_key")
        val resolve = server.takeRequest()
        assertEquals("POST", resolve.method)
        assertEquals("/instant/orders/close-attempt/v1", resolve.path)
        assertEquals(key, JSONObject(resolve.body.readUtf8()).getString("request_key"))
        val details = server.takeRequest()
        assertEquals("GET", details.method)
        assertEquals("/instant/orders/41", details.path)
    }

    @Test
    fun arrivalProofUsesMeasurementTimeAndRejectsStaleOrFutureReadings() = runBlocking {
        val measuredMs = System.currentTimeMillis() - 1_234L
        val measuredNanos = android.os.SystemClock.elapsedRealtimeNanos()
        val fix = TaxiArrivalFix(54.735, 55.958, measuredMs, measuredNanos)
        val minute = TimeUnit.MINUTES.toNanos(1)
        assertTrue(fix.isFresh(measuredMs + 60_000, measuredNanos + minute))
        assertFalse(fix.isFresh(measuredMs + 60_001, measuredNanos + minute))
        assertFalse(fix.isFresh(measuredMs + 60_000, measuredNanos + minute + 1))
        assertFalse(fix.isFresh(measuredMs - 1, measuredNanos))
        assertFalse(fix.isFresh(measuredMs, measuredNanos - 1))
        val reply = """{"id":91,"role":"driver","driver_id":11,"status":"arriving","reassigns":3,
            "arriving_at":"2026-12-30T00:01:00Z","waiting_started_at":"2026-12-30T00:03:00Z"}"""
        server.enqueue(json(reply))
        val order = ApiClient.instantArrived(91, 3, fix = fix) { true }.getOrThrow()
        assertEquals("2026-12-30T00:01:00Z", order.arrivingAt)
        assertEquals("2026-12-30T00:03:00Z", order.waitingStartedAt)
        val request = server.takeRequest()
        assertEquals("/instant/orders/91/arrived", request.path)
        val body = JSONObject(request.body.readUtf8())
        assertEquals(4, body.length())
        assertEquals(3, body.getInt("reassigns"))
        assertEquals(54.735, body.getDouble("lat"), 0.0)
        assertEquals(55.958, body.getDouble("lng"), 0.0)
        assertEquals(java.time.Instant.ofEpochMilli(measuredMs).toString(), body.getString("measured_at"))

        server.enqueue(json(reply))
        assertTrue(ApiClient.instantArrived(91, 4, fix = fix) { false }.isFailure)
        val unverified = JSONObject(server.takeRequest().body.readUtf8())
        assertEquals(1, unverified.length())
        assertEquals(4, unverified.getInt("reassigns"))
        var checks = 0
        assertTrue(ApiClient.instantArrived(91, 3, fix = fix) { ++checks == 1 }.isFailure)
        assertEquals(2, checks)
        assertEquals(2, server.requestCount)
    }

    @Test
    fun partialDriverTransitionRepliesFailAndReadbackKeepsTheServerStage() = runBlocking {
        suspend fun arrived(id: Int) = ApiClient.instantArrived(id, reassigns = 0)
        suspend fun onboard(id: Int) = ApiClient.instantOnboard(id)
        suspend fun done(id: Int) = ApiClient.instantDone(id)
        val transitions = listOf(
            Triple("arrived", "arriving", ::arrived),
            Triple("onboard", "onboard", ::onboard),
            Triple("done", "done", ::done),
        )
        for ((path, status, send) in transitions) {
            server.enqueue(json("""
                {"id":91,"role":"driver","driver_id":11,"status":"$status","to_lng":58.4}
            """.trimIndent()))
            assertTrue("The $path reply cannot confirm the route", send(91).exceptionOrNull() is java.io.IOException)
            val post = server.takeRequest()
            assertEquals("POST", post.method)
            assertEquals("/instant/orders/91/$path", post.path)

            server.enqueue(json("""
                {"id":91,"role":"driver","driver_id":11,"status":"$status","to_lat":52.6,"to_lng":58.4}
            """.trimIndent()))
            val confirmed = ApiClient.getInstantOrder(91).getOrThrow()
            assertEquals(status, confirmed.status)
            assertEquals(52.6 to 58.4, confirmed.toLat to confirmed.toLng)
            val details = server.takeRequest()
            assertEquals("GET", details.method)
            assertEquals("/instant/orders/91", details.path)
        }
        assertEquals(6, server.requestCount)
    }

    @Test
    fun unreadableTaxiDetailsCannotSupplyActionOrRoute() = runBlocking {
        for (badFields in listOf(""""id":91.9""", """"id":91,"driver_id":11.9""", """"id":91,"from_lat":null""")) {
            server.enqueue(json("""{$badFields,"status":"accepted","role":"driver"}"""))
            assertTrue("Invalid taxi details must be rejected: $badFields", ApiClient.getInstantOrder(91).isFailure)
            assertEquals("/instant/orders/91", server.takeRequest().path)
        }
        server.enqueue(json("""{"id":91,"driver_id":11,"status":"accepted","role":"driver"}"""))
        assertEquals(11, ApiClient.getInstantOrder(91).getOrThrow().driverId)
        assertEquals("/instant/orders/91", server.takeRequest().path)
    }

    @Test
    fun explicitLogoutClearsTaxiMarkersAndRejectsLateSubmission() = runBlocking {
        val context = androidx.test.core.app.ApplicationProvider.getApplicationContext<android.content.Context>()
        val prefs = context.getSharedPreferences("taxi_attempt_v1", android.content.Context.MODE_PRIVATE)
        TripPassStore.init(context)
        val previous = ApiClient.queueSessionGeneration()
        server.enqueue(json("""{"id":41,"role":"passenger","status":"expired"}"""))
        val delivery = ApiClient.createInstantOrder(52.5, 58.3, 52.6, 58.4, maxPriceKop = 25000).getOrThrow()
        assertEquals(1, prefs.all.size)
        server.enqueue(json("{}"))
        ApiClient.logout()
        assertTrue(prefs.all.isEmpty())
        awaitOfflineWriteSnapshotReset02()
        ApiClient.saveToken("header.eyJzdWIiOiIyMiJ9.signature")
        assertTrue(ApiClient.createInstantOrder(52.5, 58.3, 52.6, 58.4, maxPriceKop = 25000, expectedGeneration = previous).isFailure)
        delivery.acknowledge()
        assertTrue(prefs.all.isEmpty())
    }

    @Test
    fun lostTaxiResponse_commitAndInterruptedLookup_neverReplayCreate() = runBlocking {
        val result = """{"status":"committed","order_id":41}"""
        server.enqueue(MockResponse().setResponseCode(503))
        server.enqueue(json(result))
        server.enqueue(json("""{"id":42,"role":"passenger","status":"accepted"}"""))
        assertTrue(ApiClient.createInstantOrder(52.5, 58.3, 52.6, 58.4, maxPriceKop = 25000).isFailure)
        val sent = server.takeRequest()
        assertEquals("/instant/orders/attempt/v2", sent.path)
        val key = JSONObject(sent.body.readUtf8()).getString("request_key")
        assertEquals(4, java.util.UUID.fromString(key).version())
        fun verifyClose() {
            val close = server.takeRequest()
            assertEquals("/instant/orders/close-attempt/v1", close.path)
            val body = JSONObject(close.body.readUtf8())
            assertEquals(1, body.length())
            assertEquals(key, body.getString("request_key"))
            assertEquals("/instant/orders/41", server.takeRequest().path)
        }
        verifyClose()
        val generation = ApiClient.queueSessionGeneration()
        repeat(2) { handoff ->
            server.enqueue(json(result))
            server.enqueue(json("""{"id":41,"role":"passenger","passenger_id":11,"status":"expired"}"""))
            val delivery = checkNotNull(ApiClient.restoreTaxiOrder(generation).getOrThrow())
            assertEquals(41, delivery.order.id)
            if (handoff == 1) delivery.acknowledge()
            verifyClose()
        }
        server.enqueue(json("""{"items":[]}"""))
        assertNull(ApiClient.restoreTaxiOrder(generation).getOrThrow())
        assertEquals("/instant/orders/mine", server.takeRequest().requestUrl!!.encodedPath)
        assertEquals(8, server.requestCount)
    }

    @Test
    fun taxiCreateAndBootTimeout_recoverUntilScreenAccepts_onlyAckExactKey() = runBlocking {
        val generation = ApiClient.queueSessionGeneration()
        fun expired(id: Int) = json("""{"id":$id,"status":"expired","role":"passenger"}""")
        server.enqueue(expired(41))
        val first = ApiClient.createInstantOrder(52.5, 58.3, 52.6, 58.4, maxPriceKop = 25000).getOrThrow()
        val original = JSONObject(server.takeRequest().body.readUtf8()).getString("request_key")
        suspend fun recover(id: Int, key: String): TaxiOrderAttempt.Delivery {
            server.enqueue(json("""{"status":"committed","order_id":$id}"""))
            server.enqueue(expired(id))
            val delivery = checkNotNull(ApiClient.restoreTaxiOrder(generation).getOrThrow())
            assertEquals(id, delivery.order.id)
            val close = server.takeRequest()
            assertEquals("/instant/orders/close-attempt/v1", close.path)
            assertEquals(key, JSONObject(close.body.readUtf8()).getString("request_key"))
            assertEquals("/instant/orders/$id", server.takeRequest().path)
            return delivery
        }
        // GET завершился, но ожидающий доступности экран отменён до публикации.
        val received = kotlinx.coroutines.CompletableDeferred<Unit>()
        val boot = launch {
            val delivery = recover(41, original)
            received.complete(Unit)
            kotlinx.coroutines.delay(Long.MAX_VALUE)
            delivery.acknowledge()
        }
        kotlinx.coroutines.withTimeout(5000) { received.await() }
        boot.cancel()
        boot.join()
        assertTrue(boot.isCancelled)
        recover(41, original).acknowledge()
        server.enqueue(expired(42))
        ApiClient.createInstantOrder(52.5, 58.3, 52.6, 58.4, maxPriceKop = 25000).getOrThrow()
        val next = JSONObject(server.takeRequest().body.readUtf8()).getString("request_key")
        assertTrue(original != next)
        first.acknowledge()
        recover(42, next).acknowledge()
        assertEquals(8, server.requestCount)
    }

    @Test
    fun unresolvedTaxiAttempt_survivesAccountChange_andClosedDoesNotSubmitAgain() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(503))
        server.enqueue(MockResponse().setResponseCode(503))
        assertTrue(ApiClient.createInstantOrder(52.5, 58.3, 52.6, 58.4, maxPriceKop = 25000).isFailure)
        val key = JSONObject(server.takeRequest().body.readUtf8()).getString("request_key")
        assertEquals("/instant/orders/close-attempt/v1", server.takeRequest().path)
        ApiClient.saveToken("header.eyJzdWIiOiIyMiJ9.signature")
        server.enqueue(json("""{"items":[]}"""))
        assertNull(ApiClient.restoreTaxiOrder(ApiClient.queueSessionGeneration()).getOrThrow())
        assertEquals("/instant/orders/mine", server.takeRequest().requestUrl!!.encodedPath)
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
        server.enqueue(json("""{"status":"closed","order_id":null}"""))
        assertTrue(ApiClient.createInstantOrder(52.5, 58.3, 52.6, 58.4, maxPriceKop = 25000).isFailure)
        val close = server.takeRequest()
        assertEquals("/instant/orders/close-attempt/v1", close.path)
        assertEquals(key, JSONObject(close.body.readUtf8()).getString("request_key"))
        assertEquals(4, server.requestCount)
    }

    // ---------------------------- Такси: оценка цены ----------------------------

    @Test
    fun instantEstimate_parsesPriceDistanceAndSurge() = runBlocking {
        server.enqueue(
            json(
                """{"price":320,"distance_km":12.4,"eta_min":18.0,"pickup_eta_min":4,
                   "zone":"Баймак","category":"standard","tariff_id":2,"surge_k":1.25,
                   "surge_note":{"ru":"Много заказов","ba":"Заказ күп"},"base_price":260}"""
            )
        )
        val est = ApiClient.instantEstimate(52.5, 58.3, 52.6, 58.4).getOrThrow()
        assertEquals(320, est.price)
        assertEquals(12.4, est.distanceKm, 0.001)
        assertEquals(4, est.pickupEtaMin)
        assertEquals(1.25, est.surgeK, 0.001)
        assertEquals("Много заказов", est.surgeNoteRu)
        assertEquals("Заказ күп", est.surgeNoteBa)
        val recorded = server.takeRequest()
        assertEquals("POST", recorded.method)
        assertEquals("/instant/estimate", recorded.path)
    }

    /**
     * Ночной тариф (§ instant_service.night_note): сервер уже отдавал поле, клиент его не читал
     * (2026-09-18) — наценка была видна, а причина нет. Проверяем и разбор, и default для
     * старого/дневного ответа без этих полей (клиент не должен падать и не должен считать ночь).
     */
    @Test
    fun instantEstimate_parsesNightNote() = runBlocking {
        server.enqueue(
            json(
                """{"price":410,"distance_km":9.0,"eta_min":14.0,"night":true,"night_k":1.2,
                   "night_note":{"ru":"Ночной тариф: дороже на 20%","ba":"Төнгө тариф: 20%-ҡа ҡиммәт"}}"""
            )
        )
        val est = ApiClient.instantEstimate(52.5, 58.3, 52.6, 58.4).getOrThrow()
        assertTrue(est.night)
        assertEquals(1.2, est.nightK, 0.001)
        assertEquals("Ночной тариф: дороже на 20%", est.nightNoteRu)
        assertEquals("Төнгө тариф: 20%-ҡа ҡиммәт", est.nightNoteBa)
    }

    @Test
    fun instantEstimate_dayEstimate_nightDefaultsFalse() = runBlocking {
        server.enqueue(json("""{"price":300,"distance_km":6.0,"eta_min":10.0}"""))
        val est = ApiClient.instantEstimate(52.5, 58.3, 52.6, 58.4).getOrThrow()
        assertEquals(false, est.night)
        assertEquals("", est.nightNoteRu)
    }

    /**
     * «Не знаю время подачи» сервер отдаёт как null — и это должно доехать до экрана именно как
     * «неизвестно», а не как бодрое «0 минут». Ноль здесь читался бы как «машина уже у подъезда».
     */
    @Test
    fun instantEstimate_nullPickupEta_staysNull() = runBlocking {
        server.enqueue(json("""{"price":200,"distance_km":5.0,"eta_min":9.0,"pickup_eta_min":null}"""))
        val est = ApiClient.instantEstimate(52.5, 58.3, 52.6, 58.4).getOrThrow()
        assertNull(est.pickupEtaMin)
    }

    // ---------------------------- Такси: заказ ----------------------------

    @Test
    fun consentBindsOwnerProposalAndExactAmountAndDoesNotReplay() = runBlocking {
        val generation = ApiClient.queueSessionGeneration()
        val jsonOrder = JSONObject("""{"id":71,"role":"passenger","status":"offered","price_consent":{
            "id":"one","reason":"pickup","previous_kop":21000,"total_kop":24550}}""")
        val order = jsonOrder.toInstantOrderDto()
        assertEquals(TaxiPriceConsent("one", "pickup", 21000, 24550), order.priceConsent)
        assertTrue(confirmTaxiPrice(order.copy(passengerId = 22), generation).isFailure)
        assertTrue(confirmTaxiPrice(order.copy(status = "accepted"), generation).isFailure)
        assertTrue(confirmTaxiPrice(order, generation - 1).isFailure)
        assertEquals(0, server.requestCount)
        jsonOrder.getJSONObject("price_consent").put("id", "two").put("total_kop", 25000)
        server.enqueue(json(jsonOrder.toString()))
        val updated = confirmTaxiPrice(order, generation).getOrThrow()
        assertEquals("two", updated.priceConsent?.id)
        val sent = server.takeRequest()
        assertEquals("POST", sent.method)
        assertEquals("/instant/orders/71/price-consent", sent.path)
        val body = JSONObject(sent.body.readUtf8())
        assertEquals("one", body.getString("proposal_id"))
        assertEquals(24550, body.getInt("max_price_kop"))
        server.enqueue(json("{}").setResponseCode(401))
        assertTrue(confirmTaxiPrice(updated, generation).isFailure)
        assertEquals(2, server.requestCount)
        jsonOrder.getJSONObject("price_consent").put("total_kop", 25000.5)
        assertNull(jsonOrder.toInstantOrderDto().priceConsent)
        val driver = jsonOrder.put("role", "driver").put("price_consent_waiting", true).toInstantOrderDto()
        assertTrue(driver.priceConsentWaiting)
        assertNull(driver.priceConsent)
    }

    @Test
    fun discountedQuoteIsBoundToTheOpenSelectedClass() = runBlocking {
        server.enqueue(json("""{"price":300,"category":"comfort","price_with_discount":240,"promo_discount_kop":6000,
            "options":[{"category":"comfort","price":300,"open":true}]}"""))
        val quote = ApiClient.instantEstimate(52.5, 58.3, 52.6, 58.4, category = "comfort").getOrThrow()
        assertEquals(24000, quote.visiblePriceKop("comfort"))
        assertNull(quote.visiblePriceKop("standard"))
        assertNull(quote.copy(options = listOf(quote.options.single().copy(open = false))).visiblePriceKop("comfort"))
    }

    @Test
    fun createInstantOrder_sendsCommentAndEntrance() = runBlocking {
        server.enqueue(json("""{"id":7,"status":"searching","role":"passenger"}"""))
        ApiClient.createInstantOrder(
            52.5, 58.3, 52.6, 58.4, maxPriceKop = 25000,
            fromText = "Ленина 12", toText = "Вокзал",
            comment = "за магазином, синие ворота", entrance = "2 подъезд",
        ).getOrThrow()
        val recorded = server.takeRequest()
        assertEquals("POST", recorded.method)
        assertEquals("/instant/orders/attempt/v2", recorded.path)
        val body = recorded.body.readUtf8()
        assertEquals(25000, org.json.JSONObject(body).getInt("max_price_kop"))
        // В селе адрес «Ленина 12» без ориентира бесполезен — комментарий обязан доехать до водителя.
        assertTrue(body.contains("за магазином, синие ворота"))
        assertTrue(body.contains("2 подъезд"))
    }

    /** Пустые необязательные поля в тело не кладём — лишний шум в запросе ни к чему. */
    @Test
    fun createInstantOrder_skipsEmptyOptionalFields() = runBlocking {
        server.enqueue(json("""{"id":8,"status":"searching","role":"passenger"}"""))
        ApiClient.createInstantOrder(52.5, 58.3, 52.6, 58.4, maxPriceKop = 25000).getOrThrow()
        val body = server.takeRequest().body.readUtf8()
        assertTrue(!body.contains("comment"))
        assertTrue(!body.contains("entrance"))
        assertTrue(!body.contains("for_phone"))
    }

    /**
     * Госномер, деньги и предупреждения ожидания — то, из-за чего пассажир садится не в ту машину
     * или спорит о сумме. Проверяем, что они доезжают из ответа сервера без потерь.
     */
    @Test
    fun getMyInstantOrders_parsesPlateMoneyAndWaiting() = runBlocking {
        server.enqueue(
            json(
                """[{"id":15,"status":"onboard","role":"passenger","price_estimate":300,"price_final":340,
                   "driver_plate":"Х123УХ102","driver_name":"Ильдар","driver_car":"Лада Гранта",
                   "waiting_fee_kop":4500,"cancel_fee_kop":0,"no_show":false,
                   "wait_free_min":3,"wait_fee_rub_per_min":5,"surge_k":1.0,
                   "created_at":"2026-08-01T09:15:00"}]"""
            )
        )
        val list = ApiClient.getMyInstantOrders(limit = 5).getOrThrow()
        assertEquals(1, list.size)
        val o = list[0]
        assertEquals(15, o.id)
        assertEquals("onboard", o.status)
        assertEquals("Х123УХ102", o.driverPlate)
        assertEquals(340, o.priceFinal)
        assertEquals(4500, o.waitingFeeKop)
        assertEquals(3, o.waitFreeMin)
        assertEquals("2026-08-01T09:15:00", o.createdAt)
        assertEquals("/instant/orders/mine?limit=5", server.takeRequest().path)
    }

    /**
     * Старый сервер новых полей не присылает. Клиент обязан это пережить и показать пустоту,
     * а не упасть: иначе обновлённое приложение ломается о неподнятый бэкенд.
     */
    @Test
    fun getMyInstantOrders_oldServerWithoutNewFields_usesDefaults() = runBlocking {
        server.enqueue(json("""[{"id":3,"status":"done","role":"passenger","price_estimate":100}]"""))
        val o = ApiClient.getMyInstantOrders().getOrThrow().first()
        assertEquals("", o.driverPlate)
        assertEquals("", o.comment)
        assertEquals(false, o.forOther)
        assertNull(o.createdAt)
    }

    @Test
    fun instantCancel_sendsReason() = runBlocking {
        server.enqueue(json("""{"id":21,"status":"cancelled","role":"passenger"}"""))
        val o = ApiClient.instantCancel(21, reason = "долго ждать").getOrThrow()
        assertEquals("cancelled", o.status)
        val recorded = server.takeRequest()
        assertEquals("/instant/orders/21/cancel", recorded.path)
        val body = JSONObject(recorded.body.readUtf8())
        assertEquals("долго ждать", body.getString("reason"))
        assertFalse(body.has("max_cancel_fee_kop"))
    }

    @Test
    fun ackReadsOnlyTheRequestedOrderFromEnvelope() = runBlocking {
        for (id in listOf(21, 22)) {
            server.enqueue(json("""{"ok":true,"order":{"id":$id,"status":"onboard","role":"driver"}}"""))
            val result = ApiClient.ackDestination(21)
            if (id == 21) assertEquals(id, result.getOrThrow().id) else assertTrue(result.isFailure)
            assertEquals("/instant/orders/21/destination/ack", server.takeRequest().path)
        }
    }

    @Test
    fun declineNamesThePendingRequestOrExplicitlyEndsTheTrip() = runBlocking {
        val timestamp = "2026-10-10T10:00:00.123456Z"
        val order = JSONObject("""{"id":21,"status":"onboard","role":"driver"}""")
        for (expected in listOf(timestamp, "")) {
            order.put("pending_destination", if (expected.isEmpty()) JSONObject.NULL else JSONObject().put("asked_at", expected))
            val response = if (expected.isEmpty()) {
                """{"ok":true,"finished_early":true,"order":{"id":21,"status":"done","role":"driver","pending_destination":null}}"""
            } else {
                """{"ok":true,"kept_old_destination":true,"order":{"id":21,"status":"onboard","role":"driver","pending_destination":null}}"""
            }
            server.enqueue(json(response))
            val askedAt = requireNotNull(order.toInstantOrderDto().destinationDeclineAskedAt())
            val updated = ApiClient.declineDestination(21, "shift_end", askedAt).getOrThrow()
            assertEquals(21, updated.id)
            assertEquals(if (expected.isEmpty()) "done" else "onboard", updated.status)
            assertFalse(updated.hasPendingDestination)
            val request = server.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/instant/orders/21/destination/decline", request.path)
            val body = JSONObject(request.body.readUtf8())
            assertEquals(expected, body.get("asked_at"))
            assertEquals("shift_end", body.get("reason"))
        }
        for (invalid in listOf(JSONObject.NULL, 13, " ")) {
            order.put("pending_destination", JSONObject().put("asked_at", invalid))
            assertNull(order.toInstantOrderDto().destinationDeclineAskedAt())
        }
    }

    @Test
    fun passengerCancelSendsExactLimitEvenWhenFreeAndDoesNotReplayConflict() = runBlocking {
        assertTrue(ApiClient.instantCancel(21, maxCancelFeeKop = -1).isFailure)
        assertEquals(0, server.requestCount)
        for (amount in listOf(0, 8450)) {
            server.enqueue(MockResponse().setResponseCode(409).setBody(
                """{"detail":{"ru":"Цена отмены выросла.","ba":"Кире алыу хаҡы артты."}}"""
            ))
            val result = ApiClient.instantCancel(21, reason = "plans_changed", maxCancelFeeKop = amount)
            assertEquals(409, (result.exceptionOrNull() as ApiException).status)
            val request = server.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/instant/orders/21/cancel", request.path)
            val body = JSONObject(request.body.readUtf8())
            assertEquals(amount, body.get("max_cancel_fee_kop"))
            assertEquals("plans_changed", body.getString("reason"))
        }
        assertEquals(2, server.requestCount)
    }

    /** Сервер ответил ошибкой — она обязана доехать статусом, а не превратиться в «пустой список». */
    @Test
    fun getMyInstantOrders_serverError_returnsApiException() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(500).setBody("""{"detail":"boom"}"""))
        val res = ApiClient.getMyInstantOrders()
        assertTrue(res.isFailure)
        assertEquals(500, (res.exceptionOrNull() as ApiException).status)
    }

    // ---------------------------- Такси: доступность ----------------------------

    @Test
    fun getTaxiAvailability_parsesBilingualMessage() = runBlocking {
        server.enqueue(
            json(
                """{"enabled":false,"reason":"city_off","city":"Сибай",
                   "message":{"ru":"Такси здесь скоро","ba":"Бында такси тиҙҙән"}}"""
            )
        )
        val av = ApiClient.getTaxiAvailability(52.5, 58.3).getOrThrow()
        assertEquals(false, av.enabled)
        assertEquals("city_off", av.reason)
        assertEquals("Сибай", av.city)
        assertEquals("Такси здесь скоро", av.messageRu)
        assertEquals("Бында такси тиҙҙән", av.messageBa)
    }

    // ---------------------------- Админ: журнал предрейсовых ----------------------------

    /**
     * Журнал предрейсовых подтверждений (580-ФЗ) — юридический след: при разборе ДТП видно,
     * кто и когда заявил о готовности. Сервер вёл его давно, клиент не запрашивал вообще.
     */
    @Test
    fun adminPretripJournal_parsesDayAndEntries() = runBlocking {
        server.enqueue(
            json(
                """{"day":"2026-08-01","items":[
                   {"driver_id":4,"name":"Ильдар","phone":"+79270000000",
                    "confirmed_at":"2026-08-01T06:12:00","note":"выспался"}]}"""
            )
        )
        val j = ApiClient.adminPretripJournal("2026-08-01").getOrThrow()
        assertEquals("2026-08-01", j.day)
        assertEquals(1, j.items.size)
        assertEquals(4, j.items[0].driverId)
        assertEquals("выспался", j.items[0].note)
        assertEquals("/admin/taxi/pretrip?day=2026-08-01", server.takeRequest().path)
    }

    /** Без даты день выбирает сервер — параметр не шлём вовсе. */
    @Test
    fun adminPretripJournal_withoutDay_omitsQuery() = runBlocking {
        server.enqueue(json("""{"day":"2026-08-03","items":[]}"""))
        ApiClient.adminPretripJournal().getOrThrow()
        assertEquals("/admin/taxi/pretrip", server.takeRequest().path)
    }

    // ---------------------------- Курьер и посылки ----------------------------

    /**
     * Два фида курьера намеренно РАЗНЫЕ: «по пути» (`/parcels/available`) и профессиональные
     * заказы (`/courier/available`). Их однажды приняли за дубль и чуть не удалили один —
     * тест фиксирует, что это разные адреса и оба живые.
     */
    @Test
    fun availableParcels_andCourierAvailable_useDifferentEndpoints() = runBlocking {
        server.enqueue(json("""{"items":[{"id":1,"from_city":"Баймак","to_city":"Сибай","status":"new"}]}"""))
        ApiClient.getAvailableParcels().getOrThrow()
        assertTrue(server.takeRequest().path!!.startsWith("/parcels/available"))

        server.enqueue(json("""{"items":[{"id":2,"from_city":"Сибай","to_city":"Уфа","status":"new"}]}"""))
        ApiClient.getCourierAvailable().getOrThrow()
        assertTrue(server.takeRequest().path!!.startsWith("/courier/available"))
    }

    @Test
    fun getAvailableParcels_passesCityFilters() = runBlocking {
        server.enqueue(json("""{"items":[]}"""))
        ApiClient.getAvailableParcels(fromCity = "Баймак", toCity = "Сибай").getOrThrow()
        val path = server.takeRequest().path.orEmpty()
        assertTrue(path.contains("from_city="))
        assertTrue(path.contains("to_city="))
    }

    /** Деньги и тип доставки: по ним курьер решает, брать заказ или нет. */
    @Test
    fun getCourierAvailable_parsesMoneyAndDeliveryType() = runBlocking {
        server.enqueue(
            json(
                """{"items":[{"id":9,"sender_id":3,"from_city":"Баймак","to_city":"Сибай",
                   "size":"m","description":"коробка","receiver_name":"Айгуль","receiver_phone":"",
                   "fee_kop":0,"status":"new","confirm_code":"","created_at":"2026-08-02T10:00:00",
                   "delivery_type":"buy_bring","urgency":"now","price_kop":45000,
                   "commission_kop":3600,"cod_amount_kop":120000,"declared_value_kop":50000}]}"""
            )
        )
        val p = ApiClient.getCourierAvailable().getOrThrow().first()
        assertEquals("buy_bring", p.deliveryType)
        assertEquals("now", p.urgency)
        assertEquals(45000, p.priceKop)
        assertEquals(3600, p.commissionKop)
        assertEquals(120000, p.codAmountKop)
        assertEquals(50000, p.declaredValueKop)
    }

    /**
     * Телефон получателя сервер отдаёт ТОЛЬКО тому, кому положено. Пустая строка — это «скрыт»,
     * и она обязана оставаться пустой: подставлять что-то своё нельзя (приватность, §8).
     */
    @Test
    fun parcel_hiddenPhoneStaysEmpty() = runBlocking {
        server.enqueue(
            json(
                """{"items":[{"id":10,"sender_id":3,"from_city":"Баймак","to_city":"Сибай","size":"s",
                   "description":"документы","receiver_name":"Айгуль","receiver_phone":"",
                   "fee_kop":0,"status":"new","confirm_code":"","created_at":"2026-08-02T10:00:00"}]}"""
            )
        )
        val p = ApiClient.getAvailableParcels().getOrThrow().first()
        assertEquals("", p.receiverPhone)
        assertEquals("", p.confirmCode)
        assertEquals("poputka", p.deliveryType)   // старый сервер без поля → попутка, а не пусто
    }

    /** Возврат посылки: причина и время должны доехать, иначе статус «возвращена» нечем объяснить. */
    @Test
    fun getCarryingParcels_parsesReturnFields() = runBlocking {
        server.enqueue(
            json(
                """{"items":[{"id":12,"sender_id":3,"from_city":"Баймак","to_city":"Сибай","size":"m",
                   "description":"мёд","receiver_name":"Айгуль","receiver_phone":"+79270000001",
                   "fee_kop":0,"status":"returned","confirm_code":"4455",
                   "created_at":"2026-08-01T10:00:00","return_reason":"получателя нет дома",
                   "returned_at":"2026-08-02T18:00:00"}]}"""
            )
        )
        val p = ApiClient.getCarryingParcels().getOrThrow().first()
        assertEquals("returned", p.status)
        assertEquals("получателя нет дома", p.returnReason)
        assertEquals("2026-08-02T18:00:00", p.returnedAt)
    }

    @Test
    fun getCourierAvailable_serverError_returnsApiException() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(403).setBody("""{"detail":"not approved"}"""))
        val res = ApiClient.getCourierAvailable()
        assertTrue(res.isFailure)
        assertEquals(403, (res.exceptionOrNull() as ApiException).status)
    }

    // ------------------ Посылка: где забрать и куда привезти ------------------
    // До этого в посылке был только город: курьер брал заказ и ехал «в Баймак» — ни дома,
    // ни калитки. Ориентир («у мечети, синие ворота») обязан доехать до сервера и обратно.

    @Test
    fun createParcel_sendsPickupAndDropoffAddresses() = runBlocking {
        server.enqueue(json("""{"id":31,"from_city":"Баймак","to_city":"Сибай","status":"new"}"""))
        ApiClient.createParcel(
            fromCity = "Баймак", toCity = "Сибай", size = "s", description = "мёд",
            receiverName = "Айгуль", receiverPhone = "+79270000001", rulesAccepted = true,
            fromAddress = "у мечети, синие ворота", toAddress = "за школой, белый дом",
        ).getOrThrow()
        val recorded = server.takeRequest()
        assertEquals("POST", recorded.method)
        assertEquals("/parcels", recorded.path)
        val body = recorded.body.readUtf8()
        assertTrue(body.contains("from_address"))
        assertTrue(body.contains("у мечети, синие ворота"))
        assertTrue(body.contains("to_address"))
        assertTrue(body.contains("за школой, белый дом"))
    }

    /** Ориентир необязателен: не указали — ключей в теле нет вовсе (как comment/entrance у такси). */
    @Test
    fun createParcel_skipsEmptyAddresses() = runBlocking {
        server.enqueue(json("""{"id":32,"from_city":"Баймак","to_city":"Сибай","status":"new"}"""))
        ApiClient.createParcel(
            fromCity = "Баймак", toCity = "Сибай", size = "s", description = "",
            receiverName = "Айгуль", receiverPhone = "+79270000001", rulesAccepted = true,
        ).getOrThrow()
        val body = server.takeRequest().body.readUtf8()
        assertTrue(!body.contains("from_address"))
        assertTrue(!body.contains("to_address"))
    }

    /** Обратно адреса приходит те же ключи — иначе курьеру нечего показать на карточке. */
    @Test
    fun getMyParcels_parsesAddresses() = runBlocking {
        server.enqueue(
            json(
                """{"items":[{"id":33,"sender_id":3,"from_city":"Баймак","to_city":"Сибай","size":"m",
                   "description":"мёд","receiver_name":"Айгуль","receiver_phone":"+79270000001",
                   "fee_kop":0,"status":"accepted","confirm_code":"1234",
                   "created_at":"2026-08-02T10:00:00",
                   "from_address":"у мечети, синие ворота","to_address":"за школой, белый дом"}]}"""
            )
        )
        val p = ApiClient.getMyParcels().getOrThrow().first()
        assertEquals("у мечети, синие ворота", p.fromAddress)
        assertEquals("за школой, белый дом", p.toAddress)
    }

    /**
     * Старый сервер этих ключей не пришлёт — клиент обязан отдать пустые строки и не упасть.
     * Пустая строка потом означает «блок не рисуем», а не «прочерк вместо адреса».
     */
    @Test
    fun getMyParcels_oldServerWithoutAddresses_returnsEmptyStrings() = runBlocking {
        server.enqueue(
            json(
                """{"items":[{"id":34,"sender_id":3,"from_city":"Баймак","to_city":"Сибай","size":"m",
                   "description":"мёд","receiver_name":"Айгуль","receiver_phone":"+79270000001",
                   "fee_kop":0,"status":"new","confirm_code":"1234",
                   "created_at":"2026-08-02T10:00:00"}]}"""
            )
        )
        val p = ApiClient.getMyParcels().getOrThrow().first()
        assertEquals("", p.fromAddress)
        assertEquals("", p.toAddress)
    }

    // ---------------------------- Фото на границах ответственности ----------------------------

    /**
     * «Взял целой» уходит именно на переходе в путь: заказ берут заранее, а рядом с посылкой
     * курьер оказывается позже — снимок в момент принятия заявки физически невозможен.
     */
    @Test
    fun setParcelStatus_sendsPickupPhotoOnTransit() = runBlocking {
        server.enqueue(json("""{"id":31,"status":"in_transit","from_city":"Баймак","to_city":"Сибай",
            "size":"m","description":"мёд","receiver_name":"Айгуль","receiver_phone":"",
            "fee_kop":0,"confirm_code":"","created_at":"2026-08-03T10:00:00","sender_id":3,
            "pickup_photo_url":"/media/p31.jpg"}""")) 
        val p = ApiClient.setParcelStatus(31, "in_transit", pickupPhotoUrl = "/media/p31.jpg").getOrThrow()
        assertEquals("/media/p31.jpg", p.pickupPhotoUrl)
        val recorded = server.takeRequest()
        assertEquals("/parcels/31/status", recorded.path)
        assertTrue(recorded.body.readUtf8().contains("pickup_photo_url"))
    }

    /** Снимок необязателен: без него тело запроса не должно тащить пустой ключ. */
    @Test
    fun setParcelStatus_withoutPhoto_omitsKey() = runBlocking {
        server.enqueue(json("""{"id":32,"status":"in_transit","from_city":"Баймак","to_city":"Сибай",
            "size":"s","description":"","receiver_name":"Айгуль","receiver_phone":"",
            "fee_kop":0,"confirm_code":"","created_at":"2026-08-03T10:00:00","sender_id":3}""")) 
        ApiClient.setParcelStatus(32, "in_transit").getOrThrow()
        val body = server.takeRequest().body.readUtf8()
        assertTrue(!body.contains("pickup_photo_url"))
        assertTrue(!body.contains("delivery_photo_url"))
    }

    /** Оба снимка разбираются из ответа — без них показывать в карточке было бы нечего. */
    @Test
    fun parcel_parsesBothPhotos() = runBlocking {
        server.enqueue(json("""{"items":[{"id":33,"sender_id":3,"from_city":"Баймак","to_city":"Сибай",
            "size":"m","description":"банка мёда","receiver_name":"Айгуль","receiver_phone":"+79270000001",
            "fee_kop":0,"status":"delivered","confirm_code":"1234","created_at":"2026-08-01T10:00:00",
            "pickup_photo_url":"/media/take.jpg","delivery_photo_url":"/media/give.jpg"}]}"""))
        val p = ApiClient.getCarryingParcels().getOrThrow().first()
        assertEquals("/media/take.jpg", p.pickupPhotoUrl)
        assertEquals("/media/give.jpg", p.deliveryPhotoUrl)
    }

    /** Старый сервер снимков не шлёт — клиент получает пустые строки, а не падает. */
    @Test
    fun parcel_oldServerWithoutPhotos_usesEmpty() = runBlocking {
        server.enqueue(json("""{"items":[{"id":34,"sender_id":3,"from_city":"Баймак","to_city":"Сибай",
            "size":"s","description":"","receiver_name":"Айгуль","receiver_phone":"",
            "fee_kop":0,"status":"new","confirm_code":"","created_at":"2026-08-01T10:00:00"}]}"""))
        val p = ApiClient.getAvailableParcels().getOrThrow().first()
        assertEquals("", p.pickupPhotoUrl)
        assertEquals("", p.deliveryPhotoUrl)
    }

    // ---------------------------- Срок доставки ----------------------------
    // Отправитель говорит, к какому дню нужно; курьер видит этот день ДО того, как взяться.
    // Это договорённость, а не прогноз: обещать минуты там, где всё держится на попутчике, нельзя.

    @Test
    fun createParcel_sendsDeliverBy() = runBlocking {
        server.enqueue(json("""{"id":41,"from_city":"Баймак","to_city":"Сибай","status":"new"}"""))
        ApiClient.createParcel(
            fromCity = "Баймак", toCity = "Сибай", size = "s", description = "мёд",
            receiverName = "Айгуль", receiverPhone = "+79270000001", rulesAccepted = true,
            deliverBy = "2026-08-05",
        ).getOrThrow()
        val recorded = server.takeRequest()
        assertEquals("POST", recorded.method)
        assertEquals("/parcels", recorded.path)
        val body = recorded.body.readUtf8()
        assertTrue(body.contains("deliver_by"))
        assertTrue(body.contains("2026-08-05"))
    }

    /**
     * «Не срочно» — это значение по умолчанию, и ключа в теле быть не должно вовсе.
     * Пустая строка на сервере читалась бы как дата, а навязанный дедлайн отпугивает курьеров,
     * которым он не по пути.
     */
    @Test
    fun createParcel_withoutDeliverBy_omitsKey() = runBlocking {
        server.enqueue(json("""{"id":42,"from_city":"Баймак","to_city":"Сибай","status":"new"}"""))
        ApiClient.createParcel(
            fromCity = "Баймак", toCity = "Сибай", size = "s", description = "",
            receiverName = "Айгуль", receiverPhone = "+79270000001", rulesAccepted = true,
        ).getOrThrow()
        assertTrue(!server.takeRequest().body.readUtf8().contains("deliver_by"))
    }

    /** У курьерского заказа срок тот же самый: одна форма — один контракт. */
    @Test
    fun createCourierOrder_sendsDeliverBy() = runBlocking {
        server.enqueue(json("""{"id":43,"from_city":"Баймак","to_city":"Сибай","status":"new"}"""))
        ApiClient.createCourierOrder(
            fromCity = "Баймак", toCity = "Сибай",
            fromLat = 52.5, fromLng = 58.3, toLat = 52.6, toLng = 58.4,
            size = "m", description = "коробка",
            receiverName = "Айгуль", receiverPhone = "+79270000001", rulesAccepted = true,
            deliveryType = "courier", urgency = "now",
            deliverBy = "2026-08-06",
        ).getOrThrow()
        val recorded = server.takeRequest()
        assertEquals("/courier/orders", recorded.path)
        assertTrue(recorded.body.readUtf8().contains("2026-08-06"))
    }

    /** Признак просрочки считает СЕРВЕР — клиент обязан его донести, а не пересчитывать по часам телефона. */
    @Test
    fun parcel_parsesDeliverByAndOverdue() = runBlocking {
        server.enqueue(
            json(
                """{"items":[{"id":44,"sender_id":3,"from_city":"Баймак","to_city":"Сибай","size":"m",
                   "description":"мёд","receiver_name":"Айгуль","receiver_phone":"+79270000001",
                   "fee_kop":0,"status":"in_transit","confirm_code":"1234",
                   "created_at":"2026-08-01T10:00:00","deliver_by":"2026-08-02","overdue":true}]}"""
            )
        )
        val p = ApiClient.getMyParcels().getOrThrow().first()
        assertEquals("2026-08-02", p.deliverBy)
        assertEquals(true, p.overdue)
    }

    /**
     * Старый сервер этих ключей не пришлёт: срок → null («не срочно», блок не рисуем),
     * просрочка → false. Обновлённое приложение не должно ломаться о неподнятый бэкенд.
     */
    @Test
    fun parcel_oldServerWithoutDeadline_usesNullAndFalse() = runBlocking {
        server.enqueue(
            json(
                """{"items":[{"id":45,"sender_id":3,"from_city":"Баймак","to_city":"Сибай","size":"s",
                   "description":"","receiver_name":"Айгуль","receiver_phone":"",
                   "fee_kop":0,"status":"new","confirm_code":"","created_at":"2026-08-01T10:00:00"}]}"""
            )
        )
        val p = ApiClient.getAvailableParcels().getOrThrow().first()
        assertNull(p.deliverBy)
        assertEquals(false, p.overdue)
    }

    // ---------------------------- Такси: промокод-скидка на поездку ----------------------------
    // Скидку оплачивает Юлдаш (из своей комиссии, не хватило — доплата водителю в кошелёк), поэтому
    // цифры в этих трёх тестах — не косметика: по ним человек решает, ехать ли, и сколько отдать
    // водителю на руки. Ошибка в разборе = спор в машине.

    /**
     * Выгода обязана доехать до экрана ДО заказа: сколько было, сколько стало и сколько сэкономлено.
     * Подсказку сервер шлёт объектом {ru, ba} — иначе башкирский пользователь увидел бы русский текст.
     */
    @Test
    fun instantEstimate_parsesPromoDiscount() = runBlocking {
        server.enqueue(
            json(
                """{"price":500,"distance_km":9.0,"eta_min":14.0,"zone":"Баймак","category":"standard",
                   "promo_code":"TAXI150","promo_discount_kop":15000,"price_with_discount":350,
                   "promo_note":{"ru":"Скидка по промокоду −150 ₽. Её оплачивает Юлдаш.",
                                 "ba":"Промокод буйынса ташлама −150 һум. Уны Юлдаш түләй."}}"""
            )
        )
        val est = ApiClient.instantEstimate(52.5, 58.3, 52.6, 58.4).getOrThrow()
        assertEquals("TAXI150", est.promoCode)
        assertEquals(15000, est.promoDiscountKop)
        assertEquals(350, est.priceWithDiscount)
        assertTrue(est.hasPromoDiscount)
        // На кнопке и в цене — сумма со скидкой, а не полная: человек платит ровно то, что нажал.
        assertEquals(350, est.priceToPay)
        assertTrue(est.promoNoteRu.startsWith("Скидка"))
        assertTrue(est.promoNoteBa.contains("Юлдаш"))
    }

    /**
     * Скидки нет — сервер честно шлёт нули и promo_note:null. На экране в этом случае не должно
     * быть ни «−0 ₽», ни перечёркнутой цены: цена к оплате равна обычной.
     */
    @Test
    fun instantEstimate_withoutPromo_isZeroAndSilent() = runBlocking {
        server.enqueue(
            json(
                """{"price":420,"distance_km":7.0,"eta_min":11.0,"promo_code":"",
                   "promo_discount_kop":0,"price_with_discount":420,"promo_note":null}"""
            )
        )
        val est = ApiClient.instantEstimate(52.5, 58.3, 52.6, 58.4).getOrThrow()
        assertEquals("", est.promoCode)
        assertEquals(0, est.promoDiscountKop)
        assertEquals("", est.promoNoteRu)
        assertEquals("", est.promoNoteBa)
        assertEquals(false, est.hasPromoDiscount)
        assertEquals(420, est.priceToPay)
    }

    /**
     * Заказ: скидка зафиксирована, и обе стороны видят ОДНУ сумму «на руки» (цена минус скидка).
     * Полная цена при этом никуда не девается — из неё считается доход водителя.
     */
    @Test
    fun getInstantOrder_parsesPromoDiscountAndPassengerPrice() = runBlocking {
        server.enqueue(
            json(
                """{"id":51,"status":"accepted","role":"passenger","price_estimate":500,"price_final":null,
                   "promo_discount_kop":15000,"passenger_price_kop":35000}"""
            )
        )
        val o = ApiClient.getInstantOrder(51).getOrThrow()
        assertEquals(15000, o.promoDiscountKop)
        assertEquals(35000, o.passengerPriceKop)
        assertTrue(o.hasPromoDiscount)
        assertEquals(35000, o.passengerPayKop)     // столько человек реально отдаёт водителю
        assertEquals(50000, o.fullPriceKop)        // а столько стоила поездка целиком
        assertEquals("/instant/orders/51", server.takeRequest().path)
    }

    /**
     * Старый сервер полей скидки не пришлёт. Нули и пустые строки — и НИКАКИХ «0 ₽» в сумме
     * к оплате: человеку, который расплачивается в машине, показываем полную цену поездки.
     */
    @Test
    fun instantPromoFields_oldServer_areZeroWithoutCrash() = runBlocking {
        server.enqueue(json("""{"price":300,"distance_km":6.0,"eta_min":10.0}"""))
        val est = ApiClient.instantEstimate(52.5, 58.3, 52.6, 58.4).getOrThrow()
        assertEquals("", est.promoCode)
        assertEquals(0, est.promoDiscountKop)
        assertEquals("", est.promoNoteRu)
        assertEquals("", est.promoNoteBa)
        assertEquals(300, est.priceToPay)          // фолбэк на обычную цену, а не 0 ₽

        server.enqueue(json("""{"id":52,"status":"done","role":"passenger","price_estimate":280,"price_final":300}"""))
        val o = ApiClient.getInstantOrder(52).getOrThrow()
        assertEquals(0, o.promoDiscountKop)
        assertEquals(0, o.passengerPriceKop)
        assertEquals(false, o.hasPromoDiscount)
        assertEquals(30000, o.passengerPayKop)     // фактическая цена поездки, а не ноль
    }

    /** Активация кода на скидку: клиент обязан знать сумму, чтобы сказать «сработает само при заказе». */
    @Test
    fun applyPromo_parsesTaxiRideDiscount() = runBlocking {
        server.enqueue(
            json(
                """{"ok":true,"kind":"taxi_ride","perk_value":300,"discount_kop":30000,
                   "message_ru":"Код принят — 300 ₽ скидки на поездку в такси",
                   "message_ba":"Код ҡабул ителде — таксиға 300 һум ташлама"}"""
            )
        )
        val res = ApiClient.applyPromo("taxi300").getOrThrow()
        assertEquals("taxi_ride", res.kind)
        assertEquals(30000, res.discountKop)
        // Код уходит на сервер в верхнем регистре — там он и хранится.
        assertTrue(server.takeRequest().body.readUtf8().contains("TAXI300"))
    }

    /** «Мой промокод»: скидка цела и ждёт заказа — экран говорит об этом, а не молчит. */
    @Test
    fun getMyPromo_parsesDiscountFate() = runBlocking {
        server.enqueue(
            json(
                """{"promo":{"code":"TAXI150","title":"Первая поездка","kind":"taxi_ride","perk_value":150},
                   "redeemed_at":"2026-08-01T10:00:00","discount_kop":15000,
                   "discount_available":true,"discount_used_order_id":null}"""
            )
        )
        val mine = ApiClient.getMyPromo().getOrThrow()!!
        assertEquals("TAXI150", mine.code)
        assertEquals(15000, mine.discountKop)
        assertEquals(true, mine.discountAvailable)
        assertNull(mine.discountUsedOrderId)
    }

    // ==================== Разбор №2 (2026-08-03): новый контракт ====================

    private val version = "2026-12-27T16:00:00.123456+00:00"

    @Test
    fun instantDecline_neverSendsUnversionedRequests() = runBlocking {
        server.enqueue(json("""{"id":7,"status":"cancelled"}"""))
        for (missing in listOf(null, "", " ")) {
            assertTrue(ApiClient.instantDecline(7, missing, true, ApiClient.queueSessionGeneration()).isFailure)
        }
        assertEquals(0, server.requestCount)
    }

    /** Причина отказа водителя — диагностика матчинга. Без неё видно только «не берут». */
    @Test
    fun instantDecline_sendsReasonWhenGiven() = runBlocking {
        server.enqueue(json("""{"id":7,"status":"cancelled","decline_event_id":91}"""))
        val event = requireNotNull(ApiClient.instantDecline(7, version, true, ApiClient.queueSessionGeneration()).getOrThrow())
        val req = server.takeRequest()
        assertEquals("POST", req.method)
        assertEquals("/instant/orders/7/decline", req.path)
        val offer = JSONObject(req.body.readUtf8())
        assertEquals(2, offer.length())
        assertEquals(version, offer.getString("offer_expires_at"))
        assertEquals(true, offer.get("track_reason"))
        server.enqueue(json("""{"recorded":true}"""))
        ApiClient.instantDeclineReason(event, "far").getOrThrow()
        val note = server.takeRequest()
        assertEquals("POST", note.method)
        assertEquals("/instant/orders/7/decline-reason", note.path)
        val body = JSONObject(note.body.readUtf8())
        assertEquals(2, body.length())
        assertEquals(91, body.get("decline_id"))
        assertEquals("far", body.get("reason"))
    }

    @Test
    fun instantDecline_doesNotSendOldOfferOrReasonWithNewAccount() = runBlocking {
        val previous = ApiClient.queueSessionGeneration()
        ApiClient.saveToken("header.eyJzdWIiOiIyMiJ9.signature")
        server.enqueue(json("""{"id":7,"status":"expired"}"""))

        assertTrue(ApiClient.instantDecline(7, version, false, previous).isFailure)
        assertTrue(ApiClient.instantDeclineReason(TaxiDeclineEvent(7, 91, previous), "far").isFailure)
        assertEquals(0, server.requestCount)
    }

    @Test
    fun instantDecline_omitsEmptyReason() = runBlocking {
        server.enqueue(json("""{"id":8,"status":"searching","decline_event_id":91}"""))
        assertNull(ApiClient.instantDecline(8, version, false, ApiClient.queueSessionGeneration()).getOrThrow())
        val body = JSONObject(server.takeRequest().body.readUtf8())
        assertEquals(false, body.get("track_reason"))
        assertEquals(version, body.getString("offer_expires_at"))
        assertFalse(body.has("reason"))
    }

    @Test fun instantDecline_requiresMatchingOrderAndPositiveIntegerEvent() = runBlocking {
        val generation = ApiClient.queueSessionGeneration()
        for (bad in listOf("null", "0", "-1", "2.5", "\"3\"", "true", "2147483648")) {
            server.enqueue(json("""{"id":7,"status":"cancelled","decline_event_id":$bad}"""))
            assertNull(ApiClient.instantDecline(7, version, true, generation).getOrThrow())
        }
        server.enqueue(json("""{"id":8,"status":"cancelled","decline_event_id":91}"""))
        assertTrue(ApiClient.instantDecline(7, version, true, generation).isFailure)
    }

    @Test fun instantDecline_lostReplyNeverReplaysEitherMutation() = runBlocking {
        val generation = ApiClient.queueSessionGeneration()
        repeat(3) { server.enqueue(MockResponse().setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AFTER_REQUEST)) }
        assertTrue(ApiClient.instantDecline(7, version, true, generation).isFailure)
        assertEquals(1, server.requestCount)
        assertTrue(ApiClient.instantDeclineReason(TaxiDeclineEvent(7, 91, generation), "far").isFailure)
        assertEquals(2, server.requestCount)
    }

    /** Вес/тип/хрупкость видны курьеру ДО принятия — по ним он и решает, берётся ли. */
    @Test
    fun parcel_parsesCargoFields() = runBlocking {
        server.enqueue(
            json(
                """{"items":[{"id":3,"sender_id":1,"courier_id":null,"from_city":"Баймак",
                   "to_city":"Сибай","size":"medium","description":"мёд","receiver_name":"Гөлнара",
                   "fee_kop":0,"status":"created","created_at":"2026-08-03T09:00:00",
                   "weight_kg":12.5,"cargo_type":"food","fragile":true}]}"""
            )
        )
        val card = ApiClient.getAvailableParcels().getOrThrow().first()
        assertEquals(12.5, card.weightKg, 0.001)
        assertEquals("food", card.cargoType)
        assertEquals(true, card.fragile)
    }

    /** Старый сервер полей не отдаёт — клиент обязан подставить «не указано», а не упасть. */
    @Test
    fun parcel_cargoFieldsDefaultWhenServerIsOlder() = runBlocking {
        server.enqueue(
            json(
                """{"items":[{"id":4,"sender_id":1,"courier_id":null,"from_city":"Акъяр",
                   "to_city":"Сибай","size":"small","description":"","receiver_name":"Азат",
                   "fee_kop":0,"status":"created","created_at":"2026-08-03T09:00:00"}]}"""
            )
        )
        val card = ApiClient.getAvailableParcels().getOrThrow().first()
        assertEquals(0.0, card.weightKg, 0.001)
        assertEquals("", card.cargoType)
        assertEquals(false, card.fragile)
    }

    /** Отправка груза: нулевые значения не шлём — они значат «отправитель не указал». */
    @Test
    fun createParcel_sendsOnlyFilledCargoFields() = runBlocking {
        server.enqueue(json("""{"id":5,"sender_id":1,"courier_id":null,"from_city":"Баймак",
            "to_city":"Сибай","size":"small","description":"","receiver_name":"Х","fee_kop":0,
            "status":"created","created_at":"2026-08-03T09:00:00"}"""))
        ApiClient.createParcel(
            fromCity = "Баймак", toCity = "Сибай", size = "small", description = "",
            receiverName = "Х", receiverPhone = "+79990000000", rulesAccepted = true,
            weightKg = 3.0, cargoType = "medicine", fragile = false,
        ).getOrThrow()
        val body = server.takeRequest().body.readUtf8()
        assertTrue(body.contains("weight_kg"))
        assertTrue(body.contains("medicine"))
        assertTrue("хрупкость по умолчанию не шлём", !body.contains("fragile"))
    }

    /** «Не застал получателя»: посылка остаётся у курьера, а не разворачивается за 60 км. */
    @Test
    fun parcelAttemptFailed_hitsTheRightEndpoint() = runBlocking {
        server.enqueue(json("""{"id":6,"sender_id":1,"courier_id":2,"from_city":"Сибай",
            "to_city":"Акъяр","size":"small","description":"","receiver_name":"Х","fee_kop":0,
            "status":"in_transit","created_at":"2026-08-03T09:00:00","delivery_attempts":1}"""))
        val p = ApiClient.parcelAttemptFailed(6, reason = "никого нет дома").getOrThrow()
        val req = server.takeRequest()
        assertEquals("/parcels/6/attempt-failed", req.path)
        assertEquals("in_transit", p.status)
    }
}
