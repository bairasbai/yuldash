package com.yuldash.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** Сторож утверждённого гибрида B+A для откликов на заявку. */
class RequestResponsesGuardTest {

    private fun source(name: String): String {
        var dir = File("").absoluteFile
        repeat(6) {
            val direct = File(dir, "app/src/main/java/com/yuldash/app/$name")
            if (direct.isFile) return direct.readText()
            val nested = File(dir, "android/app/src/main/java/com/yuldash/app/$name")
            if (nested.isFile) return nested.readText()
            dir = dir.parentFile ?: return ""
        }
        return ""
    }

    @Test
    fun `option B plus A keeps price first and trust next`() {
        val screen = source("RidesRequestsChatScreens.kt")
        assertTrue(screen.contains("ResponseMoneyHero(response)"))
        assertTrue(screen.contains("ResponseDriverTrust(response)"))
        assertTrue(screen.indexOf("ResponseMoneyHero(response)") < screen.indexOf("ResponseDriverTrust(response)"))
        // «Твой», а не «Ваш»: в Юлдаше обращение на «ты», это держит ToneSourceGuardTest.
        assertTrue(screen.contains("Твой бюджет"))
        assertTrue(screen.contains("Предложение"))
        assertTrue(screen.contains("Цена фиксируется после принятия"))
    }

    @Test
    fun `screen preserves every bargain decision and adaptive layout`() {
        val screen = source("RidesRequestsChatScreens.kt")
        assertTrue(screen.contains("canAccept = canTake"))
        assertTrue(screen.contains("canCounter = response.canCounter"))
        assertTrue(screen.contains("else if (response.status == \"offered\")"))
        assertTrue(screen.contains("LocalDensity.current.fontScale <= 1.15f"))
        assertTrue(screen.contains("appText(\"Отказаться\", \"Баш тартыу\")"))
        assertTrue(screen.contains("appText(\"Своя цена\", \"Үҙ хаҡым\")"))
        assertTrue(screen.contains("appText(\"Поехать с ним\", \"Уның менән барырға\")"))
    }

    @Test
    fun counterPriceNeverChangesTypedAmount() {
        for (invalid in listOf("", "120.5", "120,5", "-120", "+120", "1e2", "1 20", "100001", "1000000")) {
            assertNull(invalid, parseBargainPrice(invalid))
        }
        assertEquals(0, parseBargainPrice("0"))
        assertEquals(120, parseBargainPrice("120"))
        assertEquals(100_000, parseBargainPrice("100000"))
    }

    @Test
    fun `api carries only real request and public driver facts`() {
        val api = source("data/RequestRouteDtos.kt")
        assertTrue(api.contains("driverVerified = optBoolean(\"driver_verified\")"))
        assertTrue(api.contains("driverTripsCount = optInt(\"driver_trips_count\")"))
        assertTrue(api.contains("driverCar = optString(\"driver_car\")"))
        assertTrue(api.contains("requestMaxPrice = optInt(\"request_max_price\")"))
        assertTrue("JSON null must remain absent; a real date must still come from the server",
            Regex("""requestDesiredAt\s*=\s*if\s*\(isNull\("request_desired_at"\)\)\s*null\s*else\s*optString\("request_desired_at"\)\.ifBlank\s*\{\s*null\s*}""")
                .containsMatchIn(api))
    }
}
