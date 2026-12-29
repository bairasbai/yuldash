package com.yuldash.app

import android.widget.Toast
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Info
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.RequestFeedDto
import com.yuldash.app.data.RequestChildRestraintOffer
import com.yuldash.app.data.requestChildRestraintOffer
import com.yuldash.app.data.ScannedFeed
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

internal enum class RequestsFeedFilter { All, AlongTheWay, Today }

/** Owner/session-scoped state; opening a sheet never sends an offer. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun RequestsFeedScreen(onBack: () -> Unit, onSupport: (() -> Unit)? = null) {
    val session by ApiClient.sessionChanges.collectAsState()
    val ownerRole by ApiClient.roleChanges.collectAsState()
    var mounted by remember(session, ownerRole) { mutableStateOf(true) }
    DisposableEffect(session, ownerRole) { onDispose { mounted = false } }
    fun current() = mounted && ApiClient.isCurrentSession(session) && ApiClient.cachedRole() == ownerRole
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    val features = rememberFeatures()
    var target by remember(session, ownerRole) { mutableStateOf<RequestFeedDto?>(null) }
    var price by remember(session, ownerRole) { mutableStateOf("") }
    var departureNote by remember(session, ownerRole) { mutableStateOf("") }
    var comment by remember(session, ownerRole) { mutableStateOf("") }
    var selectedFilter by remember(session, ownerRole) { mutableStateOf(RequestsFeedFilter.All) }
    var bindToRide by remember(session, ownerRole, target?.id) { mutableStateOf<Boolean?>(null) }
    var responding by remember(session, ownerRole) { mutableStateOf(false) }
    var withdrawTarget by remember(session, ownerRole) { mutableStateOf<RequestFeedDto?>(null) }
    var withdrawFeedback by remember(session, ownerRole, withdrawTarget?.id) { mutableStateOf<String?>(null) }
    var withdrawing by remember(session, ownerRole) { mutableStateOf(false) }
    var tick by remember(session, ownerRole) { mutableIntStateOf(0) }
    val onRoute = selectedFilter == RequestsFeedFilter.AlongTheWay
    var feedResult by remember(session, ownerRole, onRoute, tick) { mutableStateOf<Result<ScannedFeed<RequestFeedDto>>?>(null) }
    var hasOwnRides by remember(session, ownerRole, onRoute, tick) { mutableStateOf<Boolean?>(null) }
    val sent = appText("Отклик отправлен", "Яуап ебәрелде")
    val fail = appText("Не удалось отправить отклик. Проверь сеть и повтори.", "Яуап ебәреп булманы. Сетте тикшереп ҡабатла.")
    val withdrawn = appText("Отклик отозван", "Яуап кире алынды")
    val withdrawFail = appText("Не удалось отозвать. Проверь сеть и повтори.", "Кире алып булманы. Сетте тикшереп ҡабатла.")
    val withdrawUncertain = appText("Не удалось подтвердить отзыв. Проверь сеть и повтори.", "Яуаптың кире алыныуын раҫлап булманы. Сетте тикшереп ҡабатла.")
    val withdrawTaken = appText("Пассажир уже принял отклик — отозвать нельзя.", "Пассажир яуапты ҡабул иткән — кире алып булмай.")
    LaunchedEffect(session, ownerRole, onRoute, tick) {
        if (!current()) return@LaunchedEffect
        val result = ApiClient.getRequestsFeed(onRoute = onRoute)
        if (!isActive || !current()) return@LaunchedEffect
        feedResult = result
        val page = result.getOrNull() ?: return@LaunchedEffect
        if (onRoute && !page.partial && page.items.isEmpty()) {
            val rides = ApiClient.getDriverRides().getOrNull()
            if (isActive && current()) hasOwnRides = rides?.any { it.status == "active" }
        }
    }
    withdrawTarget?.let { request ->
        AlertDialog(
            onDismissRequest = { if (!withdrawing) withdrawTarget = null }, containerColor = CanonSurface,
            title = { Text(appText("Отозвать отклик?", "Яуапты кире аларғамы?"), style = CanonBodyStrong, color = CanonText) },
            // Последствие словами: пассажир больше не увидит отклик (как было до переноса экрана).
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(appText("Пассажир больше не увидит твой отклик на «${request.from} → ${request.to}».",
                        "Пассажир «${request.from} → ${request.to}» яуабыңды башҡа күрмәйәсәк."), style = CanonBody, color = CanonMuted)
                    withdrawFeedback?.let {
                        Text(it, style = CanonBody, color = CanonRed, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                    }
                }
            },
            confirmButton = { TextButton(enabled = !withdrawing, onClick = {
                val id = request.myResponseId ?: return@TextButton
                if (!current() || withdrawing || withdrawTarget != request) return@TextButton
                val capturedSession = session
                withdrawing = true
                withdrawFeedback = null
                scope.launch {
                    if (!current() || session != capturedSession) return@launch
                    val failure = ApiClient.deleteResponse(id, capturedSession).exceptionOrNull()
                    if (!current() || session != capturedSession) return@launch
                    val apiError = failure as? ApiException
                    val unknown = failure != null && (apiError == null || apiError.status !in 400..499 || apiError.status == 408)
                    // После потери квитанции читаем список водителя один раз, без повторной отправки DELETE.
                    val savedStatus = if (unknown) ApiClient.getMyResponses(capturedSession).getOrNull()
                        ?.singleOrNull { it.id == id }?.takeIf { it.requestId == request.id }?.status else null
                    if (!current() || session != capturedSession) return@launch
                    withdrawing = false
                    val success = failure == null || savedStatus == "withdrawn"
                    val conflict = apiError?.status == 409
                    val accepted = savedStatus == "accepted" || (conflict && apiError?.detailCode == "response_already_accepted")
                    val message = when {
                        success -> withdrawn
                        accepted -> withdrawTaken
                        unknown -> withdrawUncertain
                        else -> serverSaid(requireNotNull(failure), withdrawFail)
                    }
                    if (success || conflict || accepted) {
                        withdrawTarget = null
                        Toast.makeText(ctx, message, if (success) Toast.LENGTH_SHORT else Toast.LENGTH_LONG).show()
                        tick++
                    } else withdrawFeedback = message
                }
            }) { Text(if (withdrawing) appText("Отзываем…", "Кире алабыҙ…") else appText("Отозвать", "Кире алыу"), color = CanonRed) } },
            dismissButton = { TextButton(enabled = !withdrawing, onClick = { withdrawTarget = null }) { Text(appText("Оставить", "Ҡалдырыу"), color = CanonMuted) } },
        )
    }
    target?.takeUnless { it.wheelchairVehicleUnconfirmed || rideCategoryClosed(it.category, features) }?.let { request ->
        val rideId = request.matchedRideId?.takeIf { bindToRide == true }
        val offerPrice = price.toIntOrNull() ?: 0
        val restraintCapability = if (request.childSeat || request.childRestraintRequest != null)
            rememberRequestRestraintCapability(session) else null
        val restraintEnabled = restraintCapability?.state == RequestRestraintState.Enabled
        var restraintOffer by remember(session, ownerRole, request, rideId, price) { mutableStateOf<RequestChildRestraintOffer?>(null) }
        var restraintLoading by remember(session, ownerRole, request, rideId, price) { mutableStateOf(false) }
        var restraintFailure by remember(session, ownerRole, request, rideId, price) { mutableStateOf<Throwable?>(null) }
        var restraintConfirmed by remember(session, ownerRole, request, rideId, price) { mutableStateOf(false) }
        var wheelchairRejected by remember(session, ownerRole, request) { mutableStateOf(false) }
        AppModalBottomSheet(onDismissRequest = { if (!responding) target = null },
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true), containerColor = CanonSurface) {
            if (wheelchairRejected) {
                Column(Modifier.fillMaxWidth().padding(CanonSpace.lg)) {
                    RequestWheelchairNotice(onSupport)
                }
                return@AppModalBottomSheet
            }
            RequestOfferSheet(request, price, departureNote, comment, responding,
                onPriceChange = { price = it.filter(Char::isDigit).take(6) },
                onDepartureNoteChange = { departureNote = it.take(120) }, onCommentChange = { comment = it.take(300) },
                bindToRide = bindToRide, onBindToRideChange = { if (!responding) bindToRide = it },
                restraintOffer = restraintOffer, restraintLoading = restraintLoading, restraintFailure = restraintFailure,
                restraintConfirmed = restraintConfirmed, restraintCapability = restraintCapability,
                onRestraintConfirmed = { if (!responding && restraintOffer != null) restraintConfirmed = it },
                onReviewRestraint = review@{
                    if (rideId == null || !current() || responding || restraintLoading || !restraintEnabled ||
                        request.childRestraintRequest == null) return@review
                    restraintOffer = null
                    restraintConfirmed = false
                    restraintFailure = null
                    restraintLoading = true
                    scope.launch {
                        val result = ApiClient.requestChildRestraintOffer(request.id, rideId, offerPrice, session)
                        if (!current() || target != request) return@launch
                        restraintLoading = false
                        result.onSuccess { restraintOffer = it }.onFailure { restraintFailure = it }
                    }
                },
                onSubmit = {
                    if (!current() || responding || target?.id != request.id || rideCategoryClosed(request.category) ||
                        !requestOfferReady(request, bindToRide, restraintConfirmed && restraintOffer != null)) return@RequestOfferSheet
                    val submittedRideId = request.matchedRideId?.takeIf { bindToRide == true }
                    val submittedPrice = price.toIntOrNull() ?: 0
                    val acknowledged = restraintOffer?.takeIf { restraintConfirmed && it.rideId == submittedRideId && it.price == submittedPrice }
                    if (request.childRestraintRequest != null && (!restraintEnabled || acknowledged == null)) return@RequestOfferSheet
                    val capturedSession = session
                    responding = true
                    scope.launch {
                        if (!current() || session != capturedSession || target?.id != request.id) return@launch
                        if (rideCategoryClosed(request.category)) { responding = false; return@launch }
                        val details = listOf(departureNote.trim(), comment.trim()).filter(String::isNotBlank).joinToString(" · ")
                        val result = ApiClient.respondToRequest(request.id, submittedPrice, details, submittedRideId, acknowledged, capturedSession)
                        if (!current() || session != capturedSession || target?.id != request.id) return@launch
                        responding = false
                        result.onSuccess { target = null; price = ""; departureNote = ""; comment = ""; tick++; Toast.makeText(ctx, sent, Toast.LENGTH_SHORT).show() }
                            .onFailure { e ->
                                if ((e as? ApiException)?.detailCode == "request_wheelchair_vehicle_unconfirmed") {
                                    wheelchairRejected = true
                                    tick++
                                } else if (acknowledged != null) {
                                    restraintOffer = null
                                    restraintConfirmed = false
                                    restraintFailure = e
                                    tick++
                                } else {
                                    Toast.makeText(ctx, serverSaid(e, fail), Toast.LENGTH_LONG).show()
                                    if ((e as? ApiException)?.status == 409) { target = null; tick++ }
                                }
                            }
                    }
                })
        }
    }
    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Заявки пассажиров", "Пассажир заявкалары"), onBack) }) { padding ->
        val page = feedResult?.getOrNull()
        RequestsFeedContent(loading = feedResult == null, error = feedResult?.isFailure == true, feed = page?.items.orEmpty(), onRetry = { tick++ },
            onRespond = { request -> if (current() && !responding && !request.wheelchairVehicleUnconfirmed && !rideCategoryClosed(request.category)) {
                target = request; price = request.maxPrice?.takeIf { it > 0 }?.toString().orEmpty(); departureNote = ""; comment = ""; bindToRide = null
            } }, onWithdraw = { if (current()) withdrawTarget = it }, selectedFilter = selectedFilter,
            onFilterChange = { if (!responding) { selectedFilter = it; target = null } },
            modifier = Modifier.padding(padding), hasOwnRides = hasOwnRides, partial = page?.partial == true, onSupport = onSupport)
    }
}
