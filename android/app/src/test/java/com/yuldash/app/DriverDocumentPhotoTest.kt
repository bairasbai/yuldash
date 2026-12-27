package com.yuldash.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DriverDocumentPhotoTest {
    @Test
    fun changedCarRejectsThePhotoFromTheSavedProfile() {
        assertNull(driverVerificationPhoto("previous", "previous", carChanged = true))
        assertEquals("new", driverVerificationPhoto("new", "previous", carChanged = true))
        assertEquals("previous", driverVerificationPhoto("previous", "previous", carChanged = false))
    }

    @Test
    fun failedReplacementCannotSubmitPreviousPhoto() {
        val photo = DriverDocumentPhoto("previous")
        assertTrue(photo.replace())
        assertFalse(photo.replace())
        assertNull(photo.url)
        assertFalse(photo.ready)

        photo.finish("")
        assertTrue(photo.failed)
        assertFalse(photo.ready)
        assertNull(photo.url)

        assertTrue(photo.replace())
        photo.finish("new")
        assertEquals("new", photo.url)
        assertTrue(photo.ready)
    }

    @Test
    fun refreshReplacesTheSavedPhotoAndClearsItAfterRevocation() {
        val photo = DriverDocumentPhoto("previous")
        photo.refreshSaved("previous", "replacement")
        assertEquals("replacement", photo.url)

        photo.refreshSaved("replacement", "")
        assertNull(photo.url)
    }

    @Test
    fun refreshKeepsANewPhotoThatHasNotBeenSubmitted() {
        val photo = DriverDocumentPhoto("previous")
        assertTrue(photo.replace())
        photo.finish("local")

        photo.refreshSaved("previous", "")
        assertEquals("local", photo.url)
    }

    @Test
    fun refreshDoesNotReplaceAPhotoWhileUploadingOrAfterAnError() {
        val photo = DriverDocumentPhoto(null)
        assertTrue(photo.replace())
        photo.refreshSaved("", "server")
        assertTrue(photo.loading)
        assertNull(photo.url)

        photo.finish(null)
        photo.refreshSaved("", "server")
        assertTrue(photo.failed)
        assertNull(photo.url)
    }

    @Test
    fun interruptedOptionalReplacementRequiresAnExplicitDecision() {
        val photo = DriverDocumentPhoto(null, interrupted = true)
        assertFalse(photo.ready)
        photo.discardFailedReplacement()
        assertTrue(photo.ready)
        assertNull(photo.url)
    }
}
