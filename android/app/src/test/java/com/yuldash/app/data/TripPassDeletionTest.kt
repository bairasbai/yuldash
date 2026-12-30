package com.yuldash.app.data

import android.app.Application
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class TripPassDeletionTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val authority = TripPassAuthorityFixture()
    @Before fun authorizeSession() { authority.start() }
    @After fun closeSession() { authority.close() }

    private fun pass(id: Int, code: String) = TripPass.fromJson(
        JSONObject().put("booking_id", id).put("boarding_code", code),
    )

    @Test fun revocationRetriesAfterRestartAndAllowsAStillAuthorizedSave() {
        val plain = MemoryDiskPreferences()
        val secure = MemoryDiskPreferences()
        TripPassStore.initStores(plain, secure)
        val active = authority.authorizePositive(pass(7, "current"))
        val other = authority.authorizePositive(pass(99, "another"))
        assertTrue(TripPassStore.save(context, active))
        assertTrue(TripPassStore.save(context, other))

        secure.failRemovalOf = "pass_7"
        TripPassStore.revokeStoredCopy(7)
        assertNotNull(TripPassAuthorityFixture.durable(secure, 7))
        assertTrue(TripPassDeletion.revocationPending(plain.restarted(), 7))
        assertFalse("An unfinished removal cannot race a new write", TripPassStore.save(context, active))

        val reopenedPlain = plain.restarted()
        val reopenedSecure = secure.restarted()
        TripPassStore.initStores(reopenedPlain, reopenedSecure)
        assertNull(TripPassAuthorityFixture.durable(reopenedSecure, 7))
        assertEquals(other, TripPassAuthorityFixture.durable(reopenedSecure, 99))
        assertFalse(TripPassDeletion.revocationPending(reopenedPlain, 7))
        assertFalse(TripPassDeletion.blocks(reopenedPlain, 7))
        assertTrue(TripPassStore.save(context, active))
        TripPassStore.initStores(reopenedPlain.restarted(), reopenedSecure.restarted())
        assertEquals(active, TripPassAuthorityFixture.durable(reopenedSecure, 7))
    }

    @Test fun failedInitialRevocationMarkerDoesNotPreventPhysicalDeletion() {
        val plain = MemoryDiskPreferences()
        val secure = MemoryDiskPreferences()
        TripPassStore.initStores(plain, secure)
        assertTrue(TripPassStore.save(context, authority.authorizePositive(pass(7, "revoked"))))
        val other = authority.authorizePositive(pass(99, "another"))
        assertTrue(TripPassStore.save(context, other))
        plain.failWriteOf = TripPassDeletion.REVOCATIONS

        TripPassStore.revokeStoredCopy(7)

        val restartedPlain = plain.restarted()
        val restartedSecure = secure.restarted()
        assertFalse(restartedPlain.contains("pass_7"))
        assertNull(TripPassAuthorityFixture.durable(restartedSecure, 7))
        assertEquals(other, TripPassAuthorityFixture.durable(restartedSecure, 99))
        assertFalse(TripPassDeletion.revocationPending(restartedPlain, 7))
    }

    @Test fun deletionWhileSecureIsUnavailableSurvivesItsReturn() {
        val plain = MemoryDiskPreferences()
        val secure = MemoryDiskPreferences()
        TripPassStore.initStores(plain, secure)
        assertTrue(TripPassStore.save(context, authority.authorizePositive(pass(7, "finished"))))
        assertTrue(TripPassStore.save(context, authority.authorizePositive(pass(99, "other-trip"))))

        TripPassStore.initStores(plain.restarted(), null)
        TripPassStore.remove(context, 7)

        TripPassStore.initStores(plain.restarted(), secure.restarted())
        assertNull("Deleted trip returned when encrypted storage became available", TripPassStore.load(context, 7))
        assertEquals("other-trip", TripPassStore.load(context, 99)?.boardingCode)
        assertEquals("other-trip", TripPassAuthorityFixture.durable(secure, 99)?.boardingCode)
    }

    @Test fun deletionDuringUnfinishedMigrationSurvivesDiskRestart() {
        val plain = MemoryDiskPreferences()
        val secure = MemoryDiskPreferences()
        assertTrue(secure.edit().putString("pass_99", pass(99, "other-trip").toJson().toString()).commit())
        authority.authorizePositive(pass(99, "other-trip"))
        TripPassStore.initStores(plain, null)
        assertTrue(TripPassStore.save(context, authority.authorizePositive(pass(7, "finished"))))
        plain.failRemovalOf = "pass_7"
        TripPassStore.initStores(plain, secure)
        assertTrue("Setup must reach a copied but not cleaned migration", secure.contains("pass_7"))
        assertTrue(plain.restarted().contains(OfflineMigration.JOURNAL))

        // Completion may mean a durable deletion request while physical cleanup is pending.
        TripPassStore.remove(context, 7)

        TripPassStore.initStores(plain.restarted(), secure.restarted())
        assertNull("Migration replay restored a trip deleted after its copy", TripPassStore.load(context, 7))
        assertEquals("other-trip", TripPassStore.load(context, 99)?.boardingCode)
        assertEquals("other-trip", TripPassAuthorityFixture.durable(secure, 99)?.boardingCode)
    }

    @Test fun lateSaveCannotRestoreDeletedTripButAnotherTripCanBeSaved() {
        val plain = MemoryDiskPreferences()
        val secure = MemoryDiskPreferences()
        TripPassStore.initStores(plain, secure)
        val staleResponse = pass(7, "late-response")
        assertTrue(TripPassStore.save(context, authority.authorizePositive(pass(7, "finished"))))
        assertTrue(TripPassStore.remove(context, 7))

        assertFalse("A delayed response must not recreate a completed trip", TripPassStore.save(context, staleResponse))
        assertTrue(TripPassStore.save(context, authority.authorizePositive(pass(99, "other-trip"))))

        TripPassStore.initStores(plain.restarted(), secure.restarted())
        assertNull(TripPassStore.load(context, 7))
        assertEquals("other-trip", TripPassStore.load(context, 99)?.boardingCode)
        assertEquals("other-trip", TripPassAuthorityFixture.durable(secure, 99)?.boardingCode)
    }
}
