package com.yuldash.app

import android.os.SystemClock
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.CompletedBookingContact
import com.yuldash.app.data.getCompletedBookingContact
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
internal fun CompletedRidePhoneAction(
    bookingId: Int,
    role: String,
    generation: Long,
    canUse: () -> Boolean,
) {
    val latestCanUse by rememberUpdatedState(canUse)
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    var contact by remember(bookingId, role, generation) { mutableStateOf<CompletedBookingContact?>(null) }
    var request by remember(bookingId, role, generation) { mutableStateOf<Job?>(null) }
    var busy by remember(bookingId, role, generation) { mutableStateOf(false) }
    var feedback by remember(bookingId, role, generation) { mutableStateOf<PhoneFeedback?>(null) }
    var resumeRevision by remember(bookingId, role, generation, lifecycle) { mutableIntStateOf(0) }

    fun current(): Boolean =
        lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED) &&
            latestCanUse() && ApiClient.isCurrentSession(generation)

    DisposableEffect(lifecycle, bookingId, role, generation) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_PAUSE) {
                resumeRevision++
                request?.cancel()
                request = null
                busy = false
                contact = null
                feedback = null
            }
        }
        lifecycle.addObserver(observer)
        onDispose {
            lifecycle.removeObserver(observer)
            request?.cancel()
        }
    }

    LaunchedEffect(contact) {
        val deadline = contact?.deadlineElapsedMs ?: return@LaunchedEffect
        delay((deadline - SystemClock.elapsedRealtime()).coerceAtLeast(0L))
        contact = null
        feedback = PhoneFeedback.Unavailable
    }

    fun requestPhone(dial: Boolean) {
        if (!current() || busy) return
        busy = true
        feedback = null
        val revision = resumeRevision
        request = scope.launch {
            val result = ApiClient.getCompletedBookingContact(bookingId, role, generation, includePhone = true)
            if (!current() || resumeRevision != revision) return@launch
            busy = false
            val fresh = result.getOrNull()
            val freshPhone = fresh?.currentPhone()
            val status = (result.exceptionOrNull() as? ApiException)?.status
            contact = fresh?.takeIf { freshPhone != null }
            feedback = when {
                status != null && status in setOf(403, 404, 409) -> PhoneFeedback.Unavailable
                result.isFailure -> PhoneFeedback.Failed
                freshPhone == null -> PhoneFeedback.Unavailable
                else -> null
            }
            if (dial && freshPhone != null) {
                ApiClient.runIfCurrentSession(generation) {
                    if (current() && resumeRevision == revision && fresh?.currentPhone() == freshPhone) {
                        dialDriver(context, freshPhone)
                    }
                }
            }
        }
    }

    val phone = contact?.currentPhone()?.takeIf { current() }
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        if (phone != null) {
            Text(phone, style = CanonBody, color = CanonText)
            AppButton(
                text = appText("Позвонить", "Шылтыратыу"),
                style = AppButtonStyle.Secondary,
                loading = busy,
                onClick = { if (contact?.currentPhone() == phone) requestPhone(dial = true) },
            )
        } else {
            AppButton(
                text = appText("Показать номер", "Номерҙы күрһәтеү"),
                style = AppButtonStyle.Secondary,
                loading = busy,
                onClick = { requestPhone(dial = false) },
            )
        }
        when (feedback) {
            PhoneFeedback.Failed -> Text(
                appText("Не получилось загрузить номер. Повтори.", "Номерҙы тейәп булманы. Ҡабатла."),
                style = CanonCaption, color = CanonMuted,
            )
            PhoneFeedback.Unavailable -> Text(
                appText("Связь по телефону сейчас недоступна.", "Әле телефон аша бәйләнеп булмай."),
                style = CanonCaption, color = CanonMuted,
            )
            null -> Unit
        }
    }
}

private enum class PhoneFeedback { Failed, Unavailable }
