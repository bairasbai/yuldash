package com.yuldash.app

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class TaxiEstimateCopyGuardTest {
    @Test fun legacyPriceHoldDurationDoesNotBecomeAPricePromise() {
        val path = "app/src/main/java/com/yuldash/app/InstantOrderScreen.kt"
        val screen = listOf(File(path), File("../$path"), File("android/$path"))
            .firstOrNull(File::isFile)?.readText() ?: error("Не найден экран заказа такси")
        assertFalse(screen.contains("Цена закреплена на"))
        assertFalse(screen.contains("минутҡа беркетелгән"))
        assertTrue(screen.contains("appText(\"примерно\", \"яҡынса\")"))
    }
}
