package com.yuldash.app.data

import java.security.MessageDigest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class RideSeriesIntentTest {
    private val draft = JSONObject()
        .put("from_city", "Уфа")
        .put("to_city", "Сибай")
        .put("price", 0)
        .put("depart_at", "ignored")
    private val early = "2030-11-01T05:00:00Z"
    private val late = "2030-11-03T05:00:00Z"
    private val baseKey = "cmd1_test-series-key"

    @Test
    fun offsetVariantsUseTheSameUtcKeyAndPwaFingerprint() {
        val intent = RideSeriesIntent.create(draft, listOf(late, "2030-11-01T10:00:55+05:00", early), baseKey)
        assertEquals(listOf(early, late), intent.dates.map { it.departureUtc })
        val expectedEnvelope = """{"body":{"depart_at":"2030-11-01T05:00:00Z","ride":{"from_city":"Уфа","price":0,"to_city":"Сибай"}},"scope":"ride.create","target_id":null}"""
        val expectedHash = MessageDigest.getInstance("SHA-256")
            .digest(expectedEnvelope.toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it) }
        val first = intent.dates.first()
        assertEquals("cmd1_test-series-key-203011010500", first.commandKey)
        assertEquals(expectedHash, first.payloadHash)
        assertFalse(intent.requestBody().getJSONObject("ride").has("depart_at"))
        assertEquals(0, intent.requestBody().getJSONObject("ride").getInt("price"))
    }

    @Test
    fun repeatOfOneDateStaysInTheOriginalSeries() {
        val intent = RideSeriesIntent.create(draft, listOf(early, late), baseKey)
        val date = intent.dates.last()
        val subset = intent.requestBody(listOf(date))
        assertEquals(1, subset.getJSONArray("departures").length())
        assertEquals(late, subset.getJSONArray("departures").getString(0))
        assertEquals(date, RideSeriesIntent.create(draft, listOf(late), baseKey).dates.single())
        assertThrows(IllegalArgumentException::class.java) {
            intent.requestBody(listOf(date.copy(commandKey = "some other series")))
        }
    }

    @Test
    fun boundsMatchThePublicationEndpoint() {
        assertThrows(IllegalArgumentException::class.java) {
            RideSeriesIntent.create(draft, List(11) { early }, baseKey)
        }
        assertThrows(IllegalArgumentException::class.java) {
            RideSeriesIntent.create(draft, listOf(early), "x".repeat(116))
        }
    }

    @Test
    fun replacementPreservesPublishedAndUnselectedRefusedDates() {
        val stored = mutableMapOf<String, String>()
        var now = 1000L
        var body: RideSeriesBody? = null
        val store = RideSeriesStore(
            read = stored::get,
            write = { account, value ->
                if (value != null) stored[account] = value else stored.remove(account)
                true
            },
            readBody = { Result.success(body) },
            writeBody = { value, created -> body = RideSeriesBody(value, created); true },
            eraseBody = { body = null; true },
            failedAccounts = mutableSetOf(),
            clock = { now },
        )
        val third = "2030-11-05T05:00:00Z"
        val initial = RideSeriesIntent.create(draft, listOf(early, late, third), baseKey)
        store.reserve("driver", initial)
        val (first, second, other) = initial.dates
        val published = RideSeriesResult(CommandIntent.State.Applied, rideId = 42)
        val refused = RideSeriesResult(CommandIntent.State.Rejected, code = "time_passed")
        val closed = RideSeriesResult(CommandIntent.State.Closed, code = "idempotency_closed_no_effect")
        store.settle("driver", baseKey, mapOf(first to published, second to refused, other to closed))
        assertThrows(RidePublicationIntent.Failure::class.java) {
            store.replaceRejected("driver", baseKey, setOf(late), listOf(early))
        }
        now += RideSeriesStore.RETRY_MS / 2
        val replacement = store.replaceRejected("driver", baseKey, setOf(late), listOf("2030-11-07T05:00:00Z"))
        assertEquals(now, body?.createdAt)
        assertTrue(replacement.mayRepeat(now + RideSeriesStore.RETRY_MS / 2))
        assertEquals(listOf(published, closed, RideSeriesResult()), replacement.rows.map { it.result })
        assertFalse(replacement.key == baseKey)
        assertEquals(replacement, store.current("driver"))
        assertEquals(null, store.current("other driver"))
        assertThrows(RidePublicationIntent.Failure::class.java) { store.release("driver", replacement.key) }
    }

    @Test fun leavingTheEditorKeepsTheSeriesBodyAndItsOriginalDeadline() {
        val files = mutableMapOf<String, String>()
        val store = RidePublicationDraftStore(files::get, { key, value ->
            if (value == null) files.remove(key) else files[key] = value
            true
        }, clock = { 1000L })
        val owner = RidePublicationDraftStore.Owner("https://test.invalid", 42, "test-login")
        store.saveEditor(owner, RidePublicationDraftStore.Editor(draft.toString(), null))
        files[RidePublicationDraftStore.ATTEMPT_KEY] = "prepared-once"
        store.saveSeries(owner, "driver", draft.toString(), 900L)

        store.discardEditor()

        assertEquals(null, store.editor(owner))
        assertTrue(files.getValue(RidePublicationDraftStore.ATTEMPT_KEY).startsWith(RidePublicationDraftStore.ERASED_PREFIX))
        assertEquals(RideSeriesBody(draft.toString(), 900L), store.series(owner, "driver"))
    }

    @Test fun bodyWriteFailureBeforeMutationKeepsTheConfirmedOldSeries() {
        verifyFailedReplacement(bodyFailures = listOf(WriteFailure.BeforeChange, WriteFailure.BeforeChange))
    }

    @Test fun bodyWriteFailureAfterMemoryMutationRestoresThePriorExpiry() {
        verifyFailedReplacement(bodyFailures = listOf(WriteFailure.AfterMemoryChange))
    }

    @Test fun metadataWriteFailureBeforeMutationRestoresTheBody() {
        verifyFailedReplacement(metadataFailures = listOf(WriteFailure.BeforeChange))
    }

    @Test fun metadataWriteFailureAfterMemoryMutationRestoresBothSnapshots() {
        verifyFailedReplacement(metadataFailures = listOf(WriteFailure.AfterMemoryChange))
    }

    @Test fun failedRollbackDoesNotExposeAnUnconfirmedReplacement() {
        verifyFailedReplacement(
            bodyFailures = listOf(WriteFailure.None, WriteFailure.BeforeChange),
            metadataFailures = listOf(WriteFailure.AfterMemoryChange, WriteFailure.BeforeChange),
            rollbackConfirmed = false,
        )
    }

    @Test fun failedRollbackThatChangesMemoryStillBlocksTheLiveSession() {
        verifyFailedReplacement(
            bodyFailures = listOf(WriteFailure.None, WriteFailure.AfterMemoryChange),
            metadataFailures = listOf(WriteFailure.AfterMemoryChange, WriteFailure.AfterMemoryChange),
            rollbackConfirmed = false,
        )
    }

    private enum class WriteFailure { None, BeforeChange, AfterMemoryChange }

    private class TestPreferences<T> {
        var memory: T? = null
            private set
        var disk: T? = null
            private set
        val failures = ArrayDeque<WriteFailure>()

        fun write(value: T?): Boolean {
            val failure = failures.removeFirstOrNull()
            if (failure == WriteFailure.BeforeChange) return false
            memory = value
            if (failure == WriteFailure.AfterMemoryChange) return false
            disk = value
            return true
        }

        fun restart() { memory = disk }
    }

    private fun verifyFailedReplacement(
        bodyFailures: List<WriteFailure> = emptyList(),
        metadataFailures: List<WriteFailure> = emptyList(),
        rollbackConfirmed: Boolean = true,
    ) {
        val body = TestPreferences<RideSeriesBody>()
        val metadata = TestPreferences<String>()
        var now = 1000L
        var erased = 0
        fun open() = RideSeriesStore(
            read = { metadata.memory },
            write = { _, value -> metadata.write(value) },
            readBody = { Result.success(body.memory) },
            writeBody = { value, created -> body.write(RideSeriesBody(value, created)) },
            eraseBody = { erased++; body.write(null) },
            failedAccounts = mutableSetOf(),
            clock = { now },
        )
        val store = open()
        val initial = RideSeriesIntent.create(draft, listOf(early, late), baseKey)
        store.reserve("driver", initial)
        val existing = store.settle("driver", baseKey, mapOf(
            initial.dates.first() to RideSeriesResult(CommandIntent.State.Applied, rideId = 42),
            initial.dates.last() to RideSeriesResult(CommandIntent.State.Rejected),
        ))
        val bodyBefore = body.disk
        val metadataBefore = metadata.disk
        now += 1000
        body.failures.addAll(bodyFailures)
        metadata.failures.addAll(metadataFailures)

        assertThrows(RidePublicationIntent.Failure::class.java) {
            store.replaceRejected("driver", baseKey, setOf(late), listOf("2030-11-07T05:00:00Z"))
        }
        assertEquals(0, erased)
        if (rollbackConfirmed) {
            assertEquals(bodyBefore, body.disk)
            assertEquals(metadataBefore, metadata.disk)
            assertEquals(existing, store.current("driver"))
        } else {
            assertThrows(RidePublicationIntent.Failure::class.java) { store.current("driver") }
        }

        body.restart()
        metadata.restart()
        val restarted = checkNotNull(open().current("driver"))
        assertEquals(existing.key, restarted.key)
        assertEquals(existing.createdAt, restarted.createdAt)
        assertEquals(existing.rows, restarted.rows)
        assertFalse(restarted.mayRepeat(now))
        assertEquals(if (rollbackConfirmed) existing.rideBody else null, restarted.rideBody)
    }

}
