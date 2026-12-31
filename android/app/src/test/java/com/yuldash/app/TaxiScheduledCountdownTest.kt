package com.yuldash.app

import com.yuldash.app.data.ApiException
import com.yuldash.app.data.ScheduledOrdersDto
import com.yuldash.app.data.toInstantOrderDto
import com.yuldash.app.data.toScheduledActionResult
import org.json.JSONObject
import java.time.Instant
import java.util.TimeZone
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class TaxiScheduledCountdownTest {
    private val now = Instant.parse("2026-12-14T12:00:00Z").toEpochMilli()

    @Test
    fun scheduledActionsRejectAnotherPassengerOrOrderButAllowOlderResponses() {
        val row = JSONObject("""{"id":29,"role":"passenger","status":"expired","cancel_reason":"scheduled_pickup_timeout"}""")
        assertEquals(true, row.toScheduledActionResult(29, 11).isScheduledTimeout)
        row.put("passenger_id", 11)
        assertEquals(11, row.toScheduledActionResult(29, 11).passengerId)
        fun rejected(id: Int, owner: Int?) = runCatching { row.toScheduledActionResult(id, owner) }
            .exceptionOrNull() is IllegalArgumentException
        assertEquals(true, rejected(29, 12))
        assertEquals(true, rejected(29, null))
        assertEquals(true, rejected(30, 11))
        row.put("role", "driver")
        assertEquals(true, rejected(29, 11))
    }

    @Test
    fun serverDeadlineOnlyRequestsRefreshUntilClosureIsConfirmed() {
        val row = JSONObject("""{"id":29,"role":"passenger","status":"scheduled","scheduled_at":"2026-12-14T11:50:00"}""")
        assertNull(row.toInstantOrderDto().scheduledPickupDeadline)
        val order = row.put("scheduled_pickup_deadline", "2026-12-14T12:00:00").toInstantOrderDto()
        assertEquals(false, order.needsDeadlineCheck(now - 1))
        assertEquals(true, order.needsDeadlineCheck(now))
        val pending = ScheduledOrdersDto(listOf(order), emptyList())
        assertEquals(1L, pending.nextScheduleTick(now - 1))
        assertEquals(30_000L, pending.nextScheduleTick(now))
        assertEquals(false, order.isScheduledTimeout)
        assertEquals(false, order.copy(status = "expired").isScheduledTimeout)
        assertEquals(false, order.copy(cancelReason = "scheduled_pickup_timeout").isScheduledTimeout)
    }

    @Test
    fun coldOpenShowsOnlyOwnClosedPreordersEvenWithMissingOrStaleHistory() {
        val closed = JSONObject("""{"id":29,"role":"passenger","passenger_id":11,"status":"expired",
            "scheduled_at":"2026-12-14T11:50:00","cancel_reason":"scheduled_pickup_timeout"}""").toInstantOrderDto()
        val loaded = ScheduledOrdersDto(emptyList(), emptyList(), listOf(
            closed, closed.copy(id = 30, passengerId = 12), closed.copy(id = 31, role = "driver"),
            closed.copy(id = 32, scheduledAt = null), closed.copy(id = 33, cancelReason = "stuck_timeout"),
        ))
        assertEquals(listOf(closed), mergeScheduledOrders(loaded, null, emptyList(), ownerId = 11).activated)
        val old = closed.copy(status = "searching", cancelReason = "")
        val result = mergeScheduledOrders(loaded, listOf(old), listOf(old), ownerId = 11, recentIsFresh = false)
        assertEquals(listOf(closed), result.activated)
        val pending = ScheduledOrdersDto(listOf(old.copy(status = "scheduled")), listOf(old))
        assertEquals(result, pending.withScheduledTimeout(closed))
    }

    @Test
    fun positiveTimeRoundsUpWithoutCallingTheOrderDueEarly() {
        assertEquals(1L, scheduledMinutesUntil("2026-12-14T12:00:00.001Z", now))
        assertEquals(5L, scheduledMinutesUntil("2026-12-14T12:05:00Z", now))
        assertEquals(6L, scheduledMinutesUntil("2026-12-14T12:05:00.001Z", now))
    }

    @Test
    fun serverUtcWithoutOffsetDoesNotDependOnDeviceTimeZone() {
        val original = TimeZone.getDefault()
        try {
            for (zone in listOf("Asia/Yekaterinburg", "Europe/Moscow", "America/New_York", "UTC")) {
                TimeZone.setDefault(TimeZone.getTimeZone(zone))
                val apiTime = "2026-12-14T12:05:00"
                assertEquals(zone, 5L, scheduledMinutesUntil(apiTime, now))
                assertEquals(zone, 1L, scheduledMinutesUntil(apiTime, now + 299_999L))
                assertEquals(zone, 0L, scheduledMinutesUntil(apiTime, now + 300_000L))
                assertEquals(zone, 0L, scheduledMinutesUntil(apiTime, now + 300_001L))
                assertEquals(zone, 1L, scheduledMinutesUntil("${apiTime}.001000", now + 300_000L))
                assertEquals(zone, 5L, scheduledMinutesUntil("2026-12-14T17:05:00+05:00", now))
            }
        } finally {
            TimeZone.setDefault(original)
        }
    }

    @Test
    fun dueAndMissingTimeAreDifferent() {
        assertEquals(0L, scheduledMinutesUntil("2026-12-14T12:00:00Z", now))
        assertEquals(0L, scheduledMinutesUntil("2026-12-14T11:59:59Z", now))
        assertNull(scheduledMinutesUntil(null, now))
        assertNull(scheduledMinutesUntil("invalid", now))
    }

    @Test
    fun partialFailureKeepsActiveUnlessFreshListAlreadyHasThatId() {
        val active = JSONObject().put("id", 1).put("status", "searching").toInstantOrderDto()
        val previous = listOf(active)
        val empty = ScheduledOrdersDto(emptyList(), emptyList())
        assertEquals(previous, mergeScheduledOrders(empty, null, previous).activated)
        assertEquals(empty, mergeScheduledOrders(empty, emptyList(), previous))
        val pending = empty.copy(scheduled = listOf(active.copy(status = "scheduled")))
        assertEquals(pending, mergeScheduledOrders(pending, null, previous))
        val fresh = empty.copy(activated = listOf(active.copy(status = "accepted")))
        assertEquals(fresh, mergeScheduledOrders(fresh, null, previous))
    }

    @Test
    fun newerPassengerStageWinsOverStaleScheduledRow() {
        val pending = JSONObject("""{"id":29,"status":"scheduled","role":"passenger","scheduled_at":"2026-12-14T12:00:00Z"}""")
            .toInstantOrderDto()
        val other = pending.copy(id = 30)
        val loaded = ScheduledOrdersDto(listOf(pending, other), emptyList())
        for (phase in listOf("accepted", "offered")) {
            val active = pending.copy(status = phase)
            val refreshed = mergeScheduledOrders(loaded, listOf(active), emptyList())
            assertEquals(listOf(other), refreshed.scheduled)
            assertEquals(listOf(active), refreshed.activated)
            assertEquals(loaded, mergeScheduledOrders(loaded, listOf(active), emptyList(), recentIsFresh = false))
            val owned = listOf(active.copy(passengerId = 9))
            assertEquals(owned, mergeScheduledOrders(loaded, owned, emptyList(), ownerId = 9).activated)
            assertEquals(loaded, mergeScheduledOrders(loaded, owned, emptyList(), ownerId = 10))
        }
        for (invalid in listOf(pending.copy(status = "accepted", role = "driver"),
            pending.copy(status = "accepted", passengerId = 11),
            pending.copy(status = "accepted", scheduledAt = null),
            pending.copy(status = "unknown"))) {
            assertEquals(loaded, mergeScheduledOrders(loaded, listOf(invalid), emptyList()))
        }
    }

    @Test
    fun visibleScheduleOutcomeSurvivesTheNextRefresh() {
        val outcome = JSONObject("""{"id":29,"status":"expired","role":"passenger","scheduled_at":"2026-12-14T12:00:00Z"}""")
            .toInstantOrderDto()
        val received = ScheduledOrdersDto(emptyList(), listOf(outcome))
        val empty = ScheduledOrdersDto(emptyList(), emptyList())

        assertEquals(received, mergeScheduledOrders(received, emptyList(), emptyList()))
        assertEquals(received, mergeScheduledOrders(empty, emptyList(), received.activated))
        assertEquals(empty, mergeScheduledOrders(empty, emptyList(), emptyList()))
    }

    @Test
    fun unavailableReturnDoesNotImmediatelyRetrySearchViaList() {
        val code = "scheduled_return_unavailable"
        assertEquals(false, shouldRefreshAfterActivationFailure(ApiException(409, "", code)))
        assertEquals(true, shouldRefreshAfterActivationFailure(ApiException(409, "", "other")))
        assertEquals(true, shouldRefreshAfterActivationFailure(ApiException(503, "", code)))
    }
}
