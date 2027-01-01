package com.yuldash.app.data

import androidx.test.core.app.ApplicationProvider
import android.content.Context
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class TaxiDraftStoreTest {
    private val route = TaxiRouteDraft(
        TaxiStop(52.1, 58.2, "А"), TaxiStop(52.6, 58.3, "Б"),
        listOf(TaxiStop(52.2, 58.1, "В"), TaxiStop(52.3, 58.2, "Г")),
        "comfort", "child_seat", true, true, 90, 1700000000000L,
    )

    @Before fun start() {
        ApiClient.resetForTest()
        ApiClient.init(ApplicationProvider.getApplicationContext<Context>())
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
    }

    @After fun end() = ApiClient.resetForTest()

    @Test fun decodeRequiresSameOwnerAndAgeLessThanOneDay() {
        val raw = route.encode("account1", 1000)
        assertEquals(route, TaxiRouteDraft.decode(raw, "account1", 1000 + TAXI_DRAFT_TTL - 1))
        assertNull(TaxiRouteDraft.decode(raw, "account1", 1000 + TAXI_DRAFT_TTL))
        assertNull(TaxiRouteDraft.decode(raw, "account1", 999))
        assertNull(TaxiRouteDraft.decode(raw, "account2", 1000))
        assertNull(TaxiRouteDraft.decode("{}", "account1", 1000))
        assertNull(TaxiRouteDraft.decode(route.copy(stops = route.stops + route.stops).encode("account1", 1000), "account1", 1000))
    }

    @Test fun reopenAndClearCannotReviveSubmittedRoute() {
        val generation = ApiClient.queueSessionGeneration()
        fun open() = checkNotNull(ApiClient.taxiDraft(generation))
        val old = open()
        assertNull(old.initial)
        assertTrue(old.save(route))
        assertEquals(route, open().initial)
        old.save(null)
        assertNull(open().initial)
        old.save(route)
        open().discard()
        assertFalse(old.save(route.copy(category = "standard")))
        assertNull(open().initial)
        assertNotEquals(old.revision, open().revision)
    }

    @Test fun ordinaryEntrySkipsOnlyTheDraftWithAnUnconfirmedScheduledOrder() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val generation = ApiClient.queueSessionGeneration()
        fun open() = checkNotNull(ApiClient.taxiDraft(generation))
        val replacement = route.copy(breakdownSourceId = 71)
        assertTrue(open().save(replacement))
        assertTrue(TaxiOrderAttempt.setBreakdownSchedulePending(context, generation, 72, true))
        assertEquals(replacement, open().ordinaryInitial(context))

        assertTrue(TaxiOrderAttempt.setBreakdownSchedulePending(context, generation, 71, true))
        val reopened = open()
        assertEquals(replacement, reopened.initial)
        assertNull(reopened.ordinaryInitial(context))
        assertTrue(TaxiOrderAttempt.breakdownSchedulePending(context, generation, 71))

        assertTrue(reopened.save(route))
        assertEquals(route, open().ordinaryInitial(context))
    }

    @Test fun nextLoginDoesNotInheritEvenForSameUser() {
        val old = checkNotNull(ApiClient.taxiDraft(ApiClient.queueSessionGeneration()))
        old.save(route)
        ApiClient.saveToken("header.eyJzdWIiOiIxMSJ9.signature")
        assertFalse(old.save(route))
        assertNull(checkNotNull(ApiClient.taxiDraft(ApiClient.queueSessionGeneration())).initial)
    }
}
