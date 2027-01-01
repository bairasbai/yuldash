package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.InstantReceiptDto
import com.yuldash.app.data.TaxiAvailabilityDto
import com.yuldash.app.data.TaxiBreakdownReason
import com.yuldash.app.data.TaxiDraftStore
import com.yuldash.app.data.TaxiOrderAttempt
import com.yuldash.app.data.TaxiRouteDraft
import com.yuldash.app.data.TaxiStop
import com.yuldash.app.data.draftPoint
import com.yuldash.app.data.draftStop
import com.yandex.mapkit.geometry.Point
import kotlinx.coroutines.isActive
import org.json.JSONObject

internal data class TaxiBreakdownRebook(
    val sourceOrderId: Int,
    val pickup: TaxiStop?,
    val destination: TaxiStop?,
    val forOther: Boolean,
)

internal val TaxiBreakdownRebookSaver = Saver<TaxiBreakdownRebook?, String>(
    save = { draft ->
        draft?.let {
            JSONObject().put("source_order_id", it.sourceOrderId).put("pickup", it.pickup?.draftPoint())
                .put("destination", it.destination?.draftPoint()).put("for_other", it.forOther).toString()
        }
    },
    restore = { raw -> runCatching {
        val draft = JSONObject(raw)
        TaxiBreakdownRebook(
            sourceOrderId = draft.getInt("source_order_id"),
            pickup = draft.optJSONArray("pickup")?.draftStop(),
            destination = draft.optJSONArray("destination")?.draftStop(),
            forOther = draft.getBoolean("for_other"),
        )
    }.getOrNull() },
)

internal fun InstantOrderDto.toTaxiBreakdownRebook(requestedId: Int, ownerId: Int?): TaxiBreakdownRebook? {
    if (ownerId == null || requestedId <= 0 || id != requestedId || role != "passenger" ||
        (passengerId != null && passengerId != ownerId) || status != "done" || earlyFinishReason != TaxiBreakdownReason
    ) return null
    return TaxiBreakdownRebook(
        sourceOrderId = requestedId,
        pickup = breakdownStop,
        destination = taxiOrderMapPoint(toLat, toLng)?.let { TaxiStop(toLat, toLng, toText) },
        forOther = forOther,
    )
}

internal suspend fun readTaxiBreakdownRebook(id: Int, generation: Long): Result<TaxiBreakdownRebook> {
    val owner = ApiClient.myUserId()
    return ApiClient.getInstantOrder(id, generation, freshRead = true).mapCatching { order ->
        check(ApiClient.isCurrentSession(generation) && ApiClient.myUserId() == owner)
        checkNotNull(order.toTaxiBreakdownRebook(id, owner))
    }
}

internal class PassengerTaxiOrderEntry(private val scheduled: MutableState<Int>, private val breakdown: MutableState<Int>) {
    val scheduledId get() = scheduled.value
    val breakdownId get() = breakdown.value

    fun fromSchedule(id: Int) {
        scheduled.value = id
        breakdown.value = 0
    }

    fun fromBreakdown(id: Int) {
        scheduled.value = 0
        breakdown.value = id
    }

    fun clearBreakdown() { breakdown.value = 0 }
}

@Composable
internal fun rememberPassengerTaxiOrderEntry(screen: Screen, owner: Int?, generation: Long): PassengerTaxiOrderEntry {
    val scheduled = rememberSaveable(owner, generation, saver = rootNavigationStateSaver<Int>("scheduledTaxiResultId", owner)) {
        mutableStateOf(0)
    }
    val breakdown = rememberSaveable(owner, generation, saver = rootNavigationStateSaver<Int>("breakdownTaxiOrderId", owner)) {
        mutableStateOf(0)
    }
    val entry = remember(scheduled, breakdown) { PassengerTaxiOrderEntry(scheduled, breakdown) }
    LaunchedEffect(screen) { if (screen != Screen.InstantOrder) entry.fromSchedule(0) }
    return entry
}

@Composable
internal fun TaxiBreakdownReceiptAction(
    receipt: InstantReceiptDto, generation: Long, onNewOrder: ((Int) -> Unit)?, isCurrent: () -> Boolean,
) {
    if (onNewOrder != null && receipt.role == "passenger" && receipt.earlyFinishReason == TaxiBreakdownReason) {
        AppButton(appText("Новый заказ", "Яңы заказ"), onClick = {
            ApiClient.runIfCurrentSession(generation) { if (isCurrent()) onNewOrder(receipt.orderId) }
        }, style = AppButtonStyle.Secondary)
    }
}

internal sealed interface TaxiBreakdownAvailability {
    data object Checking : TaxiBreakdownAvailability
    data object Failed : TaxiBreakdownAvailability
    data object Available : TaxiBreakdownAvailability
    data class Unavailable(val server: TaxiAvailabilityDto) : TaxiBreakdownAvailability
}

internal class TaxiBreakdownAvailabilityCheck(
    val status: TaxiBreakdownAvailability,
    val retry: () -> Unit,
)

@Composable
internal fun rememberTaxiBreakdownAvailability(generation: Long, pickup: Point?): TaxiBreakdownAvailabilityCheck {
    val disabled = taxiOffByFlag()
    var tick by remember(generation) { mutableIntStateOf(0) }
    var status by remember(generation, pickup?.latitude, pickup?.longitude, disabled, tick) {
        mutableStateOf<TaxiBreakdownAvailability>(TaxiBreakdownAvailability.Checking)
    }
    LaunchedEffect(generation, pickup?.latitude, pickup?.longitude, disabled, tick) {
        if (disabled != null) {
            status = TaxiBreakdownAvailability.Unavailable(disabled)
            return@LaunchedEffect
        }
        val read = ApiClient.getTaxiAvailability(pickup?.latitude, pickup?.longitude, generation)
        if (!isActive || !ApiClient.isCurrentSession(generation)) return@LaunchedEffect
        status = read.fold(
            onSuccess = {
                // Без точки city_off означает, что сервер ещё не знает район. Форма даёт выбрать его на карте.
                if (it.enabled || (pickup == null && it.reason == "city_off")) TaxiBreakdownAvailability.Available
                else TaxiBreakdownAvailability.Unavailable(it)
            },
            onFailure = { TaxiBreakdownAvailability.Failed },
        )
    }
    return TaxiBreakdownAvailabilityCheck(status) { tick++ }
}

@Composable
internal fun TaxiBreakdownAvailabilityNote(
    check: TaxiBreakdownAvailabilityCheck,
    noNearbyDrivers: Boolean,
    replacementSubmitted: Boolean,
    onHelp: () -> Unit,
) {
    val text = when (val status = check.status) {
        TaxiBreakdownAvailability.Checking -> appText("Проверяем доступность такси…", "Такси бармы икәнен тикшерәбеҙ…")
        TaxiBreakdownAvailability.Failed -> appText(
            "Не получилось загрузить такси. Проверь сеть и повтори.",
            "Таксиҙы йөкләп булманы. Селтәрҙе тикшереп ҡабатла.",
        )
        is TaxiBreakdownAvailability.Unavailable -> appText(status.server.messageRu, status.server.messageBa).ifBlank {
            appText("Такси сейчас недоступно.", "Такси әлегә эшләмәй.")
        }
        TaxiBreakdownAvailability.Available -> if (noNearbyDrivers) {
            appText("Свободных машин рядом не видно.", "Яҡында буш машиналар күренмәй.")
        } else if (replacementSubmitted) null else return
    }
    Surface(color = CanonSurface, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(CanonSpace.sm), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
            if (text != null) Text(text, style = CanonCaption, color = CanonText)
            if (check.status != TaxiBreakdownAvailability.Checking) {
                if (!replacementSubmitted) {
                    Text(appText("Новый заказ не создан.", "Яңы заказ булдырылманы."), style = CanonCaption, color = CanonText)
                }
                Row(horizontalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                    if (check.status != TaxiBreakdownAvailability.Available) {
                        TextButton(onClick = check.retry, modifier = Modifier.heightIn(min = 48.dp)) {
                            Text(appText("Повторить", "Ҡабатлау"), style = CanonBodyStrong)
                        }
                    }
                    TaxiBreakdownHelpButton(onHelp)
                }
            }
        }
    }
}

@Composable
internal fun TaxiBreakdownHelpButton(openHelp: () -> Unit) {
    TextButton(onClick = openHelp, modifier = Modifier.heightIn(min = 48.dp)) {
        Text(appText("Поддержка", "Ярҙәм"), style = CanonBodyStrong)
    }
}

internal fun taxiScheduleReplyNeedsReview(failure: Throwable): Boolean {
    val status = (failure as? ApiException)?.status ?: return true
    return status !in 400..499 || status == 408 || status == 429
}

internal class TaxiBreakdownScheduleReview(
    initial: Boolean,
    private val readInstantPending: () -> Boolean,
    private val persist: (Boolean) -> Boolean,
) {
    var pending by mutableStateOf(initial)
        private set
    var instantPending by mutableStateOf(readInstantPending())
        private set

    fun refreshInstant() {
        instantPending = readInstantPending()
    }

    fun blocksSubmission(scheduled: Boolean): Boolean = pending || (scheduled && instantPending)

    fun update(value: Boolean): Boolean {
        if (value == pending) return true
        if (!persist(value)) return false
        pending = value
        return true
    }

    fun isConfirmedFailure(failure: Throwable): Boolean {
        if (pending && taxiScheduleReplyNeedsReview(failure)) return false
        update(false)
        return true
    }
}

@Composable
internal fun rememberTaxiOrderDraft(
    draft: TaxiDraftStore?, rebook: TaxiBreakdownRebook?, generation: Long,
): Pair<TaxiRouteDraft?, Int?> {
    val context = LocalContext.current
    val saved = remember(draft, rebook, generation) {
        if (rebook == null) draft?.ordinaryInitial(context) else null
    }
    // При новом входе скрываем черновик с незавершённой попыткой. Открытая форма хранит его источник для сверки.
    val sourceId by rememberSaveable(draft?.revision, rebook?.sourceOrderId, generation) {
        mutableStateOf(rebook?.sourceOrderId ?: saved?.breakdownSourceId)
    }
    return saved to sourceId
}

@Composable
internal fun rememberTaxiBreakdownScheduleReview(sourceId: Int?, generation: Long): TaxiBreakdownScheduleReview {
    val context = LocalContext.current
    return remember(generation, sourceId) {
        val pending = sourceId != null && TaxiOrderAttempt.breakdownSchedulePending(context, generation, sourceId)
        TaxiBreakdownScheduleReview(pending, { sourceId != null && TaxiOrderAttempt.instantPending(context, generation) }) { value ->
            sourceId == null || TaxiOrderAttempt.setBreakdownSchedulePending(context, generation, sourceId, value)
        }
    }
}

@Composable
internal fun TaxiBreakdownCheckScheduled(openScheduled: () -> Unit) {
    Text(appText("Не удалось проверить заказ", "Заказды тикшереп булманы"), style = CanonCaption, color = CanonText)
    TextButton(onClick = openScheduled, modifier = Modifier.heightIn(min = 48.dp)) {
        Text(appText("Мои предзаказы", "Минең алдан заказдар"), style = CanonBodyStrong)
    }
}
