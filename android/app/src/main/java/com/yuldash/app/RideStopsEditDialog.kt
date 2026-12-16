package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.editRideStops
import com.yuldash.app.data.getDriverRideForStopEdit
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

private enum class CabinetRideChange { Cancel, Terms, Stops }

@Composable
internal fun DriverRideCabinetActions(
    ride: Ride,
    onComplete: () -> Unit,
    onCancel: () -> Unit,
    onEditPrice: () -> Unit,
    onEditStops: () -> Unit,
) {
    val owner by ApiClient.sessionChanges.collectAsState()
    var review by remember(ride.id, owner) { mutableStateOf<CabinetRideChange?>(null) }
    fun applyChange(change: CabinetRideChange) = when (change) {
        CabinetRideChange.Cancel -> onCancel()
        CabinetRideChange.Terms -> onEditPrice()
        CabinetRideChange.Stops -> onEditStops()
    }
    fun beforeEdit(change: CabinetRideChange) {
        if (ride.seriesManaged) review = change else applyChange(change)
    }
    review?.let { change ->
        RideSeriesReviewDialog(ride, owner, onDismiss = { review = null }, onProceed = {
            review = null
            applyChange(change)
        })
    }
    Row(horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        OutlinedButton(onClick = onComplete, modifier = Modifier.weight(1f), shape = CanonFieldShape) {
            Text(
                appText("Завершить рейс", "Рейсты тамамлау"),
                color = CanonGreen2,
                fontWeight = FontWeight.Bold,
                fontSize = CanonCaption.fontSize,
            )
        }
        OutlinedButton(onClick = { beforeEdit(CabinetRideChange.Cancel) }, modifier = Modifier.weight(1f), shape = CanonFieldShape) {
            Text(
                appText("Снять поездку", "Сәфәрҙе алыу"),
                color = CanonRed,
                fontWeight = FontWeight.Bold,
                fontSize = CanonCaption.fontSize,
            )
        }
    }
    TextButton(
        onClick = { beforeEdit(CabinetRideChange.Terms) },
        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
        colors = ButtonDefaults.textButtonColors(contentColor = CanonGreen2),
    ) {
        Icon(Icons.Default.Edit, contentDescription = appText("Изменить поездку", "Сәфәрҙе үҙгәртеү"), modifier = Modifier.size(18.dp))
        Spacer(Modifier.width(CanonSpace.xs))
        Text(
            if (ride.seriesManaged) appText("Изменить рейс серии", "Теҙмәләге сәфәрҙе үҙгәртеү")
            else appText("Изменить цену и комментарий", "Хаҡ һәм аңлатма үҙгәртеү"),
            fontWeight = FontWeight.Bold,
            fontSize = CanonCaption.fontSize,
        )
    }
    ride.canEditStops?.let { allowed ->
        AppButton(
            text = appText("Изменить остановки", "Туҡталыштарҙы үҙгәртеү"),
            onClick = { beforeEdit(CabinetRideChange.Stops) },
            enabled = allowed,
            style = AppButtonStyle.Secondary,
        )
        if (!allowed) {
            Text(
                if (ride.hasDeparted) appText(
                    "Остановки можно изменить до выезда.",
                    "Туҡталыштарҙы юлға сыҡҡансы үҙгәртеп була.",
                ) else appText(
                    "Остановки можно изменить, пока нет действующих броней.",
                    "Актив брондар булмағанда туҡталыштарҙы үҙгәртеп була.",
                ),
                style = CanonCaption,
                color = CanonMuted,
            )
        }
    }
}

private enum class StopEditAction { Save, Confirm, Verify }
private data class StopDraft(val id: Int, val name: String, val price: String = "", val time: String = "")
private data class PendingStopEdit(
    val action: StopEditAction,
    val command: RideStopsEditCommand,
    val offers: Int = 0,
    val offersVersion: String? = null,
)

private val stopEditOffersVersion = Regex("[0-9a-f]{64}")

internal data class RideStopsEditCommand(
    val stops: List<String>,
    val prices: List<Int>,
    val minutes: List<Int>,
    val termsVersion: Long,
) {
    fun matches(ride: Ride) = stops == ride.waypoints &&
        stops.zip(prices, ::StopPrice) == ride.stopPrices && minutes == ride.stopBoardingMinutes
}

internal fun stopEditNeedsVerification(error: Throwable): Boolean {
    val refusal = error as? ApiException ?: return true
    return refusal.status == 0 || refusal.status == 401 || refusal.status >= 500 ||
        refusal.detailCode == "ride_terms_changed" || refusal.detailCode == "ride_stops_offers_changed"
}

private fun stopDrafts(ride: Ride): List<StopDraft> = ride.waypoints.mapIndexed { index, stop ->
    StopDraft(
        id = index, name = stop,
        price = ride.stopPrices.firstOrNull { it.stop == stop }?.price?.toString().orEmpty(),
        time = ride.stopBoardingMinutes.getOrNull(index)?.let { boardingTimeLabel(ride.departAtIso, it) }.orEmpty(),
    )
}

@Composable
internal fun RideStopsEditDialog(
    ride: Ride,
    onDismiss: () -> Unit,
    onSaved: (Ride) -> Unit,
) {
    val rideId = ride.id.toIntOrNull() ?: return
    val owner = remember(ride.id) { ApiClient.queueSessionGeneration() }
    val currentOwner by ApiClient.sessionChanges.collectAsState()
    LaunchedEffect(currentOwner) {
        if (!ApiClient.isCurrentSession(owner)) onDismiss()
    }
    if (currentOwner != owner) return

    val scope = rememberCoroutineScope()
    val language = LocalAppLanguage.current
    val stopErrors = rideStopErrorMessages()
    var base by remember(ride.id) { mutableStateOf(ride) }
    var rows by remember(ride.id) { mutableStateOf(stopDrafts(ride)) }
    var nextId by remember(ride.id) { mutableIntStateOf(ride.waypoints.size) }
    var separatePrices by remember(ride.id) { mutableStateOf(ride.stopPrices.isNotEmpty()) }
    var pending by remember(ride.id) { mutableStateOf<PendingStopEdit?>(null) }
    var busy by remember(ride.id) { mutableStateOf(false) }
    var note by remember(ride.id) { mutableStateOf<String?>(null) }

    val changedText = appText("Рейс изменился. Проверь остановки перед повторным сохранением.",
        "Рейс үҙгәрҙе. Ҡабат һаҡлар алдынан туҡталыштарҙы тикшер.")
    val unknownText = appText("Пока не удалось подтвердить сохранение. Проверь итог, когда появится связь.",
        "Әлегә һаҡлауҙы раҫлап булманы. Бәйләнеш булғас, һөҙөмтәне тикшер.")
    val networkText = appText("Не получилось сохранить остановки. Повтори.", "Туҡталыштарҙы һаҡлап булманы. Ҡабатла.")
    val offersUnavailable = appText("Не получилось сверить отклики. Повтори сохранение.",
        "Яуаптарҙы тикшереп булманы. Һаҡлауҙы ҡабатла.")
    val invalidPrices = appText("Цены остановок должны расти по порядку и быть меньше цены всего рейса.",
        "Туҡталыш хаҡы тәртип буйынса артырға һәм бөтә рейс хаҡынан кәм булырға тейеш.")
    val invalidTimes = boardingTimetableError()
    val departure = boardingTimeLabel(base.departAtIso)

    fun updateRow(index: Int, change: (StopDraft) -> StopDraft) {
        rows = rows.toMutableList().also { it[index] = change(it[index]) }
    }

    fun move(index: Int, step: Int) {
        rows = rows.toMutableList().apply { add(index + step, removeAt(index)) }
    }

    suspend fun command(): RideStopsEditCommand? {
        val active = rows.filter { it.name.isNotBlank() }
        val stops = resolveRideStops(active.map { it.name }, base.from, base.to, language)
        val prices = if (separatePrices && active.isNotEmpty()) {
            stopPricesInputValid(base.price, active.size, active.map { it.price })
                ?: run { note = invalidPrices; return null }
        } else emptyList()
        val times = boardingOffsets(departure, active.map { it.time })
            ?: run { note = invalidTimes; return null }
        return RideStopsEditCommand(stops, prices, times, base.termsVersion)
    }

    suspend fun verify(submitted: RideStopsEditCommand) {
        pending = PendingStopEdit(StopEditAction.Verify, submitted)
        val current = ApiClient.getDriverRideForStopEdit(rideId, owner).getOrNull()?.toUiRide()
        if (!ApiClient.isCurrentSession(owner)) return
        if (current == null) {
            note = unknownText
            return
        }
        pending = null
        if (submitted.matches(current)) {
            ApiClient.runIfCurrentSession(owner) { onSaved(current) }
        } else {
            base = current
            note = changedText
        }
    }

    fun run(action: StopEditAction) {
        if (busy || !ApiClient.isCurrentSession(owner)) return
        busy = true
        note = null
        scope.launch {
            try {
                val submitted = (if (action == StopEditAction.Save) command() else pending?.command) ?: return@launch
                if (action == StopEditAction.Verify) {
                    verify(submitted)
                    return@launch
                }
                val result = ApiClient.editRideStops(
                    rideId, submitted.stops, submitted.prices, submitted.minutes, submitted.termsVersion,
                    openOffersVersion = pending?.takeIf { action == StopEditAction.Confirm }?.offersVersion,
                    generation = owner,
                )
                if (!ApiClient.isCurrentSession(owner)) return@launch
                val updated = result.getOrNull()?.toUiRide()
                val error = result.exceptionOrNull()
                when {
                    updated != null && updated.id == ride.id && submitted.matches(updated) ->
                        ApiClient.runIfCurrentSession(owner) {
                            onSaved(updated.copy(seriesManaged = base.seriesManaged, hasBookings = base.hasBookings))
                        }
                    error is ApiException && error.detailCode == "ride_stops_offers_open" -> {
                        val version = (error.detail?.opt("open_offers_version") as? String)
                            ?.takeIf(stopEditOffersVersion::matches)
                        if (version == null) {
                            pending = null
                            note = offersUnavailable
                        } else {
                            pending = PendingStopEdit(
                                StopEditAction.Confirm, submitted, error.detail?.optInt("offers_count") ?: 0, version,
                            )
                            note = serverSaid(error, networkText)
                        }
                    }
                    error == null || stopEditNeedsVerification(error) -> verify(submitted)
                    else -> {
                        pending = null
                        note = serverSaid(error, networkText)
                    }
                }
            } catch (error: CancellationException) {
                throw error
            } catch (error: RideStopException) {
                note = stopErrors.getValue(error.problem)
            } catch (error: Exception) {
                note = serverSaid(error, networkText)
            } finally {
                busy = false
            }
        }
    }

    val pendingAction = pending?.action
    val pendingOffers = pending?.offers ?: 0
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        containerColor = CanonSurface,
        shape = CanonCardShape,
        title = { Text(appText("Изменить остановки", "Туҡталыштарҙы үҙгәртеү"), style = CanonTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
                if (busy) LinearProgressIndicator(Modifier.fillMaxWidth(), color = CanonGreen2)
                if (!busy && pendingAction == null) {
                    if (rows.isEmpty()) Text(appText("Добавь остановку по пути.", "Юл ыңғайындағы туҡталышты өҫтә."),
                        style = CanonCaption, color = CanonMuted)
                    rows.forEachIndexed { index, row ->
                        key(row.id) {
                            Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                                StopSuggestField(row.name, { name -> updateRow(index) { it.copy(name = name) } },
                                    listOf(base.from, base.to))
                                if (separatePrices) OutlinedTextField(
                                    value = row.price,
                                    onValueChange = { value -> updateRow(index) { it.copy(price = value.filter(Char::isDigit).take(6)) } },
                                    label = { Text(appText("Цена до остановки, ₽", "Туҡталышҡа тиклем хаҡ, ₽")) },
                                    singleLine = true,
                                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                                    shape = CanonFieldShape,
                                    modifier = Modifier.fillMaxWidth(),
                                )
                                if (rows.size > 1) Row(horizontalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                                    if (index > 0) TextButton(onClick = { move(index, -1) }, modifier = Modifier.heightIn(min = 48.dp)) {
                                        Text(appText("Выше", "Өҫкә"), style = CanonButton)
                                    }
                                    if (index < rows.lastIndex) TextButton(onClick = { move(index, 1) }, modifier = Modifier.heightIn(min = 48.dp)) {
                                        Text(appText("Ниже", "Аҫҡа"), style = CanonButton)
                                    }
                                }
                                TextButton(onClick = { rows = rows.toMutableList().apply { removeAt(index) } },
                                    modifier = Modifier.heightIn(min = 48.dp)) {
                                    Text(appText("Убрать остановку", "Туҡталышты алып ташлау"), style = CanonButton)
                                }
                            }
                        }
                    }
                    if (rows.size < MAX_RIDE_STOPS) TextButton(onClick = { rows = rows + StopDraft(nextId++, "") },
                        modifier = Modifier.heightIn(min = 48.dp)) {
                        Text(appText("Добавить остановку", "Туҡталыш өҫтәү"), style = CanonButton)
                    }
                    if (rows.isNotEmpty()) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Checkbox(checked = separatePrices, onCheckedChange = { separatePrices = it })
                            Text(appText("Назначить цены остановок", "Туҡталыш хаҡтарын билдәләү"), style = CanonBody)
                        }
                        RideTimetableEditor(rows.map { it.name }, departure, rows.map { it.time }) { times ->
                            rows = rows.mapIndexed { index, row -> row.copy(time = times.getOrNull(index).orEmpty()) }
                        }
                    }
                }
                AnimatedVisibility(note != null) {
                    Text(note.orEmpty(), style = CanonCaption, color = CanonMuted)
                }
                if (pendingAction == StopEditAction.Confirm && pendingOffers > 0) {
                    Text(appText("Открытых откликов — $pendingOffers.", "Асыҡ яуаптар һаны — $pendingOffers."),
                        style = CanonCaption, color = CanonMuted)
                }
                if (base != ride && pendingAction == null) {
                    Text(base.waypoints.joinToString(" → ").ifBlank { appText("Без остановок", "Туҡталышһыҙ") },
                        style = CanonCaption, color = CanonMuted)
                }
            }
        },
        confirmButton = {
            val action = pendingAction ?: StopEditAction.Save
            TextButton(onClick = { run(action) }, enabled = !busy,
                modifier = Modifier.heightIn(min = 48.dp)) {
                Text(when (action) {
                    StopEditAction.Save -> appText("Сохранить", "Һаҡлау")
                    StopEditAction.Confirm -> appText("Закрыть отклики и сохранить", "Яуаптарҙы ябырға һәм һаҡларға")
                    StopEditAction.Verify -> appText("Проверить сохранение", "Һаҡлауҙы тикшереү")
                }, style = CanonButton)
            }
        },
        dismissButton = {
            TextButton(onClick = {
                if (pendingAction == StopEditAction.Confirm) { pending = null; note = null }
                else onDismiss()
            }, enabled = !busy, modifier = Modifier.heightIn(min = 48.dp)) {
                Text(if (pendingAction == StopEditAction.Confirm) appText("Вернуться к правке", "Үҙгәртеүгә ҡайтыу")
                    else appText("Отмена", "Кире алыу"), style = CanonButton)
            }
        },
    )
}
