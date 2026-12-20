package com.yuldash.app

import android.app.Application
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class AdminTaxiComplaintBreakdownTest {
    @Test
    fun keepsSignedFiniteAmountsAndHistoricalNumericStrings() {
        val raw = """{"ride_price":120.5,"pickup_fee":-20,"options_fee":"-0.25","weather_fee":"+2e1"}"""

        assertEquals(
            "ride_price: 120.5 · pickup_fee: -20 · options_fee: -0.25 · weather_fee: +2e1",
            formatPriceComplaintBreakdown(raw),
        )
    }

    @Test
    fun skipsZeroAndNonAmountsWithoutHidingValidValues() {
        val raw = """
            {
                "zero": 0, "zeroText": "-0.0", "none": null, "empty": " ", "junk": "abc",
                "boolean": true, "booleanText": "false", "infinite": 1e309,
                "infiniteText": "Infinity", "notANumber": "NaN", "list": [4],
                "nested": {"amount": 5}, "price": -9
            }
        """.trimIndent()

        assertEquals("price: -9", formatPriceComplaintBreakdown(raw))
    }

    @Test
    fun hidesMalformedAndNonObjectBreakdownsInFull() {
        val inputs = listOf(
            "",
            "{}",
            "null",
            "12",
            """[{"price":12}]""",
            """{"price":12""",
            """{"price":12} trailing""",
            """{"price":12,}""",
            """{price:12}""",
            """{"price":0x10}""",
        )

        inputs.forEach { raw -> assertEquals(raw, "", formatPriceComplaintBreakdown(raw)) }
    }

    @Test
    fun keepsLegacyUnsignedRadixStringsAndSkipsInvalidOrOverflowingValues() {
        val overflow = "f".repeat(270)
        val raw = """
            {
                "hex": "0x10", "octal": "0O17", "binary": "0b1010",
                "missingDigits": "0x", "invalidDigit": "0b2", "nonAsciiDigit": "0o７",
                "negative": "-0x10", "positive": "+0b10", "zero": "0x00", "overflow": "0x$overflow"
            }
        """.trimIndent()

        assertEquals("hex: 0x10 · octal: 0O17 · binary: 0b1010", formatPriceComplaintBreakdown(raw))
    }

    @Test
    fun usesTheLastValueForRepeatedKeys() {
        val raw = """{"price":120,"pickup_fee":-20,"price":true,"pickup_fee":-25}"""

        assertEquals("pickup_fee: -25", formatPriceComplaintBreakdown(raw))
    }
}
