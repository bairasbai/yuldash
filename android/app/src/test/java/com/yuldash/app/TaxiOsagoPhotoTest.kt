package com.yuldash.app

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class TaxiOsagoPhotoTest {
    @Test
    fun existingPhotoRequestStillAppliesWhenResubmittingSameDate() {
        val app = approvedCabinetTaxiApplication().copy(
            status = "rejected", osagoUntil = "2030-01-01", osagoUrl = "/old", osagoPhotoRequired = true,
        )
        assertTrue(taxiResubmissionNeedsNewOsago(app, app.osagoUntil, app.osagoUrl))
        assertTrue(taxiResubmissionNeedsNewOsago(app.copy(osagoUntil = null), null, null))
        assertFalse(taxiResubmissionNeedsNewOsago(app, app.osagoUntil, "/new"))
    }

    @Test
    fun resubmissionWithLaterExpiryRequiresDifferentPhoto() {
        val app = approvedCabinetTaxiApplication().copy(osagoUntil = "2030-01-01", osagoUrl = "/secure/docs/old.jpg")
        assertTrue(taxiResubmissionNeedsNewOsago(app, "2031-01-01", app.osagoUrl))
        assertTrue(taxiResubmissionNeedsNewOsago(app, "2031-01-01", null))
        assertFalse(taxiResubmissionNeedsNewOsago(app, "2031-01-01", "/secure/docs/new.jpg"))
        assertFalse(taxiResubmissionNeedsNewOsago(app, "2030-01-01", app.osagoUrl))
    }

    @Test
    fun missingOrFailedUploadCannotUpdateDocuments() = runBlocking {
        val uploadError = IllegalStateException()
        val failed = saveNewOsagoPhoto<Unit>(
            upload = { Result.failure(uploadError) },
            update = { error("Failed upload must not update documents") },
        )
        val blank = saveNewOsagoPhoto<Unit>(
            upload = { Result.success(" ") },
            update = { error("Blank upload must not update documents") },
        )
        assertSame(uploadError, failed.exceptionOrNull())
        assertTrue(blank.isFailure)
    }

    @Test
    fun sendsNewUploadUrlAndKeepsServerVerdict() = runBlocking {
        val serverResult = Any()
        val saved = saveNewOsagoPhoto(
            upload = { Result.success("/media/docs/new.jpg") },
            update = { url ->
                assertEquals("/media/docs/new.jpg", url)
                Result.success(serverResult)
            },
        )
        assertSame(serverResult, saved.getOrThrow())
    }
}
