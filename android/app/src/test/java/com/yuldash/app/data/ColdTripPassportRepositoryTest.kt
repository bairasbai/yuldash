package com.yuldash.app.data

import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class ColdTripPassportRepositoryTest {
    @get:Rule val temporary = TemporaryFolder()
    private fun fixture() = SnapshotCoreFixture(SnapshotCoreDisk(temporary.newFolder().toPath()))

    private data class Prepared(
        val permit: SnapshotAuthorityPermit,
        val detailsTicket: SnapshotTicket,
        val receipt: TripPassCommitReceipt,
        val pass: TripPass,
    )

    private fun pass(marker: String, code: String = ""): TripPass = TripPass.fromJson(JSONObject()
        .put("booking_id", 11).put("boarding_code", code).put("driver_name", "PRIVATE-$marker")
        .put("driver_phone", "+70000000000").put("meet_note", "PRIVATE-POINT-$marker"))

    private fun candidate(pass: TripPass): TripPassSecureCandidate {
        val raw = pass.toJson().toString()
        return TripPassSecureCandidate(pass.bookingId, raw, pass, snapshotHash(raw))
    }

    private fun prepare(
        f: SnapshotCoreFixture, marker: String, state: SnapshotState = SnapshotCoreFixture.ONBOARD,
    ): Prepared {
        val fingerprint = snapshotHash("current-private-projection:$marker")
        val details = f.gate.beginRead(11, SnapshotAuthorityKind.DETAILS)!!
        val base = requireNotNull(f.gate.acceptRead(f.proof(details), state,
            22, SnapshotCoreFixture.ROUTE, contactUnlocked = true, privateFingerprint = fingerprint))
        val confirmed = state.status == "confirmed"
        val permit = if (confirmed) {
            val code = f.gate.beginRead(11, SnapshotAuthorityKind.DETAILS)!!
            requireNotNull(f.gate.acceptPassengerCode(f.proof(code), base, fingerprint))
        } else base
        val pass = pass(marker, if (confirmed) "CODE-$marker" else "")
        return Prepared(permit, details.ticket,
            TripPassCommitReceipt(11, fingerprint, candidate(pass).payloadSha256), pass)
    }

    private suspend fun save(
        f: SnapshotCoreFixture, marker: String = "A", state: SnapshotState = SnapshotCoreFixture.ONBOARD,
    ): Prepared {
        val prepared = prepare(f, marker, state)
        assertEquals(SnapshotPersistence.COMMITTED, f.repo.beginColdSave(prepared.permit,
            state, 22, SnapshotCoreFixture.ROUTE,
            "blocked:" + snapshotHash("cold-save:$marker:${prepared.detailsTicket.sequence}")))
        assertEquals(SnapshotPersistence.COMMITTED, f.repo.observe(prepared.permit.ticket, 11,
            state, 22, SnapshotCoreFixture.ROUTE,
            permit = prepared.permit, coldSave = true))
        assertEquals(SnapshotPersistence.COMMITTED, f.repo.commitColdGrant(prepared.permit,
            prepared.detailsTicket, prepared.receipt, state, 22, SnapshotCoreFixture.ROUTE))
        return prepared
    }

    private suspend fun load(f: SnapshotCoreFixture, pass: TripPass): ColdTripPassport? {
        val restore = f.gate.beginColdRestore(f.owner, 11) ?: return null
        return f.repo.loadCold(f.owner, 11, candidate(pass), restore)
    }

    @Test fun newProcessRestoresOnlyColdPermitWithinSameDurableScope() = runBlocking {
        val f = fixture()
        val prepared = save(f)
        val cold = SnapshotCoreFixture(f.disk, f.owner)
        val restored = requireNotNull(load(cold, prepared.pass))
        assertEquals("", restored.pass.boardingCode)
        assertEquals(2, restored.grant.schema)
        assertEquals(restored.grant.detailsTicket, restored.grant.codeTicket)
        assertTrue(cold.gate.allowsCold(restored))
        assertFalse(cold.gate.allowsPrivate(cold.owner, 11, restored.grant.sourcePrivateFingerprint))
        assertFalse(cold.gate.allowsSnapshot(cold.owner, 11, restored.snapshot.state, 22, restored.snapshot.route))
        assertNull(cold.repo.load(cold.owner, 11))
        val raw = f.disk.read(f.owner.namespace)!!
        for (private in listOf("PRIVATE-A", "PRIVATE-POINT-A", "CODE-A", "driver_phone", "boarding_code", "meet_note")) {
            assertFalse(private, raw.contains(private))
        }
        val nextGeneration = SnapshotCoreFixture(f.disk, f.owner.copy(generation = 2))
        assertNotNull(load(nextGeneration, prepared.pass))
    }

    private fun storeLegacyOnboard(f: SnapshotCoreFixture, current: ColdTripPassport): TripPassSecureCandidate {
        val old = candidate(current.pass.copy(boardingCode = "CODE-USED"))
        val document = JSONObject(f.disk.read(f.owner.namespace)!!)
        val grant = document.getJSONObject("records").getJSONObject("11").getJSONObject("cold_grant")
        grant.put("schema", 1).put("trippass_sha256", old.payloadSha256)
        grant.getJSONObject("details_ticket").put("sequence", current.grant.codeTicket.sequence - 1)
        assertTrue(f.disk.write(f.owner.namespace, document.toString()))
        return old
    }

    @Test fun legacyOnboardRestoreRemovesUsedCodeWithoutExtendingPassport() = runBlocking {
        val f = fixture()
        requireNotNull(f.gate.ticket())
        val prepared = save(f)
        val current = requireNotNull(load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
        val old = storeLegacyOnboard(f, current)
        val clean = candidate(current.pass)
        val cold = SnapshotCoreFixture(f.disk, f.owner).apply { now = SnapshotClock(3, 2000, 2000, 2000) }
        val restore = requireNotNull(cold.gate.beginColdRestore(cold.owner, 11))
        var scrubCalls = 0

        val migrated = requireNotNull(cold.repo.loadCold(cold.owner, 11, old, restore) { used ->
            assertEquals(old, used)
            scrubCalls++
            clean
        })

        assertEquals(1, scrubCalls)
        assertEquals(current.pass, migrated.pass)
        assertEquals(current.snapshot, migrated.snapshot)
        assertEquals(current.remaining(cold.now), migrated.remaining(cold.now))
        assertEquals(current.grant.copy(
            schema = 1,
            detailsTicket = current.grant.detailsTicket.copy(sequence = current.grant.codeTicket.sequence - 1),
        ), migrated.grant)
        val reopened = SnapshotCoreFixture(f.disk, f.owner).apply { now = cold.now }
        assertEquals(migrated, load(reopened, clean.pass))
        val replay = SnapshotCoreFixture(f.disk, f.owner).apply { now = cold.now }
        val replayRestore = requireNotNull(replay.gate.beginColdRestore(replay.owner, 11))
        assertNull(replay.repo.loadCold(replay.owner, 11, old, replayRestore) {
            fail("The stale candidate must never reach the scrub callback")
            null
        })
    }

    @Test fun legacyOnboardRestoreFailsClosedWhenUsedCodeCannotBeRemoved() = runBlocking {
        val f = fixture()
        requireNotNull(f.gate.ticket())
        val prepared = save(f)
        val current = requireNotNull(load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
        val old = storeLegacyOnboard(f, current)
        val cold = SnapshotCoreFixture(f.disk, f.owner)
        val restore = requireNotNull(cold.gate.beginColdRestore(cold.owner, 11))
        var scrubCalls = 0

        assertNull(cold.repo.loadCold(cold.owner, 11, old, restore) {
            scrubCalls++
            null
        })

        assertEquals(1, scrubCalls)
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner), old.pass))
    }

    @Test fun confirmedPassportStillRestoresCodeWithSeparateDetailsAndCodeTickets() = runBlocking {
        val f = fixture()
        val prepared = save(f, state = SnapshotState("passenger", "confirmed"))
        val cold = SnapshotCoreFixture(f.disk, f.owner)
        val restore = requireNotNull(cold.gate.beginColdRestore(cold.owner, 11))
        val restored = requireNotNull(cold.repo.loadCold(cold.owner, 11, candidate(prepared.pass), restore) {
            fail("A confirmed booking must retain its boarding code")
            null
        })

        assertEquals("confirmed", restored.snapshot.state.status)
        assertEquals("CODE-A", restored.pass.boardingCode)
        assertEquals(1, restored.grant.schema)
        assertEquals(prepared.detailsTicket, restored.grant.detailsTicket)
        assertEquals(prepared.permit.ticket, restored.grant.codeTicket)
        assertTrue(restored.grant.codeTicket.sequence > restored.grant.detailsTicket.sequence)
    }

    @Test fun shortfallHoldHidesThePassportBeforeAnOlderWriterFinishes() = runBlocking {
        val f = fixture()
        val saved = save(f)
        val candidate = prepare(f, "new")
        val ticket = candidate.permit.ticket
        val entered = CountDownLatch(1)
        val resume = CountDownLatch(1)
        f.disk.entered = entered
        f.disk.continueWrite = resume

        val writer = async(Dispatchers.IO) {
            f.repo.observe(ticket, 11, SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, permit = candidate.permit)
        }
        val hold = try {
            assertTrue(entered.await(5, TimeUnit.SECONDS))
            val request = async(start = CoroutineStart.UNDISPATCHED) {
                f.repo.setPrivateCommandHold(ticket, 11, "cmd1-older-writer", held = true)
            }
            assertTrue(f.repo.privateCommandHeld(f.owner, 11))
            assertFalse(f.gate.allowsPrivate(f.owner, 11, requireNotNull(candidate.permit.fingerprint)))
            assertFalse(request.isCompleted)
            request
        } finally {
            resume.countDown()
        }
        assertNotEquals(SnapshotPersistence.COMMITTED, writer.await())
        assertTrue(hold.await())
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner), saved.pass))
    }

    @Test fun lateShortfallDiskCommitCannotAuthorizeTheNewOwner() = runBlocking {
        val f = fixture()
        val ticket = requireNotNull(f.gate.ticket())
        val entered = CountDownLatch(1)
        val resume = CountDownLatch(1)
        val oldKey = f.owner.barrier("shortfall-cancel", 11)
        val next = SnapshotOwner(8, UUID.randomUUID().toString(), 2, f.owner.origin)
        f.disk.barrierFault = { key, _ ->
            if (key == oldKey) {
                entered.countDown()
                check(resume.await(5, TimeUnit.SECONDS))
            }
            false
        }

        val hold = async(Dispatchers.IO) {
            f.repo.setPrivateCommandHold(ticket, 11, "cmd1-old-owner", held = true)
        }
        try {
            assertTrue(entered.await(5, TimeUnit.SECONDS))
            f.active.set(next)
        } finally {
            resume.countDown()
        }
        assertFalse(hold.await())
        assertNull(f.disk.barrier(next.barrier("shortfall-cancel", 11)))
        assertFalse(f.repo.privateCommandHeld(next, 11))
    }

    @Test fun firstRoleAfterRestartDoesNotTransferThePreviousPayloadTicket() = runBlocking {
        val previous = fixture()
        repeat(50) { requireNotNull(previous.gate.ticket()) }
        assertEquals(SnapshotPersistence.COMMITTED, previous.save(SnapshotState("passenger", "confirmed")))
        fun savedRecord() = JSONObject(previous.disk.read(previous.owner.namespace)!!)
            .getJSONObject("records").getJSONObject("11")
        val original = savedRecord()

        val reopened = SnapshotCoreFixture(previous.disk, previous.owner)
        val role = reopened.read(SnapshotCoreFixture.ONBOARD, SnapshotAuthorityKind.ROLE, route = null, rideId = null)
        assertEquals(SnapshotPersistence.COMMITTED, reopened.repo.observe(role.request.ticket, 11,
            SnapshotCoreFixture.ONBOARD, permit = role.permit))
        val afterRole = savedRecord()
        assertEquals(original.getLong("payload_ticket"), afterRole.getLong("payload_ticket"))
        assertEquals(original.getString("process"), afterRole.getString("payload_process"))
        assertEquals(role.request.ticket.process, afterRole.getString("process"))
        assertFalse(afterRole.getString("process") == afterRole.getString("payload_process"))
        assertEquals(original.getJSONObject("payload_stamp").toString(), afterRole.getJSONObject("payload_stamp").toString())

        val fresh = save(reopened, "after-role-in-new-process")
        val restored = requireNotNull(load(SnapshotCoreFixture(previous.disk, previous.owner), fresh.pass))
        assertEquals("onboard", restored.snapshot.state.status)
        assertEquals(fresh.permit.ticket.sequence, restored.snapshot.payloadTicket)
        assertEquals(fresh.permit.ticket.process, restored.snapshot.payloadProcess)
        assertFalse(savedRecord().has("payload_process"))
        assertEquals("", restored.pass.boardingCode)
    }

    @Test fun addingForeignPayloadProcessCannotReuseAColdGrant() = runBlocking {
        val f = fixture()
        val prepared = save(f)
        val document = JSONObject(f.disk.read(f.owner.namespace)!!)
        val saved = document.getJSONObject("records").getJSONObject("11")
        assertFalse(saved.has("payload_process"))
        saved.put("payload_process", UUID.randomUUID().toString())
        assertTrue(f.disk.write(f.owner.namespace, document.toString()))
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
    }

    @Test fun oldSchemaV2RecordWithoutGrantNeverBecomesColdAuthority() = runBlocking {
        val f = fixture()
        assertEquals(SnapshotPersistence.COMMITTED, f.save())
        val raw = JSONObject(f.disk.read(f.owner.namespace)!!)
        assertFalse(raw.getJSONObject("records").getJSONObject("11").has("cold_grant"))
        assertTrue(f.disk.setBarrier(f.owner.barrier("cold-booking", 11), null))
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner), pass("old")))
    }

    @Test fun wrongGrantIdentityFingerprintCandidateHashAndSchemaAreRejected() = runBlocking {
        val damages = listOf<(JSONObject) -> Unit>(
            { it.put("owner", 8) },
            { it.put("origin", "https://other.test") },
            { it.put("scope", UUID.randomUUID().toString()) },
            { it.put("booking", 12) },
            { it.put("ride", 23) },
            { it.put("snapshot_candidate", "blocked:" + snapshotHash("wrong-candidate")) },
            { it.put("trippass_sha256", snapshotHash("wrong-raw")) },
            { it.put("schema", 3) },
            { it.put("unexpected", true) },
            { it.getJSONObject("code_ticket").put("sequence", 0) },
        )
        damages.forEachIndexed { index, damage ->
            val f = fixture()
            val prepared = save(f, "damage-$index")
            val doc = JSONObject(f.disk.read(f.owner.namespace)!!)
            damage(doc.getJSONObject("records").getJSONObject("11").getJSONObject("cold_grant"))
            f.disk.write(f.owner.namespace, doc.toString())
            assertNull("damage-$index", load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
        }
    }

    @Test fun wrongSourceFingerprintFailsProjectionAndReceiptBinding() = runBlocking {
        val f = fixture()
        val prepared = save(f)
        val doc = JSONObject(f.disk.read(f.owner.namespace)!!)
        doc.getJSONObject("records").getJSONObject("11").getJSONObject("cold_grant")
            .put("source_private_fingerprint", snapshotHash("wrong-private"))
        f.disk.write(f.owner.namespace, doc.toString())
        assertNull(load(f, prepared.pass))

        val receipt = fixture()
        val current = prepare(receipt, "receipt")
        assertEquals(SnapshotPersistence.COMMITTED, receipt.repo.beginColdSave(current.permit,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, "blocked:" + snapshotHash("receipt")))
        assertEquals(SnapshotPersistence.COMMITTED, receipt.repo.observe(current.permit.ticket, 11,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, permit = current.permit, coldSave = true))
        val wrong = current.receipt.copy(sourcePrivateFingerprint = snapshotHash("wrong-receipt"))
        assertEquals(SnapshotPersistence.STALE, receipt.repo.commitColdGrant(current.permit,
            current.detailsTicket, wrong, SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE))
    }

    @Test fun wrongRawCandidateAndCorruptCandidateCannotMatchGrant() = runBlocking {
        val f = fixture()
        val prepared = save(f)
        val cold = SnapshotCoreFixture(f.disk, f.owner)
        assertNull(load(cold, pass("B")))
        val raw = prepared.pass.toJson().toString()
        val wrongHash = TripPassSecureCandidate(11, raw, prepared.pass, snapshotHash("not-the-raw"))
        assertNull(cold.repo.loadCold(cold.owner, 11, wrongHash, cold.gate.beginColdRestore(cold.owner, 11)!!))
        val corruptRaw = "{\"booking_id\":11}"
        val corrupt = TripPassSecureCandidate(11, corruptRaw, prepared.pass, snapshotHash(corruptRaw))
        assertNull(cold.repo.loadCold(cold.owner, 11, corrupt, cold.gate.beginColdRestore(cold.owner, 11)!!))
    }

    @Test fun replacementBInvalidatesAAndOldCandidateCannotOpenNewGrant() = runBlocking {
        val f = fixture()
        val a = save(f, "A")
        val b = save(f, "B")
        assertNotEquals(a.receipt.payloadSha256, b.receipt.payloadSha256)
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner), a.pass))
        assertNotNull(load(SnapshotCoreFixture(f.disk, f.owner), b.pass))
    }

    @Test fun staleRevocationCannotEraseReplacementB() = runBlocking {
        val f = fixture()
        save(f, "A")
        val late = f.gate.revokeCold(f.gate.ticket()!!, 11)!!
        val b = save(f, "B")
        assertEquals(SnapshotPersistence.STALE, f.repo.revokeCold(late))
        assertNotNull(load(SnapshotCoreFixture(f.disk, f.owner), b.pass))
    }

    @Test fun ordinaryDetailsOverwriteAndExplicitRevokeRemoveGrantDurably() = runBlocking {
        val overwritten = fixture()
        val prepared = save(overwritten)
        assertEquals(SnapshotPersistence.COMMITTED, overwritten.save())
        assertNull(load(SnapshotCoreFixture(overwritten.disk, overwritten.owner), prepared.pass))
        val revoked = fixture()
        val current = save(revoked)
        val request = revoked.gate.revokeCold(revoked.gate.ticket()!!, 11)!!
        assertEquals(SnapshotPersistence.COMMITTED, revoked.repo.revokeCold(request))
        assertNotNull(revoked.disk.barrier(revoked.owner.barrier("cold-booking", 11)))
        val doc = JSONObject(revoked.disk.read(revoked.owner.namespace)!!)
        assertFalse(doc.getJSONObject("records").getJSONObject("11").has("cold_grant"))
        assertNull(load(SnapshotCoreFixture(revoked.disk, revoked.owner), current.pass))
    }

    @Test fun lockedDetailsBeforeObserveDenyNewRestore() = runBlocking {
        val f = fixture()
        val prepared = save(f)
        val saved = requireNotNull(load(f, prepared.pass))
        val details = f.gate.beginRead(11, SnapshotAuthorityKind.DETAILS)!!
        assertNotNull(f.gate.acceptRead(f.proof(details), SnapshotCoreFixture.ONBOARD,
            22, SnapshotCoreFixture.ROUTE, contactUnlocked = false))
        assertNull(f.gate.beginColdRestore(f.owner, 11))
        val entries = f.gate.javaClass.getDeclaredField("entries").apply { isAccessible = true }.get(f.gate) as Map<*, *>
        val entry = requireNotNull(entries.values.single())
        val epoch = entry.javaClass.getDeclaredField("coldEpoch").apply { isAccessible = true }.getLong(entry)
        val restore = SnapshotColdRestoreTicket(f.gate.ticket()!!, 11, epoch)
        assertFalse(f.gate.restoreCold(restore, saved))
        assertNull(f.repo.loadCold(f.owner, 11, candidate(prepared.pass), restore))
    }

    @Test fun rolePollBeforeGrantKeepsCurrentPermitButNewDetailsRevokeIt() = runBlocking {
        for (replaced in listOf(false, true)) {
            val f = fixture()
            val prepared = prepare(f, "before-grant")
            val permit = prepared.permit
            val state = SnapshotCoreFixture.ONBOARD
            val route = SnapshotCoreFixture.ROUTE
            assertEquals(SnapshotPersistence.COMMITTED, f.repo.beginColdSave(permit, state, 22, route,
                "blocked:" + snapshotHash("before-grant")))
            assertEquals(SnapshotPersistence.COMMITTED, f.repo.observe(permit.ticket, 11,
                state, 22, route, permit = permit, coldSave = true))
            val role = requireNotNull(f.gate.beginRead(11, SnapshotAuthorityKind.ROLE))
            val polled = requireNotNull(f.gate.acceptRead(f.proof(role), state))
            assertEquals(SnapshotPersistence.UNCHANGED, f.repo.observe(role.ticket, 11, state, permit = polled))
            if (replaced) {
                val details = requireNotNull(f.gate.beginRead(11, SnapshotAuthorityKind.DETAILS))
                assertNotNull(f.gate.acceptRead(f.proof(details), state, 22, route,
                    contactUnlocked = true, privateFingerprint = permit.fingerprint))
            }
            val committed = f.repo.commitColdGrant(permit, prepared.detailsTicket, prepared.receipt, state, 22, route)
            assertEquals(if (replaced) SnapshotPersistence.STALE else SnapshotPersistence.COMMITTED, committed)
            val reopened = load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass)
            assertEquals(!replaced, reopened != null)
        }
    }

    @Test fun revokeBetweenObserveAndGrantLastStaysDeniedAfterReopen() = runBlocking {
        val f = fixture()
        val prepared = prepare(f, "grant-race")
        assertEquals(SnapshotPersistence.COMMITTED, f.repo.beginColdSave(prepared.permit,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, "blocked:" + snapshotHash("grant-race")))
        assertEquals(SnapshotPersistence.COMMITTED, f.repo.observe(prepared.permit.ticket, 11,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE,
            permit = prepared.permit, coldSave = true))
        val revocation = f.gate.revokeCold(f.gate.ticket()!!, 11)!!
        assertEquals(SnapshotPersistence.STALE, f.repo.commitColdGrant(prepared.permit,
            prepared.detailsTicket, prepared.receipt, SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE))
        assertNotNull(f.disk.barrier(f.owner.barrier("cold-booking", 11)))
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
        assertEquals(SnapshotPersistence.COMMITTED, f.repo.revokeCold(revocation))
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
    }

    @Test fun closeAndRestoreEpochRaceKeepColdClosed() = runBlocking {
        val f = fixture()
        val prepared = save(f)
        val racing = SnapshotCoreFixture(f.disk, f.owner)
        val restore = racing.gate.beginColdRestore(racing.owner, 11)!!
        racing.gate.revokeColdProjection(racing.owner, 11)
        assertNull(racing.repo.loadCold(racing.owner, 11, candidate(prepared.pass), restore))
        assertEquals(SnapshotPersistence.COMMITTED, f.repo.close(f.repo.ticket()!!, 11))
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
    }

    @Test fun rereadingClosedTripDoesNotInvalidateItsPassportCleanup() = runBlocking {
        val f = fixture()
        val prepared = save(f)
        assertEquals(SnapshotPersistence.COMMITTED, f.repo.close(f.repo.ticket()!!, 11))

        // The closed booking is loaded from disk during revokeCold.
        val removal = f.gate.revokeCold(f.gate.ticket()!!, 11)!!
        assertEquals(SnapshotPersistence.COMMITTED, f.repo.revokeCold(removal))
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
    }

    @Test fun everyColdTerminalAndScopeBarrierSuppressesRestore() = runBlocking {
        val barriers = listOf(
            Triple("cold-booking", 11, "blocked"), Triple("cold-ride", 22, "blocked"),
            Triple("cold-scope", 0, "blocked"), Triple("booking", 11, "closed"),
            Triple("ride", 22, "closed"), Triple("scope", 0, "retired"),
        )
        barriers.forEach { (kind, id, value) ->
            val f = fixture()
            val prepared = save(f, "$kind-$id")
            assertTrue(f.disk.setBarrier(f.owner.barrier(kind, id), value))
            assertNull(kind, load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
        }
    }

    @Test fun storedDriverRoleCannotReusePassengerGrant() = runBlocking {
        val f = fixture()
        val prepared = save(f)
        val doc = JSONObject(f.disk.read(f.owner.namespace)!!)
        doc.getJSONObject("records").getJSONObject("11").put("role", "driver")
        f.disk.write(f.owner.namespace, doc.toString())
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
    }

    @Test fun expiryWritesDurableDenyAndRollbackOrAnotherBootCannotRevive() = runBlocking {
        val f = fixture()
        val prepared = save(f)
        val cold = SnapshotCoreFixture(f.disk, f.owner)
        cold.now = SnapshotClock(3, 1000 + OfflineTripSnapshotPolicy.MAX_AGE_MS,
            1000 + OfflineTripSnapshotPolicy.MAX_AGE_MS, 1000 + OfflineTripSnapshotPolicy.MAX_AGE_MS)
        assertNull(load(cold, prepared.pass))
        assertNotNull(cold.disk.barrier(cold.owner.barrier("cold-booking", 11)))
        cold.now = SnapshotClock(3, 1000, 1000, 1000)
        assertNull(load(cold, prepared.pass))
        val rolledBackProcess = SnapshotCoreFixture(f.disk, f.owner)
        assertNull(load(rolledBackProcess, prepared.pass))
        val otherBoot = SnapshotCoreFixture(f.disk, f.owner)
        otherBoot.now = SnapshotClock(4, 1000, 1000, 1000)
        assertNull(load(otherBoot, prepared.pass))
    }

    @Test fun warmLoadExpirySurvivesWallRollbackAndAllowsFreshOnlinePassport() = runBlocking {
        assertExpirySurvivesWallRollback { expired ->
            assertNull(expired.repo.load(expired.owner, 11))
        }
    }

    @Test fun historicalExpirySurvivesWallRollbackAndAllowsFreshOnlinePassport() = runBlocking {
        assertExpirySurvivesWallRollback { expired ->
            assertTrue(expired.repo.historical(expired.owner).isEmpty())
        }
    }

    private suspend fun assertExpirySurvivesWallRollback(
        readAtExpiry: suspend (SnapshotCoreFixture) -> Unit,
    ) {
        val original = fixture()
        val saved = save(original, "before-expiry")
        val snapshotCandidate = original.repo.historical(original.owner).single().candidate
        val captured = original.now
        val oneHour = 3_600_000L
        val atExpiry = SnapshotCoreFixture(original.disk, original.owner)
        atExpiry.now = captured.copy(wall = captured.wall + OfflineTripSnapshotPolicy.MAX_AGE_MS,
            before = captured.before + oneHour, after = captured.after + oneHour)
        readAtExpiry(atExpiry)
        assertTrue("The read must observe expiry for this stored candidate",
            atExpiry.gate.candidateDenied(atExpiry.owner, 11, snapshotCandidate))

        val rolledBack = SnapshotCoreFixture(original.disk, original.owner)
        rolledBack.now = captured.copy(wall = captured.wall + oneHour,
            before = atExpiry.now.before + 1, after = atExpiry.now.after + 1)
        assertNull("Restart and wall rollback must not restore the expired payload", load(rolledBack, saved.pass))
        assertNotNull(rolledBack.disk.barrier(rolledBack.owner.barrier("cold-booking", 11)))

        val fresh = save(rolledBack, "fresh-online-details")
        val afterRefresh = SnapshotCoreFixture(original.disk, original.owner).apply { now = rolledBack.now }
        assertNull(load(afterRefresh, saved.pass))
        assertEquals(fresh.pass, requireNotNull(load(afterRefresh, fresh.pass)).pass)
    }

    @Test fun warmLoadPersistsExpiryAlreadyMarkedInMemory() = runBlocking {
        val f = fixture()
        val passport = save(f)
        val observed = f.repo.historical(f.owner).single()
        val savedAt = f.now
        f.now = savedAt.copy(wall = savedAt.wall + OfflineTripSnapshotPolicy.MAX_AGE_MS)
        assertTrue(f.gate.expireCandidate(f.owner, observed.bookingId, observed.candidate))
        f.now = savedAt.copy(wall = savedAt.wall + 1, before = savedAt.before + 1, after = savedAt.after + 1)

        assertNull(f.repo.load(f.owner, observed.bookingId))
        assertNotNull(f.disk.barrier(f.owner.barrier("cold-booking", observed.bookingId)))
        val restarted = SnapshotCoreFixture(f.disk, f.owner).apply { now = f.now }
        assertNull(load(restarted, passport.pass))
    }

    @Test fun delayedHistoricalExpiryCannotRevokeReplacedGrant() = runBlocking {
        val f = fixture()
        val oldPassport = save(f, "old")
        val observed = f.repo.historical(f.owner).single()
        val savedAt = f.now
        f.now = savedAt.copy(wall = savedAt.wall + OfflineTripSnapshotPolicy.MAX_AGE_MS)
        assertTrue(f.gate.expireCandidate(f.owner, observed.bookingId, observed.candidate))
        assertEquals(SnapshotPersistence.COMMITTED, f.repo.persistObservedExpiry(observed))
        f.now = savedAt.copy(wall = savedAt.wall + 1, before = savedAt.before + 1, after = savedAt.after + 1)
        assertNull(load(SnapshotCoreFixture(f.disk, f.owner).apply { now = f.now }, oldPassport.pass))

        val freshPassport = save(f, "fresh")
        assertTrue(f.gate.candidateDenied(f.owner, observed.bookingId, observed.candidate))
        assertEquals(SnapshotPersistence.STALE, f.repo.persistObservedExpiry(observed))
        val restarted = SnapshotCoreFixture(f.disk, f.owner).apply { now = f.now }
        assertEquals(freshPassport.pass, requireNotNull(load(restarted, freshPassport.pass)).pass)
    }

    @Test fun payloadBarrierGrantAndClearFailuresNeverExposePartialPair() = runBlocking {
        val begin = fixture()
        val beginPrepared = prepare(begin, "begin")
        val coldKey = begin.owner.barrier("cold-booking", 11)
        begin.disk.barrierFault = { key, value -> key == coldKey && value != null }
        assertEquals(SnapshotPersistence.NOT_DURABLE, begin.repo.beginColdSave(beginPrepared.permit,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, "blocked:" + snapshotHash("begin")))
        assertNull(load(SnapshotCoreFixture(begin.disk, begin.owner), beginPrepared.pass))

        val payload = fixture()
        val payloadPrepared = prepare(payload, "payload")
        assertEquals(SnapshotPersistence.COMMITTED, payload.repo.beginColdSave(payloadPrepared.permit,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, "blocked:" + snapshotHash("payload")))
        payload.disk.writeFault = { _, _ -> true }
        assertEquals(SnapshotPersistence.DURABLY_BLOCKED, payload.repo.observe(payloadPrepared.permit.ticket, 11,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, permit = payloadPrepared.permit, coldSave = true))
        assertNull(load(SnapshotCoreFixture(payload.disk, payload.owner), payloadPrepared.pass))

        val grant = fixture()
        val grantPrepared = prepare(grant, "grant")
        assertEquals(SnapshotPersistence.COMMITTED, grant.repo.beginColdSave(grantPrepared.permit,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, "blocked:" + snapshotHash("grant")))
        assertEquals(SnapshotPersistence.COMMITTED, grant.repo.observe(grantPrepared.permit.ticket, 11,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, permit = grantPrepared.permit, coldSave = true))
        grant.disk.writeFault = { _, value -> value.contains("cold_grant") }
        assertEquals(SnapshotPersistence.DURABLY_BLOCKED, grant.repo.commitColdGrant(grantPrepared.permit,
            grantPrepared.detailsTicket, grantPrepared.receipt, SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE))
        assertNull(load(SnapshotCoreFixture(grant.disk, grant.owner), grantPrepared.pass))

        val clear = fixture()
        val clearPrepared = prepare(clear, "clear")
        assertEquals(SnapshotPersistence.COMMITTED, clear.repo.beginColdSave(clearPrepared.permit,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, "blocked:" + snapshotHash("clear")))
        assertEquals(SnapshotPersistence.COMMITTED, clear.repo.observe(clearPrepared.permit.ticket, 11,
            SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE, permit = clearPrepared.permit, coldSave = true))
        clear.disk.barrierFault = { key, value -> key == clear.owner.barrier("cold-booking", 11) && value == null }
        assertEquals(SnapshotPersistence.DURABLY_BLOCKED, clear.repo.commitColdGrant(clearPrepared.permit,
            clearPrepared.detailsTicket, clearPrepared.receipt, SnapshotCoreFixture.ONBOARD, 22, SnapshotCoreFixture.ROUTE))
        assertNull(load(SnapshotCoreFixture(clear.disk, clear.owner), clearPrepared.pass))
    }

    @Test fun totalRevocationFailureIsExplicitP0BoundaryNotFalseSuccess() = runBlocking {
        val f = fixture()
        val prepared = save(f)
        val request = f.gate.revokeCold(f.gate.ticket()!!, 11)!!
        f.disk.barrierFault = { key, _ -> key == f.owner.barrier("cold-booking", 11) }
        f.disk.writeFault = { _, _ -> true }
        assertEquals(SnapshotPersistence.NOT_DURABLE, f.repo.revokeCold(request))
        f.disk.recoverWrites()
        // Accepted P0 boundary: neither the barrier nor grant removal reached durable storage.
        // A new process can only be denied when at least one revocation write actually commits.
        assertNotNull(load(SnapshotCoreFixture(f.disk, f.owner), prepared.pass))
    }
}
