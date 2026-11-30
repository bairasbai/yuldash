package com.yuldash.app

import android.app.Application
import android.app.NotificationManager
import android.content.Context
import android.content.ContextWrapper
import android.content.SharedPreferences
import androidx.test.core.app.ApplicationProvider
import com.google.firebase.messaging.RemoteMessage
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.FcmService
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.ParameterizedRobolectricTestRunner
import org.robolectric.Robolectric
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers

/** Exercises the actual FCM entry point with a session change during notification construction. */
@RunWith(ParameterizedRobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class PushPublicationSessionTest(private val type: String) {
    private val context: Context = ApplicationProvider.getApplicationContext()
    private val manager get() = context.getSystemService(NotificationManager::class.java)

    @Before fun prepare() {
        ApiClient.testBaseUrl = "http://localhost:1"
        ApiClient.init(context)
        ApiClient.saveToken(token(2))
        AppPrefs.setNotifications(context, true)
        AppPrefs.setSounds(context, true)
        manager.cancelAll()
    }

    @After fun cleanup() {
        clearSession()
        ApiClient.resetForTest()
        manager.cancelAll()
    }

    @Test fun accountChangeDuringConstructionCannotPublishTheOldPush() {
        receive { clearSession(); ApiClient.saveToken(token(3)) }
        assertTrue("Old recipient's private text must not enter the new account's notification shade",
            shadowOf(manager).allNotifications.isEmpty())
    }

    @Test fun logoutDuringConstructionCannotRecreateTheRemovedNotification() {
        receive { clearSession() }
        assertTrue("A late notify must not undo logout's cancelAll", shadowOf(manager).allNotifications.isEmpty())
    }

    @Test fun signingInAgainAsTheSameUserStillInvalidatesTheOldPublication() {
        receive { clearSession(); ApiClient.saveToken(token(2)) }
        assertTrue("Recipient ID alone must not authorize an old session's publication",
            shadowOf(manager).allNotifications.isEmpty())
    }

    @Test fun unchangedSessionStillPublishesItsNotification() {
        receive { }
        assertEquals(1, shadowOf(manager).allNotifications.size)
    }

    @Test fun finishingOldPushCannotRewriteTheNewAccountsPendingIntent() {
        receive {
            clearSession()
            ApiClient.saveToken(token(3))
            val fresh = Robolectric.buildService(FcmService::class.java).create()
            try { fresh.get().onMessageReceived(message(3)) } finally { fresh.destroy() }
        }
        val current = shadowOf(manager).allNotifications.single()
        val destination = shadowOf(current.contentIntent).savedIntent
        assertEquals("The old builder must not overwrite the new account's navigation extras", "3",
            destination.getStringExtra("recipient_user_id"))
    }

    private fun receive(changeSession: () -> Unit) {
        val controller = Robolectric.buildService(FcmService::class.java).create()
        val service = controller.get()
        var changed = false
        var notificationChecks = 0
        val wrapped = object : ContextWrapper(service.baseContext) {
            override fun getSharedPreferences(name: String, mode: Int): SharedPreferences {
                val actual = super.getSharedPreferences(name, mode)
                return object : SharedPreferences by actual {
                    override fun getBoolean(key: String?, defValue: Boolean): Boolean {
                        if (key == "notifications") notificationChecks++
                        // Pause after FCM's recipient check, before PendingIntent creation.
                        // Offers recheck notifications in the shared notifier; ordinary pushes
                        // read sounds first. Both hooks also precede the final notify call.
                        val publicationBoundary = if (type == "instant_offer") {
                            key == "notifications" && notificationChecks == 2
                        } else key == "sounds"
                        if (publicationBoundary && !changed) {
                            changed = true
                            changeSession()
                        }
                        return actual.getBoolean(key, defValue)
                    }
                }
            }
        }
        ReflectionHelpers.setField(service, "mBase", wrapped)
        try {
            service.onMessageReceived(message(2))
            assertTrue("The test must reach the boundary after the recipient check", changed)
        } finally {
            controller.destroy()
        }
    }

    private fun message(recipient: Int) = RemoteMessage.Builder("local-test")
        .addData("recipient_user_id", recipient.toString())
        .addData("type", type).addData("id", "42").addData("order_id", "42")
        .addData("private", "1")
        .addData("title", "Synthetic private title")
        .addData("body", "Synthetic private message")
        .build()

    private fun clearSession() {
        ApiClient::class.java.getDeclaredMethod("clearLocalSession").apply { isAccessible = true }.invoke(ApiClient)
    }

    private fun token(user: Int) = "header." + java.util.Base64.getUrlEncoder().withoutPadding()
        .encodeToString("{\"sub\":\"$user\"}".toByteArray()) + ".signature"

    companion object {
        @JvmStatic
        @ParameterizedRobolectricTestRunner.Parameters(name = "{0}")
        fun channels(): Collection<Array<Any>> = listOf("chat", "debt", "instant_offer").map { arrayOf<Any>(it) }
    }
}
