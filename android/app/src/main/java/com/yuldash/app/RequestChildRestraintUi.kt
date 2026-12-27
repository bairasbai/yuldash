package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ChildRestraintCount
import com.yuldash.app.data.canRequestChildRestraintOffer

internal enum class RequestRestraintState { Loading, Enabled, Disabled, Failed }
internal data class RequestRestraintCapability(val state: RequestRestraintState, val retry: () -> Unit)

@Composable
internal fun rememberRequestRestraintCapability(owner: Long): RequestRestraintCapability {
    var attempt by remember(owner) { mutableStateOf(0) }
    var state by remember(owner, attempt) { mutableStateOf(RequestRestraintState.Loading) }
    LaunchedEffect(owner, attempt) {
        val capability = ApiClient.canRequestChildRestraintOffer(owner)
        if (ApiClient.isCurrentSession(owner)) state = capability.fold(
            { enabled -> if (enabled) RequestRestraintState.Enabled else RequestRestraintState.Disabled },
            { RequestRestraintState.Failed },
        )
    }
    return RequestRestraintCapability(state) { attempt++ }
}

@Composable
internal fun RequestRestraintStatus(capability: RequestRestraintCapability) {
    val message = when (capability.state) {
        RequestRestraintState.Enabled -> return
        RequestRestraintState.Loading -> appText("Проверяем доступность запроса кресла…", "Ултырғыс һорау мөмкинлеген тикшерәбеҙ…")
        RequestRestraintState.Disabled -> appText("Запрос устройств водителя пока недоступен.", "Йөрөтөүсенең ҡулайламаларын һорау әлегә мөмкин түгел.")
        RequestRestraintState.Failed -> appText("Не удалось проверить запрос кресла.", "Ултырғыс һорауын тикшереп булманы.")
    }
    Text(message, style = CanonCaption, color = CanonMuted)
    if (capability.state == RequestRestraintState.Failed) {
        TextButton(onClick = capability.retry) { Text(appText("Повторить проверку", "Ҡабат тикшерергә")) }
    }
}

internal fun ChildRestraintCount.validForRequest(travelers: Int): Boolean =
    fits(ChildRestraintCount(ChildRestraintCount.MaxPerKind, ChildRestraintCount.MaxPerKind), travelers)

@Composable
internal fun RequestChildRestraintFields(
    selected: Boolean, count: ChildRestraintCount, travelers: Int, enabled: Boolean,
    onSelectedChange: (Boolean) -> Unit, onCountChange: (ChildRestraintCount) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        RequestRestraintCheckbox(selected, enabled,
            appText("Нужны кресла или бустеры водителя", "Йөрөтөүсенең ултырғыстары йәки бустерҙары кәрәк"),
            onSelectedChange)
        if (selected) {
            val max = ChildRestraintCount.MaxPerKind
            ChildRestraintCounters(count, ChildRestraintCount(max, max), travelers, enabled, onCountChange)
            if (!count.validForRequest(travelers)) Text(
                appText("Укажи хотя бы одно устройство, не больше числа пассажиров.",
                    "Кәмендә бер ҡоролма күрһәт. Ҡоролмалар һаны юлсылар һанынан артмаһын."),
                style = CanonCaption, color = CanonMuted,
            )
        }
    }
}

@Composable
internal fun RequestRestraintCheckbox(
    checked: Boolean, enabled: Boolean, label: String, onChange: (Boolean) -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp)
            .toggleable(value = checked, enabled = enabled, role = Role.Checkbox, onValueChange = onChange),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(checked, onCheckedChange = null, enabled = enabled,
            colors = CheckboxDefaults.colors(checkedColor = CanonGreen2))
        Text(label, style = CanonBody, color = CanonText)
    }
}

@Composable
internal fun legacyRequestChildRestraintText(): String = appText(
    "В заявке нет количества кресел и бустеров. Пассажиру нужно уточнить запрос.",
    "Заявкала ултырғыстар һәм бустерҙар һаны юҡ. Юлсыға һорауҙы аныҡларға кәрәк.",
)

@Composable
internal fun ResponseChildRestraintNote(response: com.yuldash.app.data.ResponseDto) {
    val count = response.childRestraintRequest
    if (!response.childSeat && count == null) return
    if (count == null) {
        Text(legacyRequestChildRestraintText(), style = CanonCaption, color = CanonMuted)
    } else if (response.childRestraintConfirmed && response.rideId != null) {
        Text(
            appText("Водитель подтвердил кресла и бустеры", "Йөрөтөүсе ултырғыстарҙы һәм бустерҙарҙы раҫланы"),
            style = CanonBody, color = CanonText,
        )
        ChildRestraintCountsText(count)
    } else {
        Text(
            appText(
                "Водитель ещё не подтвердил кресла и бустеры.",
                "Йөрөтөүсе ултырғыстарҙы һәм бустерҙарҙы әле раҫламаны.",
            ),
            style = CanonCaption, color = CanonMuted,
        )
    }
}
