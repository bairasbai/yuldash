package com.yuldash.app.data

import com.yuldash.app.Ride
import com.yuldash.app.roadwaySeatLimit
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test

class RoadwayPinAvailabilityTest {
    private val ride = Ride(
        id = "41", from = "Сибай", to = "Уфа", time = "", driver = "", car = "",
        price = 300, seats = 1, rating = 4.5, verified = true, boosted = false,
        waypoints = listOf("Баймак"), seatsByLeg = listOf(3, 1),
    )

    @Test fun serverSeatCountControlsTheLimitEvenWhenTheLocalRideIsStale() {
        for (available in listOf(0, 2, 4)) {
            val quote = parseRoadwayQuote(quoteBody().put("available_seats", available))
            assertEquals(available, roadwaySeatLimit(ride, quote))
        }
    }

    @Test fun oldQuoteWithoutSeatCountUsesTheLocalInterval() {
        val quote = parseRoadwayQuote(quoteBody())
        assertNull(quote.availableSeats)
        assertEquals(3, roadwaySeatLimit(ride, quote))
    }

    @Test fun malformedSeatCountDoesNotFallBackToLocalInventory() {
        for (invalid in listOf(-1, 1.5, "2", JSONObject.NULL, Int.MAX_VALUE.toLong() + 1)) {
            assertThrows(RuntimeException::class.java) {
                parseRoadwayQuote(quoteBody().put("available_seats", invalid))
            }
        }
    }

    private fun quoteBody(): JSONObject {
        fun point(id: String, name: String, kind: String) = JSONObject().put("id", id)
            .put("name_ru", name).put("name_ba", name).put("kind", kind).put("scheduled_at", "2030-04-10T12:00:00Z")
        val origin = point("start", "Сибай", "anchor")
        val middle = point("middle", "Баймак", "anchor")
        val pocket = point("pocket", "Проверенная остановка", "roadway_stop")
        return JSONObject().put("catalog_version", "pilot-v1").put("ride_terms_version", 9)
            .put("price_rub", 150).put("surcharge_rub", 0).put("extra_m", "1000")
            .put("pickup", pocket).put("dropoff", middle).put("capacity_from", origin).put("capacity_to", middle)
    }
}
