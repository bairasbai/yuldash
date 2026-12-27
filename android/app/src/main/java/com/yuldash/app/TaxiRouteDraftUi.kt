package com.yuldash.app

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.Saver
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import com.yandex.mapkit.geometry.Point
import com.yuldash.app.data.*
import kotlinx.coroutines.delay
import org.json.JSONArray

// Два выбора одного пина — разные запросы. Каждая точка владеет своей подписью.
internal class TaxiPinLabel(private val generation: Long) {
    private var revision = 0L
    fun invalidate() { revision++ }

    fun request(applyLabel: (String) -> Unit): (String) -> Unit {
        val selected = ++revision
        return { address ->
            if (selected == revision && address.isNotBlank() && ApiClient.isCurrentSession(generation)) {
                applyLabel(address)
            }
        }
    }
}

internal val InstantPointStateSaver = Saver<MutableState<Point?>, DoubleArray>(
    save = { state -> state.value?.let { doubleArrayOf(it.latitude, it.longitude) } ?: doubleArrayOf() },
    restore = { saved -> mutableStateOf(saved.takeIf { it.size == 2 }?.let { Point(it[0], it[1]) }) },
)

internal val TaxiStopsSaver = Saver<List<TaxiStop>, String>(
    save = { stops -> JSONArray().also { a -> stops.forEach { a.put(it.draftPoint()) } }.toString() },
    restore = { raw -> runCatching {
        val array = JSONArray(raw)
        require(array.length() <= InstantStopsMax)
        List(array.length()) { array.getJSONArray(it).draftStop() }
    }.getOrNull() },
)

internal fun TaxiStop.mapPoint() = Point(lat, lng)
internal fun Point.draftStop(text: String) = TaxiStop(latitude, longitude, text)

@Composable
internal fun taxiDraftTimeExpired(time: Long?): Boolean {
    var expired by remember(time) { mutableStateOf(time != null && time <= System.currentTimeMillis()) }
    LaunchedEffect(time) {
        if (time != null) {
            delay((time - System.currentTimeMillis()).coerceAtLeast(0L))
            expired = true
        }
    }
    return expired
}

@Composable
internal fun TaxiDraftRow(checked: Boolean, restored: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().toggleable(checked, role = Role.Switch, onValueChange = onChange)
            .padding(CanonSpace.md),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f).padding(end = CanonSpace.sm)) {
            Text(appText("Сохранять черновик на этом устройстве", "Ҡараламаны ошо ҡоролмала һаҡларға"),
                style = CanonBody, color = CanonText)
            Text(if (restored && checked) appText("Черновик восстановлен. Проверь маршрут.", "Ҡаралама тергеҙелде. Маршрутты тикшер.")
                else appText("Адреса и параметры на 24 часа. Выключи, чтобы удалить.",
                    "Адрестар һәм көйләүҙәр 24 сәғәткә. Юйыу өсөн һүндер."),
                style = CanonCaption, color = CanonMutedStrong)
        }
        Switch(checked = checked, onCheckedChange = null)
    }
}

/** Отдельный ключ saveable-состояния каждой формы, включая после отправки. */
@Composable
internal fun TaxiDraftOwner(generation: Long, content: @Composable (TaxiDraftStore?) -> Unit) {
    val draft = remember(generation) { ApiClient.taxiDraft(generation) }
    key(draft?.revision) { content(draft) }
}
