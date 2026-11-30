package com.yuldash.app

import android.app.Application
import android.app.Notification
import android.app.NotificationManager
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/** Uses the actual notification builders without starting GPS, polling or other network work. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class BackgroundNotificationIsolationTest {
    private val context: Context = ApplicationProvider.getApplicationContext()
    private val manager get() = context.getSystemService(NotificationManager::class.java)

    @Before fun prepare() {
        ApiClient.testBaseUrl = "http://localhost:1"
        ApiClient.init(context)
        ApiClient.saveToken("header.eyJzdWIiOiIyIn0.signature")
        AppPrefs.setNotifications(context, true)
        AppPrefs.setSounds(context, true)
        manager.cancelAll()
    }

    @After fun cleanup() {
        ApiClient::class.java.getDeclaredMethod("clearLocalSession").apply { isAccessible = true }.invoke(ApiClient)
        ApiClient.resetForTest()
        manager.cancelAll()
    }

    @Test fun offerAndClosedLineCannotReplaceOrCancelAnActiveDeliveryBadge() {
        val courier = Robolectric.buildService(CourierLocationService::class.java).create()
        val line = Robolectric.buildService(TaxiLineService::class.java).create()
        try {
            val delivery = CourierLocationService::class.java
                .getDeclaredMethod("buildNotification", Int::class.javaPrimitiveType).apply { isAccessible = true }
                .invoke(courier.get(), 1) as Notification
            val deliveryId = CourierLocationService::class.java.getDeclaredField("NOTIF_ID")
                .apply { isAccessible = true }.getInt(null)
            manager.notify(deliveryId, delivery)
            showOffer(42)
            assertEquals("The incoming order must not replace the active delivery badge", 2,
                shadowOf(manager).allNotifications.size)

            // Create the line's channel without starting its foreground work.
            TaxiLineService::class.java.getDeclaredMethod("buildNotification").apply { isAccessible = true }
                .invoke(line.get())
            TaxiLineService::class.java.getDeclaredMethod("tellLineClosed", String::class.java).apply { isAccessible = true }
                .invoke(line.get(), "Synthetic line closure")
            assertEquals("A line-closure explanation must coexist with the offer and delivery", 3,
                shadowOf(manager).allNotifications.size)

            TaxiOfferNotifier.cancel(context)
            val remaining = shadowOf(manager).allNotifications
            assertEquals("Canceling only the taxi offer must leave both other notifications", 2, remaining.size)
            assertTrue(remaining.any { it.channelId == delivery.channelId })
            assertTrue(remaining.any { it.extras.getCharSequence(Notification.EXTRA_TEXT)?.toString() == "Synthetic line closure" })
        } finally {
            courier.destroy()
            line.destroy()
        }
    }

    @Test fun replacingAnOfferStillLeavesExactlyOneOffer() {
        showOffer(42)
        showOffer(43)
        assertEquals(1, shadowOf(manager).allNotifications.size)
        TaxiOfferNotifier.cancel(context)
        assertTrue(shadowOf(manager).allNotifications.isEmpty())
    }

    private fun showOffer(id: Int) {
        TaxiOfferNotifier.show(context, id, "Synthetic pickup", "Synthetic dropoff", 300, AppLanguage.Ru)
    }
}
