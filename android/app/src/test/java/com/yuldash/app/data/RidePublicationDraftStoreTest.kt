package com.yuldash.app.data

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class RidePublicationDraftStoreTest {
    private val files = mutableMapOf<String, String>()
    private val committed = mutableMapOf<String, String>()
    private var now = 1_000_000L
    private var canErase = true
    private val owner = RidePublicationDraftStore.Owner("http://example.test", 7, "original-login")
    private val form = RidePublicationDraftStore.Editor("""{"from":"Сибай","to":"Акъяр"}""", null)

    private fun open() = RidePublicationDraftStore(
        read = files::get,
        write = { key, value ->
            val text = checkNotNull(value)
            files[key] = text
            val saved = canErase || !text.startsWith(RidePublicationDraftStore.ERASED_PREFIX)
            if (saved) committed[key] = text
            saved
        },
        clock = { now },
    )

    @Test fun coldRestoreIsBoundToLoginAccountAndBase() {
        val otherOwners = listOf(owner.copy(userId = 8), owner.copy(base = "http://other.test"), owner.copy(loginScope = "new"))
        for (other in otherOwners) {
            open().saveEditor(owner, form)
            assertEquals(form, open().editor(owner))
            assertNull(open().editor(other))
            assertTrue(files.values.all { it.startsWith(RidePublicationDraftStore.ERASED_PREFIX) })
        }
    }

    @Test fun editsDoNotExtendFirstDayAndClockRollbackDoesNotExposeDraft() {
        val created = now
        open().saveEditor(owner, form)
        now += 22 * 60 * 60 * 1000L
        val edited = form.copy(prefill = "02.01.2030, 10:00")
        open().saveEditor(owner, edited)
        now = created + 24 * 60 * 60 * 1000L - 1
        assertEquals(edited, open().editor(owner))
        now++
        assertNull(open().editor(owner))
        open().saveEditor(owner, form)
        now--
        assertNull(open().editor(owner))
        assertTrue(files.values.all { it.startsWith(RidePublicationDraftStore.ERASED_PREFIX) })
    }

    @Test fun successOnlyClearsMatchingEditorAndExplicitCancelClearsCurrentEditor() {
        val edited = RidePublicationDraftStore.Editor("""{"from":"Сибай","to":"Баймак"}""", null)
        open().saveEditor(owner, edited)
        assertFalse(open().clearEditor(owner, expected = form))
        assertEquals(edited, open().editor(owner))
        assertTrue(open().clearEditor(owner))
        assertNull(open().editor(owner))
    }

    @Test fun resultClearsTheSameDraftEvenWhenItsLastEditHasNotReachedDisk() {
        open().saveEditor(owner, form)
        val edited = form.copy(form = """{"from":"Сибай","to":"Баймак"}""")
        assertTrue(open().clearEditor(owner, expected = edited))
        assertNull(open().editor(owner))
    }

    @Test fun preparedBodyRetainsExactKeyAndHashAcrossStoreInstances() {
        val snapshot = CommandFingerprint.create(RidePublicationOutcome.SCOPE, null,
            JSONObject().put("from_city", "Сибай").put("depart_at", "2030-01-02T10:00:00+05:00"))
        val body = checkNotNull(snapshot.wireBody)
        val slot = RidePublicationIntent.Slot("cmd1_11111111-1111-1111-1111-111111111111", snapshot.payloadHash,
            now, CommandIntent.State.Unknown, RidePublicationIntent.Draft("b".repeat(64), "2030-01-02T10:00:00+05:00", "ru"))
        open().saveEditor(owner, form)
        open().saveAttempt(owner, slot, body)
        assertEquals(body, open().attempt(owner, slot))
        assertNull(open().attempt(owner, slot.copy(key = "other")))
        assertThrows(IllegalArgumentException::class.java) { open().saveAttempt(owner, slot, """{"from_city":"Баймак"}""") }
        open().clearAttempt(owner, slot.key)
        assertNull(open().attempt(owner, slot))
        assertEquals(form, open().editor(owner))
    }

    @Test fun failedEraseAfterChangingMemoryStillNeedsDurableRetry() {
        open().saveEditor(owner, form)
        fun reopened() = RidePublicationDraftStore(committed::get, { _, _ -> error("Unexpected disk write") }, { now })
        canErase = false
        assertThrows(IllegalStateException::class.java) { open().discard() }
        assertNull(open().editor(owner))
        assertEquals(form, reopened().editor(owner))
        val failedMarker = files[RidePublicationDraftStore.EDITOR_KEY]
        canErase = true
        open().discard()
        assertFalse(failedMarker == committed[RidePublicationDraftStore.EDITOR_KEY])
        assertNull(reopened().editor(owner))
    }

    @Test fun legacySeriesMigratesBodyAndKeepsTheAppliedAndPendingDates() {
        val intent = legacySeries()
        val saved = series().current("driver")!!
        assertEquals(intent.rideBody, saved.rideBody)
        assertEquals(intent.rideBody, open().series(owner, "driver")?.body)
        assertNull(open().series(owner, "same-number-new-account"))
        assertEquals(42, saved.rows.first().result.rideId)
        assertEquals(intent.dates.last(), saved.pending.single().date)
        assertFalse(JSONObject(files.getValue("driver")).has("ride"))
        assertEquals(saved, series().current("driver"))
    }

    @Test fun legacySeriesWithUnavailableEncryptionRetainsReceiptChecksWithoutPlaintext() {
        val intent = legacySeries()
        val store = series(encrypted = false)
        val saved = store.current("driver")!!
        assertNull(saved.rideBody)
        assertNull(open().series(owner, "driver"))
        assertFalse(JSONObject(files.getValue("driver")).has("ride"))
        val checked = series().settle("driver", saved.key, mapOf(intent.dates.last() to
            RideSeriesResult(CommandIntent.State.Applied, rideId = 43)))
        assertEquals(listOf(42, 43), checked.rows.map { it.result.rideId })
    }

    @Test fun expiredSeriesLosesBodyButCanStillReadBothCommandKeys() {
        val intent = legacySeries()
        series().current("driver")!!
        now += 24 * 60 * 60 * 1000L
        val saved = series().current("driver")!!
        assertNull(saved.rideBody)
        assertEquals(intent.dates, saved.rows.map { it.date })
        assertFalse(saved.mayRepeat(now))
    }

    @Test fun failingMetadataWriteLeavesNoSendableSeriesAfterRestart() {
        val original = RideSeriesIntent.create(JSONObject().put("from_city", "Сибай"), listOf("2030-01-02T10:00:00+05:00"))
        assertThrows(RidePublicationIntent.Failure::class.java) { series(metadataWritable = false).reserve("driver", original) }
        assertNull(series().current("driver"))
        assertEquals(original.rideBody, open().series(owner, "driver")?.body)
        val next = RideSeriesIntent.create(JSONObject().put("from_city", "Баймак"), listOf("2030-01-03T10:00:00+05:00"))
        assertEquals(next.baseKey, series().reserve("driver", next).key)
        assertEquals(next.rideBody, series().current("driver")?.rideBody)
    }

    private fun series(encrypted: Boolean = true, metadataWritable: Boolean = true) = RideSeriesStore(
        read = files::get,
        write = { key, value ->
            if (!metadataWritable) false else {
                if (value == null) files.remove(key) else files[key] = value
                true
            }
        },
        readBody = { Result.success(if (encrypted) open().series(owner, "driver") else null) },
        writeBody = { body, created -> if (encrypted) { open().saveSeries(owner, "driver", body, created); true } else false },
        eraseBody = { open().clearSeries(); true },
        failedAccounts = mutableSetOf(),
        clock = { now },
    )

    private fun legacySeries(): RideSeriesIntent {
        val intent = RideSeriesIntent.create(JSONObject().put("from_city", "Сибай").put("pickup", "Тестовая точка"),
            listOf("2030-01-02T10:00:00+05:00", "2030-01-03T10:00:00+05:00"))
        val rows = intent.dates.mapIndexed { index, date ->
            JSONObject().put("depart_at", date.departureUtc).put("command_key", date.commandKey)
                .put("hash", date.payloadHash).put("state", if (index == 0) "Applied" else "Unknown")
                .put("ride_id", if (index == 0) 42 else JSONObject.NULL).put("already", index == 0)
        }
        files["driver"] = JSONObject().put("key", intent.baseKey).put("created", now).put("ride", intent.rideBody)
            .put("dates", JSONArray(rows)).toString()
        return intent
    }

    @Test fun delayedSecureLogoutErasesBothEntriesBeforeSessionCanBeRestored() {
        val context = RuntimeEnvironment.getApplication()
        val plain = context.getSharedPreferences("draft_test_plain", Context.MODE_PRIVATE)
        val secure = context.getSharedPreferences("draft_test_secure", Context.MODE_PRIVATE)
        plain.edit().putString(AuthStorePolicy.STATE_KEY, "secure").commit()
        secure.edit().putString("token", "old").putString(RidePublicationDraftStore.EDITOR_KEY, "protected-form")
            .putString(RidePublicationDraftStore.ATTEMPT_KEY, "protected-command").commit()
        assertTrue(AuthStorePolicy.logout(plain, null, plain))
        assertTrue(secure.contains(RidePublicationDraftStore.EDITOR_KEY))
        AuthStorePolicy.resolve(plain, secure)
        assertFalse(secure.contains(RidePublicationDraftStore.EDITOR_KEY))
        assertFalse(secure.contains(RidePublicationDraftStore.ATTEMPT_KEY))
        assertFalse(secure.contains("token"))
        assertFalse(plain.contains(RidePublicationDraftStore.EDITOR_KEY))
    }
}
