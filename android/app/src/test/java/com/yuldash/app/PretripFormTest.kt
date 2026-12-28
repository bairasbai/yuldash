package com.yuldash.app

import com.yuldash.app.data.ApiException
import com.yuldash.app.data.PretripDto
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PretripFormTest {
    private val filled = PretripDraft(health = true, car = true, sober = true, note = "Черновик")

    private fun status(confirmed: Boolean, day: String = "2026-12-27") =
        PretripDto(true, confirmed, day, "2026-12-27T23:00:00", "")

    @Test
    fun keepsDraftAcrossDayChangeAndResetsWhenShiftEnds() = runBlocking {
        var server = status(false)
        val form = PretripForm({ true }, { Result.success(server) }, { error("Unexpected POST") })
        form.refresh()
        form.edit { filled }
        server = status(false, "2026-12-28")
        form.refresh()
        assertEquals(filled, form.state.value.draft)
        server = status(true, "2026-12-28")
        form.refresh()
        assertEquals(PretripDraft(), form.state.value.draft)
        server = status(false, "2026-12-28")
        form.refresh()
        assertEquals(false, form.state.value.status?.confirmed)
        assertFalse(form.state.value.canConfirm)
        assertEquals(PretripDraft(), form.state.value.draft)
    }

    @Test
    fun hidesStaleConfirmationWhenRefreshFails() = runBlocking {
        var outcome = Result.success(status(true))
        val form = PretripForm({ true }, { outcome }, { error("Unexpected POST") })
        form.refresh()
        outcome = Result.failure(ApiException(503, "Synthetic failure"))
        form.refresh()
        assertTrue(form.state.value.readFailed)
        assertFalse(form.state.value.canConfirm)
        outcome = Result.success(status(false))
        form.refresh()
        assertFalse(form.state.value.readFailed)
        assertEquals(false, form.state.value.status?.confirmed)
    }

    @Test
    fun pendingReadCannotReplaceReceiptAndSecondTapDoesNotSend() = runBlocking {
        val lateRead = CompletableDeferred<Result<PretripDto>>()
        val pendingPost = CompletableDeferred<Result<PretripDto>>()
        var started = false
        var posts = 0
        val form = PretripForm({ true }, {
            if (started) lateRead.await() else Result.success(status(false))
        }, { note ->
            assertEquals("Черновик", note)
            posts++
            pendingPost.await()
        })
        form.refresh()
        form.edit { filled }
        started = true
        val refresh = async(start = CoroutineStart.UNDISPATCHED) { form.refresh() }
        val confirmation = async(start = CoroutineStart.UNDISPATCHED) { form.confirm() }
        assertFalse(form.confirm())
        pendingPost.complete(Result.success(status(true)))
        assertTrue(confirmation.await())
        lateRead.complete(Result.success(status(false)))
        refresh.await()
        assertEquals(true, form.state.value.status?.confirmed)
        assertEquals(1, posts)
    }

    @Test
    fun uncertainConfirmationRequiresSuccessfulExplicitReadback() = runBlocking {
        var outcome = Result.success(status(false))
        var reads = 0
        var posts = 0
        val form = PretripForm({ true }, { reads++; outcome }, {
            posts++
            Result.success(status(false))
        })
        form.refresh()
        form.edit { filled }
        assertFalse(form.confirm())
        assertTrue(form.state.value.unknown)
        assertFalse(form.confirm())
        form.refresh()
        assertEquals(1, reads)
        outcome = Result.failure(IllegalArgumentException("Invalid status"))
        form.refresh(verify = true)
        assertTrue(form.state.value.unknown)
        assertTrue(form.state.value.readFailed)
        assertFalse(form.confirm())
        outcome = Result.success(status(false))
        form.refresh(verify = true)
        assertFalse(form.state.value.unknown)
        assertEquals(filled, form.state.value.draft)
        assertTrue(form.state.value.canConfirm)
        assertEquals(1, posts)
    }

    @Test
    fun ignoresReadCompletedAfterOwnerChanges() = runBlocking {
        var active = true
        val pending = CompletableDeferred<Result<PretripDto>>()
        val form = PretripForm({ active }, { pending.await() }, { error("Unexpected POST") })
        val fetch = async(start = CoroutineStart.UNDISPATCHED) { form.refresh() }
        active = false
        pending.complete(Result.success(status(true)))
        fetch.await()
        assertNull(form.state.value.status)
    }

    @Test
    fun doesNotDeliverConfirmationToAnotherOwner() = runBlocking {
        var active = true
        val pending = CompletableDeferred<Result<PretripDto>>()
        val form = PretripForm({ active }, { Result.success(status(false)) }, { pending.await() })
        form.refresh()
        form.edit { filled }
        val confirm = async(start = CoroutineStart.UNDISPATCHED) { form.confirm() }
        active = false
        pending.complete(Result.success(status(true)))
        assertFalse(confirm.await())
        assertEquals(false, form.state.value.status?.confirmed)
    }
}
