package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.KeyboardType
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.CodriverInvitation
import com.yuldash.app.data.CodriverOwnerState
import com.yuldash.app.data.CodriverStatus
import com.yuldash.app.data.RideshareCodriverApi
import com.yuldash.app.data.RideshareCodriverDto
import java.util.UUID
import kotlinx.coroutines.launch

@Composable
internal fun RideCodriverName(codriver: RideshareCodriverDto?) {
    if (codriver == null) return
    val name = codriver.name
    Text(
        when {
            name.isBlank() -> appText("Второй водитель", "Икенсе йөрөтөүсе")
            codriver.verified -> appText("Второй водитель — $name · проверен", "Икенсе йөрөтөүсе — $name · тикшерелгән")
            else -> appText("Второй водитель — $name", "Икенсе йөрөтөүсе — $name")
        },
        modifier = Modifier.testTag("rideshareCodriverName"),
        color = CanonText,
        style = CanonBody,
    )
}

@Composable
internal fun DriverCodriverAction(ride: Ride, owner: Long, enabled: Boolean, onCrewChanged: () -> Unit) {
    val rideId = ride.id.toIntOrNull() ?: return
    if (ride.category in setOf("parcel", "cargo") || (!enabled && ride.codriver == null)) return
    var open by remember(rideId, owner) { mutableStateOf(false) }
    var state by remember(rideId, owner) { mutableStateOf<CodriverOwnerState?>(null) }
    var readFailed by remember(rideId, owner) { mutableStateOf(false) }
    var reload by remember(rideId, owner) { mutableIntStateOf(0) }
    val canCheck = enabled && !ride.hasDeparted
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(rideId, owner, canCheck, reload, lifecycle) {
        if (!canCheck) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            val result = RideshareCodriverApi.owner(rideId, owner)
            if (ApiClient.isCurrentSession(owner)) {
                state = result.getOrNull()
                readFailed = result.isFailure
            }
        }
    }
    val row = state
    if (ride.codriver != null || (canCheck && (row?.canInvite == true || row?.invitationId != null))) AppButton(
        text = appText("Второй водитель", "Икенсе йөрөтөүсе"),
        onClick = { open = true },
        style = AppButtonStyle.Secondary,
        modifier = Modifier.testTag("rideshareCodriverOwner"),
    )
    if (readFailed && ride.codriver == null && canCheck) {
        TextButton(onClick = {
            readFailed = false
            reload++
        }) {
            Text(appText("Проверить приглашение", "Саҡырыуҙы тикшереү"))
        }
    }
    if (open) DriverCodriverDialog(
        rideId, owner, enabled, ride.codriver != null, !ride.hasDeparted && ride.hasBookings == false,
        onClose = {
            open = false
            reload++
        }, onCrewChanged = onCrewChanged,
    )
}

@Composable
private fun DriverCodriverDialog(
    rideId: Int, owner: Long, enabled: Boolean, acceptedInCard: Boolean, canChangeAccepted: Boolean,
    onClose: () -> Unit, onCrewChanged: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var state by remember(rideId, owner) { mutableStateOf<CodriverOwnerState?>(null) }
    // Neither the phone nor the unfinished invitation goes into the saved instance state.
    var phone by remember(rideId, owner) { mutableStateOf("") }
    var attempt by remember(rideId, owner) { mutableStateOf<UUID?>(null) }
    var reload by remember(rideId, owner) { mutableIntStateOf(0) }
    var working by remember(rideId, owner) { mutableStateOf(false) }
    var loading by remember(rideId, owner) { mutableStateOf(true) }
    var error by remember(rideId, owner) { mutableStateOf<String?>(null) }
    val readFailed = appText("Не получилось проверить приглашение.", "Саҡырыуҙы тикшереп булманы.")
    val sendFailed = appText("Не получилось подтвердить отправку.", "Ебәреүҙе раҫлап булманы.")
    val revokeFailed = appText("Не получилось подтвердить отзыв.", "Кире алыуҙы раҫлап булманы.")
    val readAgain = appText("Обновить", "Яңыртыу")
    val lifecycle = LocalLifecycleOwner.current.lifecycle

    suspend fun read(): Boolean {
        val result = RideshareCodriverApi.owner(rideId, owner)
        if (!ApiClient.isCurrentSession(owner)) return false
        state = result.getOrNull()
        if (state == null) {
            error = readFailed
            return false
        }
        if (state?.invitationId != null) {
            attempt = null
            phone = ""
        }
        if ((state?.status == CodriverStatus.Accepted) != acceptedInCard) onCrewChanged()
        return true
    }

    LaunchedEffect(rideId, owner, reload, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            if (working) return@repeatOnLifecycle
            loading = true
            error = null
            try {
                read()
            } finally {
                loading = false
            }
        }
    }

    val row = state
    val invitation = row?.invitationId
    val mutable = !working && !loading
    val canWrite = mutable && enabled
    AlertDialog(
        onDismissRequest = { if (!working) onClose() },
        containerColor = CanonSurface,
        titleContentColor = CanonText,
        textContentColor = CanonText,
        shape = CanonCardShape,
        title = { Text(appText("Второй водитель", "Икенсе йөрөтөүсе"), style = CanonTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                if (loading) Text(appText("Проверяем приглашение…", "Саҡырыуҙы тикшерәбеҙ…"))
                error?.let { Text(it, color = CanonRed, style = CanonBody) }
                when (row?.status) {
                    CodriverStatus.Requested -> Text(appText("Запрос принят", "Һорау ҡабул ителде"), style = CanonBody)
                    CodriverStatus.Accepted -> Text(appText("Второй водитель согласился", "Икенсе йөрөтөүсе ризалашты"), style = CanonBody)
                    else -> Unit
                }
                if (enabled && row?.canInvite == true) {
                    OutlinedTextField(
                        value = phone,
                        onValueChange = { changed ->
                            val input = changed.take(64)
                            if (input.trim() != phone.trim()) attempt = null
                            phone = input
                        },
                        modifier = Modifier.fillMaxWidth().testTag("rideshareCodriverPhone"),
                        enabled = mutable,
                        label = { Text(appText("Номер телефона", "Телефон номеры")) },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedTextColor = CanonText, unfocusedTextColor = CanonText,
                            focusedBorderColor = CanonGreen2, unfocusedBorderColor = CanonBorder,
                            focusedLabelColor = CanonGreen2, unfocusedLabelColor = CanonMutedStrong,
                        ),
                    )
                } else if (row != null && invitation == null) {
                    Text(appText("Для этого рейса приглашение недоступно.", "Был рейсҡа саҡырыу мөмкин түгел."), style = CanonBody)
                }
                if (!loading) TextButton(onClick = { reload++ }, enabled = mutable) { Text(readAgain) }
            }
        },
        confirmButton = {
            if (row?.canInvite == true && invitation == null) TextButton(
                modifier = Modifier.testTag("rideshareCodriverInvite"),
                enabled = canWrite && phone.isNotBlank(),
                onClick = {
                    if (!canWrite || !ApiClient.isCurrentSession(owner)) return@TextButton
                    val id = attempt ?: UUID.randomUUID().also { attempt = it }
                    val enteredPhone = phone.trim()
                    working = true
                    error = null
                    scope.launch {
                        val result = RideshareCodriverApi.invite(rideId, id, enteredPhone, owner)
                        val refreshed = read()
                        if (ApiClient.isCurrentSession(owner)) {
                            if (result.isSuccess) {
                                attempt = null
                                phone = ""
                            } else if (state?.invitationId != id && refreshed) {
                                result.exceptionOrNull()?.let { error = serverSaid(it, sendFailed) }
                            }
                        }
                        working = false
                    }
                },
            ) {
                Text(if (attempt == null) appText("Пригласить", "Саҡырыу") else appText("Повторить отправку", "Ебәреүҙе ҡабатлау"))
            }
            if (invitation != null && (row?.status != CodriverStatus.Accepted || canChangeAccepted)) TextButton(
                modifier = Modifier.testTag("rideshareCodriverRevoke"),
                enabled = mutable,
                onClick = {
                    if (!mutable || !ApiClient.isCurrentSession(owner)) return@TextButton
                    working = true
                    error = null
                    scope.launch {
                        val result = RideshareCodriverApi.revoke(rideId, invitation, owner)
                        val refreshed = read()
                        if (ApiClient.isCurrentSession(owner)) {
                            val failure = result.exceptionOrNull()
                            if (failure != null && refreshed && state?.invitationId == invitation) {
                                error = serverSaid(failure, revokeFailed)
                            }
                        }
                        working = false
                    }
                },
            ) { Text(appText("Отозвать", "Кире алыу")) }
        },
        dismissButton = { TextButton(onClick = onClose, enabled = !working) { Text(appText("Закрыть", "Ябыу")) } },
    )
}

@Composable
internal fun DriverCodriverInboxAction(owner: Long, enabled: Boolean) {
    var open by remember(owner) { mutableStateOf(false) }
    var accepted by remember(owner) { mutableStateOf(false) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(owner, enabled, lifecycle) {
        if (enabled) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            val rows = RideshareCodriverApi.inbox(owner).getOrNull()
            if (rows != null && ApiClient.isCurrentSession(owner)) {
                accepted = rows.any { it.status == CodriverStatus.Accepted }
            }
        }
    }
    if (enabled || accepted) AppButton(
        text = appText("Приглашения в рейсы", "Рейстарға саҡырыуҙар"),
        onClick = { open = true },
        style = AppButtonStyle.Secondary,
        modifier = Modifier.testTag("rideshareCodriverInbox"),
    )
    if (open) DriverCodriverInboxDialog(owner, enabled) { open = false }
}

@Composable
private fun DriverCodriverInboxDialog(owner: Long, enabled: Boolean, onClose: () -> Unit) {
    val scope = rememberCoroutineScope()
    var invitations by remember(owner) { mutableStateOf<List<CodriverInvitation>?>(null) }
    var reload by remember(owner) { mutableIntStateOf(0) }
    var working by remember(owner) { mutableStateOf<UUID?>(null) }
    var loading by remember(owner) { mutableStateOf(true) }
    var error by remember(owner) { mutableStateOf<String?>(null) }
    val readFailed = appText("Не получилось загрузить приглашения.", "Саҡырыуҙарҙы йөкләп булманы.")
    val writeFailed = appText("Не получилось подтвердить ответ.", "Яуапты раҫлап булманы.")
    val lifecycle = LocalLifecycleOwner.current.lifecycle

    suspend fun read(): Boolean {
        val result = RideshareCodriverApi.inbox(owner)
        if (!ApiClient.isCurrentSession(owner)) return false
        invitations = result.getOrNull()
        if (invitations == null) error = readFailed
        return invitations != null
    }

    LaunchedEffect(owner, reload, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            if (working != null) return@repeatOnLifecycle
            loading = true
            error = null
            try {
                read()
            } finally {
                loading = false
            }
        }
    }

    fun answer(invitation: CodriverInvitation, accept: Boolean) {
        if (working != null || loading || !enabled || !ApiClient.isCurrentSession(owner)) return
        working = invitation.id
        error = null
        scope.launch {
            val result = RideshareCodriverApi.answer(invitation, accept, owner)
            val refreshed = read()
            if (refreshed && ApiClient.isCurrentSession(owner)) {
                result.exceptionOrNull()?.let { error = serverSaid(it, writeFailed) }
            }
            working = null
        }
    }

    AlertDialog(
        onDismissRequest = { if (working == null) onClose() },
        containerColor = CanonSurface,
        titleContentColor = CanonText,
        textContentColor = CanonText,
        shape = CanonCardShape,
        title = { Text(appText("Приглашения в рейсы", "Рейстарға саҡырыуҙар"), style = CanonTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
                if (loading) Text(appText("Загружаем приглашения…", "Саҡырыуҙарҙы йөкләйбеҙ…"))
                error?.let { Text(it, color = CanonRed, style = CanonBody) }
                if (!loading && invitations?.isEmpty() == true) {
                    Text(appText("Новых приглашений пока нет.", "Яңы саҡырыуҙар әлегә юҡ."), style = CanonBody)
                }
                invitations.orEmpty().forEach { invitation ->
                    CodriverInboxCard(invitation, enabled && working == null && !loading) { accept -> answer(invitation, accept) }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = { reload++ }, enabled = working == null && !loading) { Text(appText("Обновить", "Яңыртыу")) }
        },
        dismissButton = { TextButton(onClick = onClose, enabled = working == null) { Text(appText("Закрыть", "Ябыу")) } },
    )
}

@Composable
private fun CodriverInboxCard(invitation: CodriverInvitation, enabled: Boolean, onAnswer: (Boolean) -> Unit) {
    Surface(color = CanonBg, shape = CanonItemShape, modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Text("${invitation.from} → ${invitation.to}", style = CanonBodyStrong, color = CanonText)
            val name = invitation.driverName.ifBlank { appText("Водитель", "Йөрөтөүсе") }
            Text("$name · ${formatDepart(invitation.departAt)}", style = CanonCaption, color = CanonMutedStrong)
            if (invitation.status == CodriverStatus.Accepted) {
                Text(appText("Приглашение принято", "Саҡырыу ҡабул ителде"), style = CanonBody, color = CanonText)
            } else {
                AppButton(
                    text = appText("Принять приглашение", "Саҡырыуҙы ҡабул итеү"),
                    onClick = { onAnswer(true) },
                    enabled = enabled,
                    modifier = Modifier.testTag("rideshareCodriverAccept"),
                )
                AppButton(
                    text = appText("Отклонить", "Кире ҡағыу"),
                    onClick = { onAnswer(false) },
                    style = AppButtonStyle.Secondary,
                    enabled = enabled,
                    modifier = Modifier.testTag("rideshareCodriverDecline"),
                )
            }
        }
    }
}
