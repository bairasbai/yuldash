package com.yuldash.app

import android.widget.Toast
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material.icons.filled.NearMe
import androidx.compose.material3.Scaffold
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ChildRestraintCount
import com.yuldash.app.data.RequestWheelchairType
import com.yuldash.app.data.isPassengerRequestCategory
import kotlinx.coroutines.launch

@Composable
internal fun CreatePassengerRequestScreen(
    onBack: () -> Unit,
    onCreateRequest: (LocalRequest) -> Unit,
    onMyTrips: () -> Unit = onBack,
) {
    val submitOwner = remember { ApiClient.queueSessionGeneration() }
    var from by remember { mutableStateOf("") }
    var to by remember { mutableStateOf("") }
    var time by remember { mutableStateOf("") }
    var seats by remember { mutableStateOf("1") }
    var category by remember { mutableStateOf("regular") }
    var price by remember { mutableStateOf("") }
    var comment by remember { mutableStateOf("") }
    // Условия/предпочтения пассажира — водитель видит и подбирает подходящую поездку.
    var womenOnly by remember { mutableStateOf(false) }
    var childSeat by remember(submitOwner) { mutableStateOf(false) }
    var childRestraintCount by remember(submitOwner) { mutableStateOf(ChildRestraintCount.Empty) }
    var pets by remember { mutableStateOf(false) }
    var wheelchairType by remember(submitOwner) { mutableStateOf<RequestWheelchairType?>(null) }
    var baggage by remember { mutableStateOf(false) }
    var nonSmoking by remember { mutableStateOf(false) }
    var airConditioner by remember { mutableStateOf(false) }
    var onlyTrusted by remember { mutableStateOf(false) }   // «только для своих» (L3)
    val features = rememberFeatures()
    val categories = requestCategories(features)
    val restraintCapability = rememberRequestRestraintCapability(submitOwner)
    val childRestraintCategory = category == "regular" || category == "kids"
    val offeredWheelchairType = wheelchairType.takeIf { isPassengerRequestCategory(category) }
    val canRequestChildRestraint = restraintCapability.state == RequestRestraintState.Enabled && childRestraintCategory
    val requestTravelers = seats.toIntOrNull() ?: 1
    val childRestraintReady = !canRequestChildRestraint || !childSeat || childRestraintCount.validForRequest(requestTravelers)
    LaunchedEffect(features) {
        if (rideCategoryClosed(category, features)) categories.firstOrNull()?.let { category = it.first }
    }
    val selectedCategoryText = (categories.firstOrNull { it.first == category } ?: categories.firstOrNull())?.second?.text().orEmpty()
    val waitingStatus = appText("ждём отклики", "яуаптар көтәбеҙ")
    val invalidTime = appText("Выбери дату и время заново", "Дата менән ваҡытты яңынан һайла")
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val sendError = appText("Не получилось отправить. Проверь сеть и повтори.", "Ебәреп булманы. Интернетте тикшереп ҡабатла.")
    var submitting by remember { mutableStateOf(false) }
    // F14: выбранная точка сбора из подсказок (у заявки нет своей pickup-колонки — ориентир кладём в комментарий,
    // id пополняет справочник). null = не выбрано / ручной ввод.
    var pickupPointId by remember { mutableStateOf<Int?>(null) }
    var pickupLabel by remember { mutableStateOf("") }
    val isBa = LocalAppLanguage.current == AppLanguage.Ba
    val meetPrefix = appText("Точка сбора", "Йыйылыу нөктәһе")

    if (categories.isEmpty()) {
        ComingSoonScreen(ComingSoonKind.Rides, onBack, onMyTrips)
        return
    }
    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Создать заявку", "Заявка булдырыу"), onBack) }) { padding ->
        CreatePassengerRequestContent(
            from = from, to = to, time = time, seats = seats, category = category, price = price,
            comment = comment, categories = categories, selectedCategoryText = selectedCategoryText,
            womenOnly = womenOnly, childSeat = childSeat, pets = pets,
            baggage = baggage, nonSmoking = nonSmoking, airConditioner = airConditioner,
            onlyTrusted = onlyTrusted,
            pickupLabel = pickupLabel,
            loading = submitting,
            childRestraintFields = if (childRestraintCategory) ({
                if (canRequestChildRestraint) {
                    RequestChildRestraintFields(childSeat, childRestraintCount, requestTravelers, !submitting,
                        { childSeat = it }, { childRestraintCount = it })
                } else RequestRestraintStatus(restraintCapability)
            }) else null,
            showLegacyChildSeat = false,
            childRestraintReady = childRestraintReady,
            wheelchairFields = if (isPassengerRequestCategory(category)) ({
                RequestWheelchairFields(wheelchairType, !submitting, { wheelchairType = it })
            }) else null,
            onCategoryChange = { category = it }, onSeatsChange = { seats = it }, onPriceChange = { price = it },
            onCommentChange = { comment = it }, onTimeChange = { time = it },
            onWomenOnlyChange = { womenOnly = it }, onChildSeatChange = { childSeat = it },
            onPetsChange = { pets = it },
            onBaggageChange = { baggage = it }, onNonSmokingChange = { nonSmoking = it },
            onAirConditionerChange = { airConditioner = it },
            onOnlyTrustedChange = { onlyTrusted = it },
            onSubmit = {
                if (submitting || !ApiClient.isCurrentSession(submitOwner) || rideCategoryClosed(category) || !childRestraintReady) return@CreatePassengerRequestContent
                val requestedRestraints = childRestraintCount.takeIf { canRequestChildRestraint && childSeat }
                val (apiCat, withKids) = when (category) {
                    "urgent" -> "urgent" to false
                    "parcel" -> "parcel" to false
                    "cargo" -> "cargo" to false
                    "kids" -> "regular" to true
                    else -> "regular" to false
                }
                val priceVal = price.toIntOrNull()
                val desiredIso = passengerRequestDepartureIso(time)
                if (time.isNotBlank() && desiredIso == null) {
                    Toast.makeText(context, invalidTime, Toast.LENGTH_LONG).show()
                    return@CreatePassengerRequestContent
                }
                submitting = true
                scope.launch {
                    if (!ApiClient.isCurrentSession(submitOwner)) return@launch
                    // Ждём ответ сервера: «создано» показываем только при реальном успехе POST.
                    // F14: если выбрана точка сбора — добавляем ориентир в комментарий (у заявки нет pickup-поля),
                    // чтобы водитель видел «где встречаемся»; pickupPointId пополняет справочник.
                    val commentWithPickup = if (pickupLabel.isNotBlank())
                        listOf("$meetPrefix: $pickupLabel", comment.trim()).filter { it.isNotBlank() }.joinToString("\n")
                    else comment.trim()
                    ApiClient.createRequest(
                        from.trim(), to.trim(),
                        requestTravelers,
                        apiCat, withKids, commentWithPickup, priceVal,
                        desiredAt = desiredIso,
                        womenOnly = womenOnly, pets = pets,
                        nonSmoking = nonSmoking,
                        wheelchairType = offeredWheelchairType,
                        airConditioner = airConditioner, baggage = baggage,
                        onlyTrusted = onlyTrusted,
                        pickupPointId = pickupPointId,
                        expectedGeneration = submitOwner,
                        childRestraintRequest = requestedRestraints,
                    )
                        .onSuccess { newId ->
                            if (!ApiClient.isCurrentSession(submitOwner)) return@onSuccess
                            onCreateRequest(
                                LocalRequest(
                                    title = selectedCategoryText,
                                    route = "$from → $to",
                                    time = time,
                                    passenger = (ApiClient.cachedName() ?: "Я"),
                                    status = waitingStatus,
                                    price = priceVal ?: 0,
                                    trustedContact = comment.ifBlank { null },
                                    serverId = newId,   // сразу с id → кнопка «Отменить» без ожидания reload
                                    seats = requestTravelers,
                                    canRequestChildRestraint = apiCat == "regular",
                                    childSeat = requestedRestraints != null,
                                    childRestraintRequest = requestedRestraints,
                                    wheelchairType = offeredWheelchairType,
                                    wheelchair = offeredWheelchairType != null,
                                    wheelchairVehicleUnconfirmed = offeredWheelchairType != null,
                                )
                            )
                        }
                        .onFailure { e ->
                            if (!ApiClient.isCurrentSession(submitOwner)) return@onFailure
                            submitting = false
                            Toast.makeText(context, serverSaid(e, sendError), Toast.LENGTH_LONG).show()
                        }
                }
            },
            // Поля адреса с гео-подсказками (собственный эффект) — слотами, чтобы Content остался чистым.
            fromField = { AddressSuggestField(from, { from = it }, appText("Откуда", "Ҡайҙан"), Icons.Default.LocationOn) },
            toField = { AddressSuggestField(to, { to = it }, appText("Куда", "Ҡайҙа"), Icons.Default.NearMe) },
            pickupChips = {
                PickupSuggestionChips(city = from, selectedId = pickupPointId) { p ->
                    pickupPointId = p.id
                    pickupLabel = if (isBa && p.titleBa.isNotBlank()) p.titleBa else p.titleRu
                }
            },
            modifier = Modifier.padding(padding),
        )
    }
}
