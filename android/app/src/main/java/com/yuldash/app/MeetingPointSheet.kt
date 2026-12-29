package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Map
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.hideFromAccessibility
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.yuldash.app.data.MeetingPointInput

/** Шторка выбора точки: ориентиры села (курируемые), «На карте» (пин в центре), пояснение. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun MeetingPointSheet(
    city: String,
    title: String,
    initial: MeetingPointInput?,
    onDone: (MeetingPointInput) -> Unit,
    onDismiss: () -> Unit,
    busy: Boolean = false,
    error: String? = null,
    detourFallback: String? = null,
    isCurrent: () -> Boolean = { true },
    allowSubmit: Boolean = true,
) {
    var lat by rememberMeetingInput(city, detourFallback == null) { mutableStateOf(initial?.lat) }
    var lng by rememberMeetingInput(city, detourFallback == null) { mutableStateOf(initial?.lng) }
    var landmarkId by rememberMeetingInput(city, detourFallback == null) { mutableStateOf(initial?.landmarkId) }
    var landmarkTitle by rememberMeetingInput(city, detourFallback == null) { mutableStateOf(initial?.landmarkTitle ?: "") }
    var note by rememberMeetingInput(city, detourFallback == null) { mutableStateOf(initial?.note ?: "") }
    var showMap by rememberMeetingInput(city, detourFallback == null) { mutableStateOf(false) }
    val isBa = LocalAppLanguage.current == AppLanguage.Ba

    if (showMap && isCurrent()) {
        val picker: @Composable () -> Unit = {
            PickupPickerOverlay(
                initial = lat?.let { la -> lng?.let { lg -> com.yandex.mapkit.geometry.Point(la, lg) } },
                onConfirm = { la, lg ->
                    if (isCurrent()) {
                        lat = la; lng = lg; landmarkId = null; landmarkTitle = ""; showMap = false
                    }
                },
                onDismiss = { showMap = false },
                hint = title,
            )
        }
        if (detourFallback == null) picker()
        else Dialog(onDismissRequest = { showMap = false }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
            TripAuthorityContent(isCurrent, picker)
        }
        return
    }
    AppModalBottomSheet(
        onDismissRequest = { if (!busy) onDismiss() },
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
    ) {
        if (!isCurrent()) {
            Text(appText("Обновляем заезд…", "Өҫтәмә инеүҙе яңыртабыҙ…"),
                Modifier.padding(CanonSpace.lg), style = CanonCaption, color = CanonMuted)
            return@AppModalBottomSheet
        }
        val authority = if (detourFallback != null) Modifier.tripAuthorityDraw(isCurrent) else Modifier
        Column(
            authority.fillMaxWidth().verticalScroll(rememberScrollState()).imePadding().padding(CanonSpace.lg),
            verticalArrangement = Arrangement.spacedBy(CanonSpace.md),
        ) {
            Text(
                title,
                modifier = Modifier.semantics {
                    liveRegion = LiveRegionMode.Polite
                    if (error != null) stateDescription = error
                },
                style = CanonTitle,
                color = CanonText,
            )
            error?.let {
                Text(
                    it,
                    modifier = Modifier.semantics { hideFromAccessibility() },
                    style = CanonCaption,
                    color = CanonText,
                )
            }
            detourFallback?.let { stop ->
                val label = appText("Запасная остановка", "Запас туҡталыш")
                Text("$label · $stop", style = CanonBody, color = CanonText)
            }
            Text(
                appText("Выбери ориентир или поставь точку на карте", "Билгеле урын һайла йәки картаға нөктә ҡуй"),
                style = CanonCaption, color = CanonMuted,
            )
            PickupSuggestionChips(city = city, selectedId = landmarkId, enabled = !busy) { p ->
                if (!busy && isCurrent()) {
                    landmarkId = p.id; landmarkTitle = if (isBa) p.titleBa.ifBlank { p.titleRu } else p.titleRu
                    lat = null; lng = null   // координаты возьмутся у ориентира на сервере
                }
            }
            AppButton(
                text = appText("На карте", "Картала"), onClick = { if (isCurrent()) showMap = true }, enabled = !busy,
                style = AppButtonStyle.Secondary, icon = Icons.Default.Map,
            )
            OutlinedTextField(
                value = note, onValueChange = { if (isCurrent()) note = it.take(120) },
                label = { Text(appText("Пояснение: ворота, подъезд, что рядом", "Аңлатма: ҡапҡа, инеү урыны, янында нимә")) },
                modifier = Modifier.fillMaxWidth(), shape = CanonFieldShape, maxLines = 2, enabled = !busy,
            )
            AnimatedVisibility(visible = detourFallback == null && (lat != null || landmarkId != null || note.isNotBlank())) {
                TextButton(
                    onClick = { if (allowSubmit && isCurrent()) onDone(MeetingPointInput(clear = true)) },
                    enabled = !busy && allowSubmit,
                    modifier = Modifier.heightIn(min = 48.dp),
                ) { Text(appText("Убрать место", "Урынды алып ташлау"), color = CanonMuted) }
            }
            AppButton(
                text = if (detourFallback == null) appText("Готово", "Әҙер")
                else appText("Предложить заезд", "Өҫтәмә инеү тәҡдим итеү"),
                enabled = !busy && allowSubmit && (detourFallback == null || landmarkId != null || (lat != null && lng != null)),
                loading = busy,
                onClick = {
                    if (allowSubmit && isCurrent()) {
                        onDone(MeetingPointInput(lat = lat, lng = lng, note = note.trim(),
                                                 landmarkId = landmarkId, landmarkTitle = landmarkTitle))
                    }
                },
            )
        }
    }
}

@Composable
private fun <T> rememberMeetingInput(city: String, saveable: Boolean, init: () -> MutableState<T>): MutableState<T> =
    if (saveable) rememberSaveable(city, init = init) else remember(city, calculation = init)
