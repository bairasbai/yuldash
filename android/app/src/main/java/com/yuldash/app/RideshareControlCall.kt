package com.yuldash.app

import android.content.Intent
import android.net.Uri
import android.os.SystemClock
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.BoardingApi
import com.yuldash.app.data.NoShowTerms
import com.yuldash.app.data.afterRefusal
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
internal fun rememberControlCallOpen(eligibleAt: Long?): Boolean {
    var open by remember(eligibleAt) { mutableStateOf(eligibleAt != null && SystemClock.elapsedRealtime() >= eligibleAt) }
    LaunchedEffect(eligibleAt) {
        if (eligibleAt != null && !open) {
            delay((eligibleAt - SystemClock.elapsedRealtime()).coerceAtLeast(0))
            open = true
        }
    }
    return open
}

@Composable
internal fun ControlCallAction(
    bookingId: Int,
    terms: NoShowTerms,
    blocked: Boolean,
    onTerms: (NoShowTerms) -> Unit,
    isCurrent: () -> Boolean = { true },
    launchDialer: ((String) -> Boolean)? = null,
) {
    val call = terms.controlCall ?: return
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val owner by ApiClient.sessionChanges.collectAsState()
    val opens = rememberControlCallOpen(call.eligibleAtElapsedMs)
    var attempted by remember(bookingId, call.epoch, owner) { mutableStateOf(false) }
    var working by remember(bookingId, call.epoch, owner) { mutableStateOf(false) }
    var error by remember(bookingId, call.epoch, owner) { mutableStateOf("") }
    val contactError = appText("Не удалось открыть контакт. Попробуй ещё раз.", "Бәйләнеште асып булманы. Ҡабатлап ҡара.")
    val confirmError = appText("Не получилось подтвердить звонок. Попробуй ещё раз.", "Шылтыратыуҙы раҫлап булманы. Ҡабатлап ҡара.")
    val callable = opens && !blocked && !working && call.epoch != null
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        val from = call.opensAt?.let(::formatDepart).orEmpty()
        Text(
            if (!opens && from.isNotBlank()) appText("Контрольный звонок с $from.", "Тикшереү шылтыратыуы $from ваҡытынан.")
            else appText("Позвони пассажиру и подтверди попытку.", "Юлсыға шылтырат һәм шылтыратыуҙы раҫла."),
            style = CanonBody, color = CanonText,
        )
        AppButton(
            text = appText("Контрольный звонок", "Тикшереү шылтыратыуы"),
            onClick = {
                working = true
                error = ""
                scope.launch {
                    try {
                        val details = ApiClient.getBookingDetails(bookingId, owner).getOrElse {
                            if (isCurrent() && ApiClient.isCurrentSession(owner)) error = serverSaid(it, contactError)
                            return@launch
                        }
                        if (!isCurrent() || !ApiClient.isCurrentSession(owner)) return@launch
                        val number = details.passengerPhone.filter { it in '0'..'9' || it == '+' }
                        if (details.role != "driver" || details.status != "confirmed" || !details.contactUnlocked ||
                            !number.matches(Regex("[+]?[0-9]{7,15}"))) {
                            error = contactError
                            return@launch
                        }
                        attempted = launchDialer?.invoke(number) ?: runCatching {
                            context.startActivity(Intent(Intent.ACTION_DIAL, Uri.fromParts("tel", number, null)))
                        }.isSuccess
                        if (!attempted) error = contactError
                    } finally {
                        working = false
                    }
                }
            },
            modifier = Modifier.testTag("rideshareControlCall"), style = AppButtonStyle.Secondary, enabled = callable,
        )
        if (attempted) AppButton(
            text = appText("Подтвердить попытку звонка", "Шылтыратырға тырышыуҙы раҫлау"),
            onClick = {
                val epoch = call.epoch ?: return@AppButton
                working = true
                error = ""
                scope.launch {
                    try {
                        if (!isCurrent() || !ApiClient.isCurrentSession(owner)) return@launch
                        val result = BoardingApi.confirmControlCall(bookingId, epoch, owner)
                        if (!isCurrent() || !ApiClient.isCurrentSession(owner)) return@launch
                        result.onSuccess(onTerms).onFailure {
                            error = serverSaid(it, confirmError)
                            if (it is ApiException) terms.afterRefusal(it.detailCode, it.detail)?.let(onTerms)
                        }
                    } finally {
                        working = false
                    }
                }
            },
            modifier = Modifier.testTag("rideshareConfirmControlCall"), enabled = callable, loading = working,
        )
        if (error.isNotEmpty()) Text(error, style = CanonBody, color = CanonRed)
    }
}

internal fun LazyListScope.activeControlCallItem(
    bookingId: Int?,
    initial: NoShowTerms?,
    decisions: DriverDecisionUi?,
    isCurrent: () -> Boolean,
    onNoShow: () -> Unit,
) {
    val id = bookingId ?: return
    val stage = decisions ?: return
    val initialCall = initial?.controlCall ?: return
    if (initial.needsArriving) return
    item(key = "trip-control-call") {
        var terms by remember(id, initialCall.epoch, initialCall.started, initial.noShowAt) { mutableStateOf(initial) }
        val control = terms.controlCall ?: return@item
        if (terms.needsArriving) return@item
        val blocked = stage.blocked(id)
        if (!control.started) ControlCallAction(id, terms, blocked, { terms = it }, isCurrent)
        else {
            val open = rememberControlCallOpen(control.eligibleAtElapsedMs)
            Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                NoShowButton(
                    bookingId = id,
                    send = { stage.noShow(id) },
                    onSent = onNoShow,
                    onBoarded = {},
                    locked = blocked || !open,
                    onRefused = { failure -> terms.afterRefusal(failure.detailCode, failure.detail)?.let { terms = it } },
                )
                if (!open) NoShowWaitNote(terms.noShowAt)
            }
        }
    }
}
