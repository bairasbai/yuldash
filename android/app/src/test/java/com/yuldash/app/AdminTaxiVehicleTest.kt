package com.yuldash.app

import android.app.Application
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class AdminTaxiVehicleTest {
    private lateinit var server: MockWebServer

    @Before
    fun setUp() {
        ApiClient.resetForTest()
        server = MockWebServer().apply { start() }
        ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
        ApiClient.testTimeoutMs = 2000
    }

    @After
    fun tearDown() {
        ApiClient.resetForTest()
        ApiClient.testTimeoutMs = null
        server.shutdown()
    }

    @Test
    fun adminListReadsVehicleAndKeepsMissingFieldsOptional() = runBlocking {
        val version = "a".repeat(64)
        server.enqueue(
            MockResponse().setBody(
                """[
                    {"id":1,"review_version":"$version","class_review_supported":true,"vehicle":{
                        "make":"Lada","model":"Vesta","color":"белый","year":null,"seats":4,
                        "ac":true,"sedan":true,"leather":false,"light_salon":true,
                        "classes":["economy","comfort"],"plate":"скрыт"
                    }},
                    {"id":2,"vehicle":null,"review_version":null},
                    {"id":3,"class_review_supported":"true"}
                ]""",
            ),
        )

        val applications = ApiClient.adminTaxiApplications("all").getOrThrow()
        assertEquals("/admin/taxi-applications?status=all", requireNotNull(server.takeRequest(2, TimeUnit.SECONDS)).path)
        val first = applications.first()
        assertEquals(version, first.reviewVersion)
        assertTrue(first.classReviewSupported)
        val car = requireNotNull(first.vehicle)
        assertEquals("Lada", car.make)
        assertEquals("Vesta", car.model)
        assertEquals("белый", car.color)
        assertNull(car.year)
        assertEquals(4, car.seats)
        assertTrue(car.ac)
        assertTrue(car.sedan)
        assertFalse(car.leather)
        assertTrue(car.lightSalon)
        assertEquals(listOf("economy", "comfort"), car.classes)
        applications.drop(1).forEach {
            assertNull(it.vehicle)
            assertNull(it.reviewVersion)
            assertFalse(it.classReviewSupported)
        }
    }

    @Test
    fun reviewCommandsSendVersionWithTheirExistingBodyAndReturnConflict() = runBlocking {
        val version = "a".repeat(64)
        server.enqueue(MockResponse().setResponseCode(409).setBody("{}"))
        server.enqueue(MockResponse().setBody("{}"))
        server.enqueue(MockResponse().setBody("{}"))

        val conflict = ApiClient.adminApproveTaxiApplication(1, reviewVersion = version).exceptionOrNull()
        assertEquals(409, (conflict as? ApiException)?.status)
        val approve = requireNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        assertEquals("/admin/taxi-applications/1/approve", approve.path)
        val versionedLegacy = JSONObject(approve.body.readUtf8())
        assertEquals(version, versionedLegacy.getString("review_version"))
        assertFalse(versionedLegacy.has("confirmed_classes"))

        ApiClient.adminRejectTaxiApplication(1, comment = "Комментарий", reviewVersion = version).getOrThrow()
        val reject = requireNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        assertEquals("/admin/taxi-applications/1/reject", reject.path)
        val rejectBody = JSONObject(reject.body.readUtf8())
        assertEquals("Комментарий", rejectBody.getString("comment"))
        assertEquals(version, rejectBody.getString("review_version"))

        ApiClient.adminApproveTaxiApplication(2).getOrThrow()
        val legacyApprove = requireNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        assertFalse(JSONObject(legacyApprove.body.readUtf8()).has("review_version"))
    }

    @Test
    fun driverApplicationSendsExplicitFalseForUncheckedVehicleFeatures() = runBlocking {
        server.enqueue(MockResponse().setBody(
            """{"id":1,"status":"pending","docs_expired":false,"osago_photo_required":false,
                "inn":"123456789012","permit_number":"1234","birth_date":"1980-05-06","license_since_year":2010}""",
        ))
        ApiClient.applyTaxi(
            inn = "123456789012", permitNumber = "1234", birthDate = "1980-05-06", licenseSinceYear = 2010,
            permitPhotoUrl = "", osagoUrl = "", selfieUrl = "", criminalRecordUrl = "",
            carAc = false, carSedan = false, carLeather = false, carLightSalon = false,
        ).getOrThrow()

        val request = requireNotNull(server.takeRequest(2, TimeUnit.SECONDS))
        assertEquals("/taxi/apply", request.path)
        val body = JSONObject(request.body.readUtf8())
        listOf("car_ac", "car_sedan", "car_leather", "car_light_salon").forEach {
            assertEquals(false, body.get(it))
        }
    }
}
