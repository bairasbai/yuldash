package com.yuldash.app

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** Сторож утверждённого варианта B «Рәхмәт прежде всего». */
class RideshareCompletedGuardTest {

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
    fun `done trip opens dedicated option B before returning home`() {
        val active = source("BookingActiveTripScreen.kt")
        assertTrue(active.contains("if (bookingStatus == \"done\" && bookingId != null)"))
        assertTrue(active.contains("RideshareCompletedScreen("))
        assertTrue(active.contains("onClose = onTripEnd"))
        assertTrue(active.contains("bookingStatus = \"done\""))
    }

    @Test
    fun `option B keeps all post trip actions and honest payment wording`() {
        val screen = source("RideshareCompletedScreen.kt")
        val entry = source("TripReceiptParentDestinations.kt")
            .substringAfter("internal fun RideshareCompletedScreen(", "")
        val entireScreen = screen + entry
        assertTrue(entry.contains("ApiClient.rateBooking"))
        assertTrue(entry.contains("ApiClient.sayBookingThanks"))
        assertTrue(entry.contains("ApiClient.bookingLostItem"))
        assertTrue(entry.contains("RideshareCompletedSession("))
        assertTrue(entry.contains("onClose, onOpenReceipt, onSupport, loadReceipt, rateBooking, loadThanks, sendThanks,"))
        assertTrue(entry.contains("openLostItem, completedSession, isCurrentParent, isCurrentReceiptParent"))
        assertFalse(entireScreen.contains("PayOnlineCard("))
        assertTrue(screen.contains("onOpenReceipt"))
        assertTrue(screen.contains("Как договорились"))
        assertTrue(screen.contains("if (paid) appText(\"Оплата подтверждена\""))
        assertFalse(entireScreen.contains("Оплачено ·"))
    }

    @Test
    fun `receipt restores only own rating and counterparty`() {
        val receipt = source("data/TripReceipt.kt")
        assertTrue(source("data/ApiClient.kt").contains("OfflineTripSnapshotHooks.receipt(bookingId, expectedGeneration)"))
        assertTrue(source("data/OfflineTripSnapshotHooks.kt").contains("parseTripReceiptDto(it, startedElapsedMs)"))
        assertTrue(receipt.contains("counterpartyName = o.optString(\"counterparty_name\")"))
        assertTrue(receipt.contains("myStars = o.optInt(\"my_stars\")"))
        assertTrue(receipt.contains("myRatingTags = o.optString(\"my_rating_tags\")"))
    }
}
