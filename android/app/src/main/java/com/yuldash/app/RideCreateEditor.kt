package com.yuldash.app

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.RidePublicationDraftStore
import com.yuldash.app.data.RideReturnTemplate
import com.yuldash.app.data.withRidePublicationDraft
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject

/** UI fields are kept out of the Android instance-state bundle. */
internal class RideCreateEditor(
    val prefill: RideCreatePrefill, restored: JSONObject? = null, private val draftId: String = UUID.randomUUID().toString(),
) {
    val template = prefill.template
    var from by mutableStateOf(restored?.optString("from") ?: template?.fromCity.orEmpty())
    var to by mutableStateOf(restored?.optString("to") ?: template?.toCity.orEmpty())
    var dateTime by mutableStateOf(restored?.optString("date") ?: prefill.date.orEmpty())
    var seats by mutableStateOf(restored?.optString("seats") ?: template?.seatsTotal?.toString() ?: "4")
    var backMaxTwo by mutableStateOf(restored?.optBoolean("back_max_two") ?: (template?.backMaxTwo == true))
    var frontSeatAvailable by mutableStateOf(restored?.optBoolean("front_seat", true) ?: template?.frontSeatAvailable ?: true)
    var price by mutableStateOf(restored?.optString("price") ?: template?.price?.toString() ?: "300")
    var comment by mutableStateOf(restored?.optString("comment").orEmpty())
    var petsAllowed by mutableStateOf(restored?.optBoolean("pets") ?: (template?.petsAllowed == true))
    var childSeat by mutableStateOf(restored?.optBoolean("child_seat") ?: (template?.childSeat == true))
    var womenOnly by mutableStateOf(restored?.optBoolean("women_only") ?: (template?.womenOnly == true))
    var smoking by mutableStateOf(restored?.optBoolean("smoking") ?: (template?.smoking == true))
    var baggage by mutableStateOf(restored?.optBoolean("baggage") ?: (template?.baggage == true))
    var airConditioner by mutableStateOf(restored?.optBoolean("air") ?: (template?.airConditioner == true))
    var onlyTrusted by mutableStateOf(restored?.optBoolean("only_trusted") ?: (template?.onlyTrusted == true))
    var quiet by mutableStateOf(restored?.optBoolean("quiet") ?: (template?.quiet == true))
    var noMinors by mutableStateOf(restored?.optBoolean("no_minors") ?: (template?.noMinors == true))
    var waypoints by mutableStateOf(restored?.strings("stops") ?: template?.waypoints.orEmpty())
    var boardingTimes by mutableStateOf(restored?.strings("boarding_times").orEmpty())
    var recurrence by mutableStateOf(restored?.optString("recurrence", "none") ?: "none")
    var seriesDates by mutableStateOf(restored?.strings("series_dates").orEmpty())
    var category by mutableStateOf(restored?.optString("category", "regular") ?: template?.category ?: "regular")
    var partnerId by mutableStateOf(restored?.optInt("partner_id")?.takeIf { it > 0 })
    var receiverName by mutableStateOf(restored?.optString("receiver_name").orEmpty())
    var parcelSize by mutableStateOf(restored?.optString("parcel_size").orEmpty())
    var pickup by mutableStateOf(restored?.optString("pickup").orEmpty())
    var pickupLat by mutableStateOf(restored?.optDouble("lat")?.takeIf(Double::isFinite))
    var pickupLng by mutableStateOf(restored?.optDouble("lng")?.takeIf(Double::isFinite))
    var pickupPointId by mutableStateOf(restored?.optInt("pickup_point")?.takeIf { it > 0 })
    val stopPricesEnabled = mutableStateOf(restored?.optBoolean("stop_prices_enabled") ?: template?.stopPrices.orEmpty().isNotEmpty())
    val stopPrices = mutableStateOf(restored?.strings("stop_prices") ?: template?.stopPrices.orEmpty().map(Int::toString))

    fun snapshot(): RidePublicationDraftStore.Editor {
        val form = JSONObject()
            .put("from", from).put("to", to).put("date", dateTime).put("seats", seats).put("price", price)
            .put("back_max_two", backMaxTwo).put("front_seat", frontSeatAvailable).put("comment", comment)
            .put("pets", petsAllowed).put("child_seat", childSeat).put("women_only", womenOnly)
            .put("smoking", smoking).put("baggage", baggage).put("air", airConditioner)
            .put("only_trusted", onlyTrusted).put("quiet", quiet).put("no_minors", noMinors)
            .put("stops", JSONArray(waypoints)).put("boarding_times", JSONArray(boardingTimes))
            .put("recurrence", recurrence).put("series_dates", JSONArray(seriesDates))
            .put("category", category).put("partner_id", partnerId)
            .put("receiver_name", receiverName).put("parcel_size", parcelSize)
            .put("pickup", pickup).put("lat", pickupLat).put("lng", pickupLng).put("pickup_point", pickupPointId)
            .put("stop_prices_enabled", stopPricesEnabled.value).put("stop_prices", JSONArray(stopPrices.value))
        return RidePublicationDraftStore.Editor(form.toString(), prefill.saved(), draftId)
    }
}

private fun RideCreatePrefill.saved() = template?.savedJson() ?: date

private fun JSONObject.strings(key: String): List<String>? =
    optJSONArray(key)?.let { array -> List(array.length()) { array.getString(it) } }

@Composable
internal fun CreateRideScreen(
    onBack: () -> Unit, onPublish: (Ride) -> Unit, prefill: RideCreatePrefill = RideCreatePrefill(),
    onPublicationResolved: () -> Unit = {},
    onOpenReturnTemplate: ((RideReturnTemplate) -> Unit)? = null,
    onSeriesPublished: (() -> Unit)? = null, onMyTrips: () -> Unit = onBack,
) {
    val session = ApiClient.sessionChanges.collectAsState().value
    val prefillKey = prefill.saved()
    val scope = rememberCoroutineScope()
    var opened by remember(session, prefillKey) { mutableStateOf<RideCreateEditor?>(null) }
    var storageFailed by remember(session, prefillKey) { mutableStateOf(false) }
    var hadStoredForm by remember(session, prefillKey) { mutableStateOf(false) }
    var retryCleanup by remember(session, prefillKey) { mutableStateOf<(() -> Unit)?>(null) }
    var publicationConfirmed by remember(session, prefillKey) { mutableStateOf(false) }
    val closed = remember(session, prefillKey) { AtomicBoolean(false) }
    val storageError = appText(
        "Не удалось сохранить черновик на телефоне.",
        "Ҡараламаны телефонда һаҡлап булманы.",
    )
    val discardError = if (publicationConfirmed) appText(
        "Поездка опубликована. Не удалось удалить черновик.",
        "Сәфәр баҫтырылды. Ҡараламаны юйып булманы.",
    ) else appText(
        "Не удалось удалить черновик.",
        "Ҡараламаны юйып булманы.",
    )

    LaunchedEffect(session, prefillKey) {
        val saved = withRidePublicationDraft(session) { owner -> editor(owner) }
        storageFailed = saved.isFailure
        hadStoredForm = saved.getOrNull() != null
        val current = saved.getOrNull()?.takeIf { prefillKey == null || it.prefill == prefillKey }
        opened = runCatching {
            if (current == null) RideCreateEditor(prefill)
            else RideCreateEditor(RideCreatePrefill.restore(current.prefill), JSONObject(current.form), current.id)
        }.getOrElse {
            storageFailed = true
            RideCreateEditor(prefill)
        }
    }

    val form = opened
    if (form == null) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
        return
    }
    suspend fun save(snapshot: RidePublicationDraftStore.Editor): Boolean {
        return withRidePublicationDraft(session) { owner ->
            if (closed.get()) return@withRidePublicationDraft false
            saveEditor(owner, snapshot)
            true
        }.getOrDefault(false).also {
            if (!closed.get()) storageFailed = !it
            if (it) hadStoredForm = true
        }
    }
    val initial = remember(form) { form.snapshot() }
    LaunchedEffect(session, form) {
        var written = initial
        if (prefillKey != null) save(initial)
        snapshotFlow { form.snapshot() }.collect { snapshot ->
            if (snapshot != written && save(snapshot)) written = snapshot
        }
    }

    fun finish(expected: RidePublicationDraftStore.Editor?, commandKey: String?, action: () -> Unit) {
        if (!closed.compareAndSet(false, true)) return
        publicationConfirmed = expected != null
        scope.launch {
            val cleared = withRidePublicationDraft(session) { owner ->
                if (expected == null) discard(owner) else {
                    if (commandKey != null) clearAttempt(owner, commandKey)
                    clearEditor(owner, expected)
                }
            }
            if (cleared.isFailure && (hadStoredForm || expected != null)) {
                retryCleanup = { finish(expected, commandKey, action) }
                closed.set(false)
                return@launch
            }
            retryCleanup = null
            if (ApiClient.isCurrentSession(session)) action()
        }
    }

    val cancel = { finish(null, null, onBack) }
    BackHandler(onBack = cancel)
    form.Content(
        onBack = cancel,
        onPublish = onPublish,
        onPublicationResolved = onPublicationResolved,
        onOpenReturnTemplate = onOpenReturnTemplate,
        onSeriesPublished = onSeriesPublished?.let { callback -> { finish(form.snapshot(), null, callback) } },
        onMyTrips = onMyTrips,
        beforePublication = ::save,
        editorOpen = { !closed.get() },
        onSinglePublished = { key, action -> finish(form.snapshot(), key, action) },
        storageError = if (retryCleanup != null) discardError else storageError.takeIf { storageFailed },
        storageAction = retryCleanup?.let { retry ->
            { TextButton(onClick = retry) { Text(appText("Повторить удаление", "Юйыуҙы ҡабатларға")) } }
        },
    )
}
