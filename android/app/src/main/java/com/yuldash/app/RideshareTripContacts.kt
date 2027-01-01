package com.yuldash.app

// Связь с водителем после подтверждения брони: телефон, машина с номером, место встречи.
//
// Приёмка 18.10.2026 (находка 1). Сервер отдаёт эти данные в деталях брони участнику подтверждённой
// брони (`contact_unlocked`), но экран «Моя поездка» брал их только из офлайн-паспорта, а паспорт
// писал лишь экран «Детали поездки», открытый уже после подтверждения. Пассажир, который открыл
// поездку из «Моих поездок» кнопкой «Открыть поездку», оставался без телефона водителя, номера
// машины и точки встречи. Теперь экран поездки берёт их из деталей сам и дописывает тот же паспорт —
// без сети на трассе они тоже на месте.

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.SystemClock
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.LocationOn
import androidx.compose.material.icons.filled.Map
import androidx.compose.material.icons.filled.Phone
import androidx.compose.material3.Icon
import androidx.compose.material3.Surface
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
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import kotlinx.coroutines.launch
import com.yuldash.app.data.BookingDetailsDto
import com.yuldash.app.data.TripPass
import com.yuldash.app.data.OfflineTripSnapshots
import com.yuldash.app.data.SnapshotPersistence
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlinx.coroutines.isActive

/** Что пассажир знает о водителе после подтверждения: из ответа сервера или своего паспорта. */
internal data class TripContacts(
    val phone: String,
    val car: String,          // «белая Lada Vesta» — цвет и модель
    val plate: String,
    val pickup: String,
    val pickupLat: Double?,
    val pickupLng: Double?,
    val pickupBa: String = pickup,
    val exactMeeting: Boolean = false,
)

/** Брони, по которым открыты телефон и встреча (сервер решает сам — `contact_unlocked`). */
internal val CONTACT_STATUSES = setOf("confirmed", "onboard")

/** Завершённый участок водителю виден только до монотонной границы серверного окна. */
@Composable
internal fun completedContactWindowVisible(deadline: Long?): Boolean {
    if (deadline == null) return false
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var visible by remember(deadline, lifecycle) {
        mutableStateOf(lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED) && SystemClock.elapsedRealtime() < deadline)
    }
    LaunchedEffect(deadline, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            val remaining = deadline - SystemClock.elapsedRealtime()
            try {
                if (remaining > 0L) {
                    visible = true
                    delay(remaining)
                }
            } finally {
                visible = false
            }
        }
    }
    return visible && SystemClock.elapsedRealtime() < deadline
}

/** Как часто «Детали поездки» сверяются с сервером, пока бронь ждёт водителя (как опрос «Моей поездки»). */
internal const val PENDING_BOOKING_REFRESH_MS = 12_000L

/**
 * Контакты водителя — только пассажиру и только по живой подтверждённой брони, которую сервер
 * сам назвал открытой. Водителю показывать нечего: в его деталях — его же телефон.
 */
internal fun passengerContacts(d: BookingDetailsDto): TripContacts? =
    if (d.role != "passenger" || !d.contactUnlocked || d.status !in CONTACT_STATUSES) null
    else TripContacts(
        phone = d.driverPhone,
        car = listOf(d.driverCarColor, d.driverCar).filter { it.isNotBlank() }.joinToString(" "),
        plate = d.driverPlate,
        pickup = meetingContactLabel(d.meetLandmarkRu, d.meetNote, d.pickup, d.meetLat != null),
        pickupLat = d.meetLat ?: d.pickupLat,
        pickupLng = d.meetLng ?: d.pickupLng,
        pickupBa = meetingContactLabel(d.meetLandmarkBa.ifBlank { d.meetLandmarkRu }, d.meetNote, d.pickup, d.meetLat != null),
        exactMeeting = d.meetLat != null || d.meetNote.isNotBlank() || d.meetLandmarkRu.isNotBlank(),
    )

/** Водитель звонит пассажиру только по живой подтверждённой брони, номер которой сервер открыл. */
internal fun driverCanCallPassenger(d: BookingDetailsDto?, bookingStatus: String, terminal: Boolean): Boolean =
    !terminal && d != null && d.role == "driver" && d.contactUnlocked && d.passengerPhone.isNotBlank() &&
        (bookingStatus.isBlank() || bookingStatus in CONTACT_STATUSES)

internal fun driverGuardianContact(details: BookingDetailsDto?, bookingStatus: String): BookingDetailsDto? =
    details?.takeIf {
        it.role == "driver" && it.minorPassenger && it.contactUnlocked &&
            bookingStatus in CONTACT_STATUSES && it.status in CONTACT_STATUSES &&
            it.minorGuardianPhone.isNotBlank()
    }

/** Поздние details не откатывают уже известную посадку/закрытие брони. */
internal fun offlinePassDetails(d: BookingDetailsDto?, bookingId: Int, status: String): BookingDetailsDto? =
    d?.takeIf { it.bookingId == bookingId && passengerContacts(it) != null && (status.isBlank() || it.status == status) }

/** После повтора кода создаём полный паспорт, а не обновляем код в отсутствующей копии. */
internal suspend fun saveActiveTripBoardingCode(
    context: Context, bookingId: Int, code: String, details: BookingDetailsDto?, expectedGeneration: Long,
    retryMigration: Boolean, shouldContinue: () -> Boolean,
): Boolean = if (details != null) {
    saveTripPass(context, details, expectedGeneration, retryMigration, code, shouldContinue)
} else withContext(Dispatchers.IO) {
    shouldContinue() && OfflineTripSnapshots.updateColdBoardingCode(
        context, bookingId, code, expectedGeneration, retryMigration,
    ) == SnapshotPersistence.COMMITTED
}

/** Те же данные из офлайн-паспорта — на трассе без связи. */
internal fun meetingContactLabel(landmark: String, note: String, fallback: String, hasPin: Boolean): String =
    listOf(landmark, note).filter { it.isNotBlank() }.joinToString(" · ")
        .ifBlank { if (hasPin) "" else fallback }

internal fun TripPass.contacts(): TripContacts {
    val custom = meetLat != null || meetLng != null || meetNote.isNotBlank() ||
        meetLandmarkRu.isNotBlank() || meetLandmarkBa.isNotBlank()
    // No saved passport can verify that a custom road is still open.
    return TripContacts(
        driverPhone, driverCar, driverPlate,
        meetingContactLabel(meetLandmarkRu, meetNote, pickup, custom),
        pickupLat.takeUnless { custom }, pickupLng.takeUnless { custom },
        pickupBa = meetingContactLabel(meetLandmarkBa.ifBlank { meetLandmarkRu }, meetNote, pickup, custom),
        exactMeeting = custom,
    )
}

/** «белая Lada Vesta · А123ВС 102» — машину у подъезда сверяют по номеру, а не по цвету. */
internal fun tripCarSummary(contacts: TripContacts?, rideCar: String?): String =
    listOf(contacts?.car.orEmpty().ifBlank { rideCar.orEmpty() }, contacts?.plate.orEmpty())
        .filter { it.isNotBlank() }.joinToString(" · ")

/** Поделиться текстом (поездка, ссылка, квитанция) через системный выбор приложения. */
internal fun shareRide(context: Context, text: String, chooserTitle: String) {
    val intent = Intent(Intent.ACTION_SEND).apply {
        type = "text/plain"
        putExtra(Intent.EXTRA_TEXT, text)
    }
    context.startActivity(Intent.createChooser(intent, chooserTitle))
}

/** Набрать номер водителя: звонит сам человек, приложение только открывает «Телефон». */
internal fun dialDriver(context: Context, phone: String) {
    if (phone.isBlank()) return
    runCatching { context.startActivity(Intent(Intent.ACTION_DIAL, Uri.parse("tel:$phone"))) }
}

/**
 * F11 — сохранить офлайн-паспорт брони из подтверждённых деталей. Телефон водителя (ПДн) уходит
 * в secure-хранилище TripPassStore и НЕ логируется. [code] — уже загруженный код посадки (экран
 * поездки: второй запрос не нужен); null — дотянуть его с сервера (экран брони). Без кода паспорт
 * неполный — не пишем.
 */
internal suspend fun saveTripPass(
    context: Context,
    d: BookingDetailsDto,
    expectedGeneration: Long,
    retryMigration: Boolean = false,
    code: String? = null,
    shouldContinue: () -> Boolean = { true },
): Boolean {
    if (!shouldContinue() || passengerContacts(d) == null || expectedGeneration != ApiClient.queueSessionGeneration() ||
        !OfflineTripSnapshots.privateDetails(d)) return false
    val boardingCode = if (d.status == "onboard") "" else (code ?: ApiClient.getBoardingCode(d.bookingId).getOrNull())
        ?.takeIf { it.isNotBlank() } ?: return false
    val current = OfflineTripSnapshots.privatePass(d.bookingId)
        ?.takeIf { it.boardingCode == boardingCode && OfflineTripSnapshots.privateDetails(d) } ?: return false
    return withContext(Dispatchers.IO) {
        shouldContinue() && OfflineTripSnapshots.matchesPass(current) &&
            OfflineTripSnapshots.saveColdPassport(context, current, retryMigration, expectedGeneration, shouldContinue) ==
            SnapshotPersistence.COMMITTED
    }
}

/**
 * «Связь и встреча» в «Моей поездке» пассажира: номер водителя (нажал — открылся набор) и точка
 * встречи с кнопкой карты. Машина с номером — в карточке водителя над ней.
 */
@Composable
internal fun ActiveTripContactsCard(contacts: TripContacts, modifier: Modifier = Modifier, showMeeting: Boolean = true, isCurrent: () -> Boolean = { false }) {
    val context = LocalContext.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val latest by androidx.compose.runtime.rememberUpdatedState(contacts)
    fun current() = scope.isActive && latest === contacts && isCurrent()
    TripAuthorityContent(::current) { AppCard(modifier) {
        Column(Modifier.padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
            if (contacts.phone.isNotBlank()) {
                ContactRow(
                    icon = Icons.Default.Phone,
                    label = appText("Телефон водителя", "Йөрөтөүсенең телефоны"),
                    value = contacts.phone,
                    modifier = Modifier.clip(CanonItemShape).clickable(
                        onClickLabel = appText("Позвонить", "Шылтыратыу"),
                        role = Role.Button,
                    ) { if (current()) dialDriver(context, contacts.phone) },
                )
            }
            if (showMeeting) {
                ContactRow(
                    icon = Icons.Default.LocationOn,
                    label = appText("Место встречи", "Осрашыу урыны"),
                    value = (if (LocalAppLanguage.current == AppLanguage.Ba) contacts.pickupBa else contacts.pickup).ifBlank {
                        if (contacts.exactMeeting) appText("Точка на карте", "Карталағы нөктә")
                        else appText("Уточни точку в чате", "Нөктәне чатта асыҡла")
                    },
                )
                val lat = contacts.pickupLat
                val lng = contacts.pickupLng
                if (lat != null && lng != null) {
                    val meet = appText("Место встречи", "Осрашыу урыны")
                    AppButton(
                        text = appText("Открыть точку на карте", "Нөктәне картала асыу"),
                        onClick = {
                            if (!current()) return@AppButton
                            val uri = Uri.parse("geo:$lat,$lng?q=$lat,$lng(" + Uri.encode(meet) + ")")
                            runCatching { context.startActivity(Intent(Intent.ACTION_VIEW, uri)) }
                        },
                        style = AppButtonStyle.Secondary,
                        icon = Icons.Default.Map,
                    )
                }
            }
        }
    } }
}

@Composable
internal fun DriverGuardianContactCard(
    details: BookingDetailsDto,
    session: Long,
    isCurrent: () -> Boolean,
    canDial: (BookingDetailsDto) -> Boolean,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val active by rememberUpdatedState(isCurrent)
    val mayDial by rememberUpdatedState(canDial)
    var opening by remember(details.bookingId, session) { mutableStateOf(false) }
    var failed by remember(details.bookingId, session) { mutableStateOf(false) }
    TripAuthorityContent({ isCurrent() && canDial(details) }) {
        AppCard {
            Column(Modifier.padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                if (details.minorGuardianName.isNotBlank()) ContactRow(
                    icon = Icons.Default.Phone,
                    label = appText("Взрослый на связи", "Оло кеше бәйләнештә"),
                    value = details.minorGuardianName,
                )
                AppButton(
                    text = appText("Позвонить взрослому", "Оло кешегә шылтыратырға"),
                    onClick = {
                        if (!active() || !mayDial(details) || opening || !ApiClient.isCurrentSession(session)) return@AppButton
                        failed = false
                        opening = true
                        scope.launch {
                            try {
                                val fresh = ApiClient.getBookingDetails(details.bookingId, session).getOrNull()
                                ApiClient.runIfCurrentSession(session) {
                                    if (!active()) return@runIfCurrentSession
                                    if (fresh == null || fresh.bookingId != details.bookingId || !mayDial(fresh)) {
                                        failed = true
                                    } else {
                                        dialDriver(context, fresh.minorGuardianPhone)
                                    }
                                }
                            } finally {
                                opening = false
                            }
                        }
                    },
                    style = AppButtonStyle.Secondary, enabled = !opening, loading = opening,
                )
                if (failed) Text(
                    appText("Не удалось открыть контакт. Попробуй ещё раз.", "Бәйләнеште асып булманы. Ҡабатлап ҡара."),
                    style = CanonMicro, color = CanonMuted,
                )
            }
        }
    }
}

@Composable
private fun ContactRow(icon: ImageVector, label: String, value: String, modifier: Modifier = Modifier) {
    Row(modifier.fillMaxWidth().heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
        Surface(color = CanonMint, shape = CircleShape) {
            Icon(icon, contentDescription = null, tint = CanonGreen2, modifier = Modifier.padding(CanonSpace.sm).size(18.dp))
        }
        Spacer(Modifier.width(CanonSpace.md))
        Column(Modifier.weight(1f)) {
            Text(label, style = CanonMicro, color = CanonMuted)
            Text(value, style = CanonBodyStrong, color = CanonText)
        }
    }
}

/** «Поделиться с близким», а близких ещё нет: не тупик, а кнопка «Добавить близкого» (приёмка 18.10, п.8). */
@Composable
internal fun NoTrustedContactsHint(onAdd: () -> Unit) {
    Text(appText("Сначала добавь доверенный контакт в профиле", "Башта профилдә ышаныслы контакт өҫтә"), color = CanonMuted)
    TextButton(onClick = onAdd, modifier = Modifier.heightIn(min = 48.dp)) {
        Text(appText("Добавить близкого", "Яҡын кешене өҫтәү"), color = CanonGreen2, fontWeight = FontWeight.Bold)
    }
}
