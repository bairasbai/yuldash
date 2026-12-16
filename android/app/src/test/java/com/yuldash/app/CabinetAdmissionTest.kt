package com.yuldash.app

import com.yuldash.app.data.ApiException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test

internal fun approvedCabinetTaxiApplication() = com.yuldash.app.data.TaxiApplicationDto(
        id = 1, status = "approved", inn = "", permitNumber = "", permitPhotoUrl = "", osagoUrl = "",
        selfieUrl = "", criminalRecordUrl = "", birthDate = "", licenseSinceYear = 2010,
        comment = "", createdAt = "", reviewedAt = null,
)

class CabinetAdmissionTest {
    private fun approvedApplication() = approvedCabinetTaxiApplication()

    @Test fun expiredDocsBlockNewOrdersWhilePhotoGraceAllowsThem() {
        val state = CabinetAdmission()
        val photoRequired = approvedApplication().copy(osagoPhotoRequired = true)
        state.finish(state.begin(), Result.success(photoRequired), true, true)
        assertTrue(state.approved)
        state.finish(state.begin(), Result.success(photoRequired.copy(docsExpired = true)), true, true)
        assertFalse(state.approved)
        state.finish(state.begin(), Result.success(photoRequired), true, false)
        assertFalse(state.approved)
    }

    @Test fun failureRetryAndLateResponse() {
        val state = CabinetAdmission()
        val stale = state.begin()
        val retry = state.begin()
        state.finish(retry, Result.failure(ApiException(503, "offline")), true, true)
        state.finish(stale, Result.success(approvedApplication()), true, true)
        assertTrue(state.failed)
        assertFalse(state.approved)
        assertNull(state.application)
        state.finish(state.begin(), Result.success(approvedApplication()), true, true)
        assertTrue(state.approved)
        state.begin()
        assertFalse(state.approved)
    }

    @Test fun unknownIsNeitherMissingNorApproved() {
        val state = CabinetAdmission()
        state.finish(state.begin(), Result.failure(ApiException(404, "none")), true, true)
        assertTrue(state.loaded)
        assertNull(state.application)
        assertFalse(state.approved)
        for (status in listOf("pending", "rejected", "", "new-status")) {
            state.finish(state.begin(), Result.success(approvedApplication().copy(status = status)), true, true)
            assertFalse(state.approved)
            assertEquals(status in listOf("pending", "rejected"), state.loaded)
        }
        state.finish(state.begin(), Result.success(approvedApplication()), false, true)
        assertTrue(state.failed)
        assertFalse(state.approved)
    }

    @Test fun confirmedExitOrDisabledTaxiStopsServiceEvenDuringRetry() = runBlocking {
        val state = CabinetAdmission()
        state.observeOnline(state.statusRevision(), true)
        state.begin()
        assertTrue(state.preserveServiceWhileLoading(true, true))
        assertFalse(state.preserveServiceWhileLoading(false, true))
        assertFalse(state.preserveServiceWhileLoading(true, false))
        state.changeLine(false, { true }, { error("no city") }, { Result.success(Unit) }, {}, { fail() })
        assertFalse(state.preserveServiceWhileLoading(true, true))
    }

    @Test fun noJoinDuringFailureAndNoLateReactivationAfterLeaving() = runBlocking {
        val state = CabinetAdmission()
        val revision = state.statusRevision()
        state.observeOnline(revision, true)
        state.finish(state.begin(), Result.failure(ApiException(503, "offline")), true, true)
        val sent = mutableListOf<Boolean>()
        state.changeLine(false, { true }, { error("offline needs no city") },
            { sent.add(it); Result.success(Unit) }, {}, { fail() })
        state.observeOnline(revision, true)
        assertFalse(state.online)
        state.changeLine(true, { true }, { true }, { sent.add(it); Result.success(Unit) }, {}, { fail() })
        assertEquals(listOf(false), sent)
    }

    @Test fun recheckAfterAvailabilityAndWaitForConfirmation() = runBlocking {
        for (changeSession in listOf(false, true)) {
            val state = CabinetAdmission()
            var current = true
            state.finish(state.begin(), Result.success(approvedApplication()), true, true)
            state.changeLine(true, { current }, {
                if (changeSession) current = false else state.begin()
                true
            }, { error("late permission") }, {}, { fail() })
            assertFalse(state.online)
            assertFalse(state.changing)
        }
        val state = CabinetAdmission()
        state.finish(state.begin(), Result.success(approvedApplication()), true, true)
        state.changeLine(true, { true }, { true }, {
            assertFalse(state.online)
            assertTrue(state.changing)
            state.changeLine(true, { true }, { true }, { error("double request") }, {}, {})
            Result.success(Unit)
        }, {}, { fail() })
        assertTrue(state.online)
    }
}
