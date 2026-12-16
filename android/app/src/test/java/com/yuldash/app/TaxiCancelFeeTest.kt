package com.yuldash.app

import com.yuldash.app.data.TaxiCancelFeeParts
import com.yuldash.app.data.toInstantOrderDto
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

class TaxiCancelFeeTest {
    private fun payload() = JSONObject(
        """{"id":1,"status":"arriving","cancel_fee_now_kop":9450,"cancel_fee_kop":0,
            "cancel_fee_parts":{"base_kop":7000,"pickup_kop":1050,"waiting_kop":1400,"total_kop":9450}}"""
    )

    @Test fun copiedOrderReevaluatesTheDestinationBeforeAllowingEarlyFinish() {
        val idle = payload().toInstantOrderDto()
        assertEquals("", idle.destinationDeclineAskedAt())
        val partial = idle.copy(pendingToText = "Новый адрес")
        assertEquals(true, partial.hasPendingDestination)
        assertNull(partial.destinationDeclineAskedAt())
        assertNull(partial.copy(pendingAskedAt = " ").destinationDeclineAskedAt())
        val offered = partial.copy(pendingAskedAt = "offer-version")
        assertEquals("offer-version", offered.destinationDeclineAskedAt())
        val cleared = offered.copy(pendingToText = "", pendingAskedAt = null)
        assertFalse(cleared.hasPendingDestination)
        assertEquals("", cleared.destinationDeclineAskedAt())
        assertNull(payload().put("pending_destination", JSONObject()).toInstantOrderDto().destinationDeclineAskedAt())
    }

    @Test fun liveAndRecordedAmountsAreSeparate() {
        val json = payload()
        val parts = TaxiCancelFeeParts(7000, 1050, 1400, 9450)
        assertEquals(parts, json.toInstantOrderDto().cancelFeeParts)
        json.put("status", "cancelled")
        assertNull(json.toInstantOrderDto().cancelFeeParts)
        json.put("cancel_fee_kop", 9450).put("cancel_fee_now_kop", 0)
        assertEquals(parts, json.toInstantOrderDto().cancelFeeParts)
    }

    @Test fun malformedOrInconsistentPartsKeepOnlyTheTotal() {
        for (bad in listOf(-1, 1050.5, "1050", JSONObject.NULL, 1051, 4294968346L)) {
            val json = payload()
            json.getJSONObject("cancel_fee_parts").put("pickup_kop", bad)
            val order = json.toInstantOrderDto()
            assertNull(order.cancelFeeParts)
            assertEquals(9450, order.cancelFeeNowKop)
        }
        val json = payload()
        json.getJSONObject("cancel_fee_parts").put("total_kop", 9451)
        assertNull(json.toInstantOrderDto().cancelFeeParts)
        json.remove("cancel_fee_parts")
        assertNull(json.toInstantOrderDto().cancelFeeParts)
        assertFalse(TaxiCancelFeeParts(Int.MAX_VALUE, Int.MAX_VALUE, 12, 10).matches(10))
    }
}
