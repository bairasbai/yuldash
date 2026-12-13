package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.CommandIntent
import com.yuldash.app.data.MeetingPointApi
import com.yuldash.app.data.SavedShortfallCover
import com.yuldash.app.data.ShortfallCoverApi
import com.yuldash.app.data.ShortfallCoverPreview
import com.yuldash.app.data.ShortfallCoverReceipt
import com.yuldash.app.data.ShortfallCoverResult
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal class ShortfallCoverSection(
    val hasChoice: Boolean,
    val working: Boolean,
    val content: @Composable () -> Unit,
)

@Composable
internal fun rememberShortfallCoverConsent(
    bookingId: Int,
    generation: Long,
    authorized: Boolean,
    advertised: Boolean,
    enabled: Boolean,
    isCurrent: () -> Boolean,
    onChanged: () -> Unit,
): ShortfallCoverSection {
    val scope = rememberCoroutineScope()
    val currentParent by rememberUpdatedState(isCurrent)
    val canLoad by rememberUpdatedState(advertised && authorized)
    val mayAct by rememberUpdatedState(enabled && authorized)
    val changed by rememberUpdatedState(onChanged)
    fun current() = scope.isActive && currentParent() && ApiClient.isCurrentSession(generation)

    var preview by remember { mutableStateOf<ShortfallCoverPreview?>(null) }
    var picked by remember { mutableStateOf<ShortfallCoverPreview?>(null) }
    var saved by remember { mutableStateOf<SavedShortfallCover?>(null) }
    var receipt by remember { mutableStateOf<ShortfallCoverReceipt?>(null) }
    var restored by remember { mutableStateOf(false) }
    var refreshing by remember { mutableStateOf(false) }
    var working by remember { mutableStateOf(false) }
    var unseen by remember { mutableStateOf(false) }
    var previewIssue by remember { mutableStateOf(false) }
    var consentIssue by remember { mutableStateOf(false) }
    var conditionChanged by remember { mutableStateOf(false) }

    suspend fun refreshPreview() {
        preview = null
        picked = null
        previewIssue = false
        if (!current() || !canLoad) return
        refreshing = true
        try {
            val reply = ShortfallCoverApi.preview(bookingId, generation)
            if (current() && canLoad) {
                preview = reply.getOrNull()
                previewIssue = reply.isFailure
            }
        } finally {
            refreshing = false
        }
    }

    fun observe(reference: SavedShortfallCover, response: Result<ShortfallCoverResult>) {
        if (!current()) return
        unseen = false
        val result = response.getOrNull()
        consentIssue = result == null || result == ShortfallCoverResult.Unseen ||
            (result is ShortfallCoverResult.Refused && result.state == CommandIntent.State.Applied)
        when (result) {
            ShortfallCoverResult.Unseen -> unseen = true
            is ShortfallCoverResult.Applied -> {
                receipt = result.receipt
                saved = reference.copy(slot = reference.slot.copy(state = CommandIntent.State.Applied))
            }
            is ShortfallCoverResult.Refused -> {
                saved = reference.copy(slot = reference.slot.copy(state = result.state))
                conditionChanged = result.state == CommandIntent.State.Rejected
            }
            null -> Unit
        }
    }

    suspend fun restore() {
        restored = false
        consentIssue = false
        val loaded = ShortfallCoverApi.saved(bookingId, generation)
        if (!current()) return
        if (loaded.isFailure) {
            consentIssue = true
            return
        }
        val prior = loaded.getOrNull()
        saved = prior
        if (prior != null && prior.slot.state in setOf(CommandIntent.State.Unknown, CommandIntent.State.Applied)) {
            observe(prior, ShortfallCoverApi.check(prior, generation))
        }
        if (current()) restored = true
    }

    LaunchedEffect(authorized) {
        if (authorized && current() && !restored) restore()
    }

    LaunchedEffect(advertised, authorized) {
        refreshPreview()
    }

    fun submit(chosen: ShortfallCoverPreview, repeat: Boolean) {
        if (!current() || !mayAct || !canLoad || working || refreshing || chosen != preview || !restored) return
        val prior = saved
        if (repeat) {
            if (!unseen || prior?.canRetry(chosen) != true) return
        } else if (prior?.slot?.state == CommandIntent.State.Unknown || receipt?.preview?.termsKey == chosen.termsKey) return
        working = true
        picked = null
        conditionChanged = false
        scope.launch {
            try {
                if (!current()) return@launch
                if (repeat && prior != null) {
                    observe(prior, ShortfallCoverApi.check(prior, generation))
                    if (!current() || !unseen) return@launch
                }
                val capability = MeetingPointApi.detour(bookingId, generation)
                if (!current()) return@launch
                if (capability.isFailure) {
                    consentIssue = true
                    return@launch
                }
                val fresh = if (canLoad && capability.getOrNull()?.shortfallCoverConsentEnabled == true) {
                    ShortfallCoverApi.preview(bookingId, generation)
                } else Result.success(null)
                if (!current() || !mayAct || !canLoad) return@launch
                preview = fresh.getOrNull()
                if (fresh.isFailure || preview != chosen) {
                    consentIssue = fresh.isFailure
                    conditionChanged = fresh.isSuccess
                    return@launch
                }
                val prepared = if (repeat && prior != null) Result.success(prior)
                else ShortfallCoverApi.reserve(bookingId, chosen, generation)
                if (!current()) return@launch
                val reference = prepared.getOrNull()
                if (reference == null) {
                    consentIssue = true
                    restore()
                    return@launch
                }
                saved = reference
                unseen = false
                val response = ShortfallCoverApi.send(reference, chosen, generation) { current() && mayAct && canLoad }
                observe(reference, response)
                if (current() && response.getOrNull() is ShortfallCoverResult.Applied) changed()
            } finally {
                working = false
            }
        }
    }

    fun checkAgain() {
        if (working || refreshing || !current() || !mayAct) return
        working = true
        scope.launch {
            try {
                if (!restored || saved?.slot?.state in setOf(CommandIntent.State.Unknown, CommandIntent.State.Applied)) restore()
                if (current() && canLoad) refreshPreview()
            } finally {
                working = false
            }
        }
    }

    fun closeAttempt(reference: SavedShortfallCover) {
        if (working || refreshing || !current() || !mayAct || !unseen || reference.canRetry(preview)) return
        working = true
        scope.launch {
            try {
                val response = ShortfallCoverApi.close(reference, generation) { current() && mayAct }
                observe(reference, response)
                if (current() && canLoad) refreshPreview()
            } finally {
                working = false
            }
        }
    }

    val pending = saved?.takeIf { it.slot.state == CommandIntent.State.Unknown }
    val approved = receipt
    val acceptedKey = saved?.takeIf { it.slot.state == CommandIntent.State.Applied }?.termsKey
    val offer = preview?.takeIf { advertised && authorized && restored && pending == null &&
        it.termsKey != approved?.preview?.termsKey && it.termsKey != acceptedKey }
    val selected = picked?.takeIf { it == offer }
    val showProgress = (advertised || pending != null) && (refreshing || working)
    val showIssue = advertised && (previewIssue || conditionChanged) || consentIssue
    if (selected != null && authorized) {
        ShortfallCoverConsentDialog(selected, enabled = enabled && !working, onDismiss = { picked = null },
            onConfirm = { submit(selected, repeat = false) })
    }

    val status = Modifier.semantics { liveRegion = LiveRegionMode.Polite }
    return ShortfallCoverSection(advertised && (offer != null || showProgress || showIssue), working) {
        if (authorized) {
            if (showProgress) {
                Text(appText("Проверяем условия заезда…", "Өҫтәмә инеү шарттарын тикшерәбеҙ…"),
                    style = CanonCaption, color = CanonMuted)
            }
            approved?.let {
                Text(appText("Согласие сохранено", "Ризалыҡ һаҡланды") + " · " + shortfallCoverFare(it.preview),
                    modifier = status, style = CanonBodyStrong, color = CanonText)
            }
            offer?.let {
                AppButton(text = appText("Полный вклад за заезд", "Өҫтәмә инеү өсөн тулы өлөш"),
                    style = AppButtonStyle.Secondary, enabled = enabled && !working && !refreshing,
                    onClick = { if (current() && canLoad) picked = it })
            }
            if (showIssue) {
                val message = if (conditionChanged && !consentIssue)
                    appText("Условия заезда изменились", "Өҫтәмә инеү шарттары үҙгәрҙе")
                else appText("Не получилось проверить согласие", "Ризалыҡты тикшереп булманы")
                Text(message, modifier = status, style = CanonCaption, color = CanonText)
            }
            if (showIssue || pending != null) {
                AppButton(text = appText("Проверить ещё раз", "Тағы бер тикшерергә"),
                    style = AppButtonStyle.Secondary, enabled = enabled && !working && !refreshing, onClick = ::checkAgain)
            }
            if (unseen && pending != null) {
                val previous = preview
                if (advertised && previous != null && pending.canRetry(previous)) {
                    AppButton(text = appText("Повторить отправку", "Яңынан ебәреү"),
                        style = AppButtonStyle.Secondary, enabled = enabled && !working && !refreshing,
                        onClick = { submit(previous, repeat = true) })
                } else {
                    AppButton(text = appText("Закрыть попытку", "Маташыуҙы ябыу"),
                        style = AppButtonStyle.Secondary, enabled = enabled && !working && !refreshing,
                        onClick = { closeAttempt(pending) })
                }
            }
        }
    }
}

private fun shortfallCoverFare(preview: ShortfallCoverPreview) = kopToRub(rideshareRubToKop(preview.totalRubles.toLong()))

@Composable
private fun ShortfallCoverConsentDialog(
    preview: ShortfallCoverPreview, enabled: Boolean, onDismiss: () -> Unit, onConfirm: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(appText("Полный вклад за заезд", "Өҫтәмә инеү өсөн тулы өлөш"), style = CanonBodyStrong) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                val sides = ArrayList<String>(preview.sides.size)
                for (side in preview.sides) sides.add(detourOwnerKindText(side))
                Text(sides.joinToString(" · "), style = CanonCaption, color = CanonMuted)
                Text(shortfallCoverFare(preview), style = CanonBodyStrong, color = CanonText)
            }
        },
        confirmButton = {
            TextButton(enabled = enabled, onClick = onConfirm) { Text(appText("Согласиться", "Ризалашырға")) }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text(appText("Отмена", "Баш тартыу")) }
        },
    )
}
