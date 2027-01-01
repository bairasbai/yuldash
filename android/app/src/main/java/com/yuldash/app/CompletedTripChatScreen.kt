package com.yuldash.app

import android.os.SystemClock
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.CompletedBookingContact
import com.yuldash.app.data.MessageDto
import com.yuldash.app.data.SnapshotTerminal
import com.yuldash.app.data.deniesCompletedContact
import com.yuldash.app.data.getBookingChatMessagePage
import com.yuldash.app.data.getCompletedBookingContact
import com.yuldash.app.data.sendCompletedBookingMessage
import java.util.UUID
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private data class ArchivedMessageAttempt(val text: String, val requestKey: String)
private enum class ArchivedChatFeedback { AccessDenied, Failed, RetrySend }

@Composable
internal fun TripReceiptAndChatDestination(
    destination: Screen,
    bookingId: Int,
    onBack: () -> Unit,
    isCurrent: (Int) -> Boolean,
    openChat: () -> Unit,
) {
    if (destination == Screen.TripReceipt) {
        TripReceiptScreen(bookingId, onBack, onOpenCompletedChat = { id ->
            if (id == bookingId && isCurrent(id)) openChat()
        })
    } else {
        CompletedTripChatScreen(bookingId, onBack, isDestinationCurrent = { isCurrent(bookingId) })
    }
}

@Composable
internal fun InboxTripTerminalCleanup(
    bookingId: Int,
    session: Long,
    terminal: SnapshotTerminal,
    onBack: () -> Unit,
) {
    val hint = ActiveTripTerminalHint(bookingId, terminal.status, terminal.role, terminal.inTransit)
    val cancellation = rememberCancelledInTransitState(bookingId, hint, session)
    // The fresh terminal ROLE is sufficient for cleanup, even when history isn't authorized.
    ActiveTripTerminalCleanup(bookingId, terminal.status, session, terminal.role, cancellation,
        onPassDropped = {}, onFinish = onBack, keepCancelledScreen = true)
}

internal fun SnapshotTerminal.isPassengerRoadsideCancellation(): Boolean =
    status == "cancelled" && role == "passenger" && inTransit

@Composable
internal fun InboxTripDetailsButton(onClick: () -> Unit) {
    AppButton(appText("Детали поездки", "Сәфәр тураһында"), onClick = onClick, style = AppButtonStyle.Secondary)
}

@Composable
internal fun InboxTripHistory(
    bookingId: Int,
    terminal: SnapshotTerminal,
    isCurrent: () -> Boolean,
    onBack: () -> Unit,
    onEmergencyHelp: (() -> Unit)?,
    onOpenTrip: () -> Unit,
) {
    val passengerRoadside = terminal.isPassengerRoadsideCancellation()
    CompletedTripChatScreen(
        bookingId, { if (isCurrent()) onBack() }, isDestinationCurrent = isCurrent,
        historyOnly = terminal.status == "cancelled",
        onOpenTrip = onOpenTrip.takeIf { terminal.status == "done" || passengerRoadside },
        onEmergencyHelp = onEmergencyHelp.takeIf { passengerRoadside },
    )
}

@Composable
private fun CompletedTripChatScreen(
    bookingId: Int,
    onBack: () -> Unit,
    isDestinationCurrent: () -> Boolean,
    historyOnly: Boolean = false,
    onOpenTrip: (() -> Unit)? = null,
    onEmergencyHelp: (() -> Unit)? = null,
) {
    val generation by ApiClient.sessionChanges.collectAsState()
    val owner = remember(bookingId) { generation }
    val leave by rememberUpdatedState(onBack)
    if (owner != generation) {
        LaunchedEffect(owner) { if (isDestinationCurrent()) leave() }
        return
    }
    key(bookingId, owner, historyOnly) {
        CompletedTripChatContent(bookingId, owner, onBack, isDestinationCurrent, historyOnly, onOpenTrip, onEmergencyHelp)
    }
}

@Composable
private fun CompletedTripChatContent(
    bookingId: Int, generation: Long, onBack: () -> Unit, isDestinationCurrent: () -> Boolean,
    historyOnly: Boolean, onOpenTrip: (() -> Unit)?, onEmergencyHelp: (() -> Unit)?,
) {
    val destinationCurrent by rememberUpdatedState(isDestinationCurrent)
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val lifecycleState by lifecycle.currentStateFlow.collectAsState()
    val scope = rememberCoroutineScope()
    val listState = rememberLazyListState()
    val self = remember(generation) { ApiClient.myUserId() ?: -1 }
    var access by remember { mutableStateOf<CompletedBookingContact?>(null) }
    var messages by remember { mutableStateOf<List<MessageDto>>(emptyList()) }
    var olderMessages by remember { mutableStateOf<List<MessageDto>>(emptyList()) }
    var olderCursor by remember { mutableStateOf<Int?>(null) }
    var historyRevision by remember { mutableIntStateOf(0) }
    var loadedOlder by remember { mutableStateOf(false) }
    var loadingOlder by remember { mutableStateOf(false) }
    var starting by remember { mutableStateOf(true) }
    var loadRequest by remember { mutableIntStateOf(0) }
    var revision by remember { mutableIntStateOf(0) }
    var writeRevision by remember { mutableIntStateOf(0) }
    var draft by remember { mutableStateOf("") }
    var sending by remember { mutableStateOf(false) }
    var feedback by remember { mutableStateOf<ArchivedChatFeedback?>(null) }
    var accessDenied by remember { mutableStateOf(false) }
    var pending by remember { mutableStateOf<ArchivedMessageAttempt?>(null) }
    var hiddenByViewer by remember { mutableStateOf(emptySet<Int>()) }
    var hidingMessage by remember { mutableStateOf(false) }

    fun current() = bookingId > 0 && self > 0 &&
        lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED) &&
        ApiClient.isCurrentSession(generation) && destinationCurrent()

    fun hideAccess() {
        access = null
        messages = emptyList()
        olderMessages = emptyList()
        olderCursor = null
        loadedOlder = false
        loadingOlder = false
        hidingMessage = false
    }

    fun deny() {
        revision++
        accessDenied = true
        hideAccess()
        pending = null
        draft = ""
        sending = false
        feedback = ArchivedChatFeedback.AccessDenied
        starting = false
    }

    DisposableEffect(lifecycle) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_PAUSE) {
                revision++
                hideAccess()
                starting = true
                sending = false
                feedback = null
            }
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }

    LaunchedEffect(loadRequest, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            val started = revision
            do {
                if (!current() || revision != started) return@repeatOnLifecycle
                val startedWrite = writeRevision
                val decision = if (historyOnly) null else ApiClient.getCompletedBookingContact(bookingId, null, generation)
                if (!current() || revision != started) return@repeatOnLifecycle
                val grant = decision?.getOrNull()
                if (decision != null && grant == null) {
                    if (decision.exceptionOrNull().deniesCompletedContact()) {
                        deny()
                        return@repeatOnLifecycle
                    }
                    if (writeRevision == startedWrite && !sending) {
                        access = null
                        feedback = ArchivedChatFeedback.Failed
                    }
                    starting = false
                } else {
                    val page = ApiClient.getBookingChatMessagePage(bookingId, null, generation, freshRead = true)
                    if (!current() || revision != started) return@repeatOnLifecycle
                    if (page.exceptionOrNull().deniesCompletedContact()) {
                        deny()
                        return@repeatOnLifecycle
                    }
                    page.onSuccess { latestPage ->
                        accessDenied = false
                        // A shifted boundary invalidates the older slice and any request tied to it.
                        if (messages.firstOrNull()?.id != latestPage.messages.firstOrNull()?.id) {
                            historyRevision++
                            olderMessages = emptyList()
                            loadedOlder = false
                            loadingOlder = false
                        }
                        messages = latestPage.messages
                        if (!loadedOlder) olderCursor = latestPage.nextBeforeId.takeIf { latestPage.hasMore }
                        if (writeRevision == startedWrite && !sending) {
                            access = grant
                            if (feedback != ArchivedChatFeedback.RetrySend) feedback = null
                        }
                        starting = false
                    }.onFailure {
                        if (writeRevision == startedWrite && !sending) {
                            access = null
                            feedback = ArchivedChatFeedback.Failed
                        }
                        starting = false
                    }
                }
                delay(12_000)
            } while (current() && revision == started)
        }
    }

    LaunchedEffect(access) {
        val deadline = access?.deadlineElapsedMs ?: return@LaunchedEffect
        delay((deadline - SystemClock.elapsedRealtime()).coerceAtLeast(0L))
        access = access?.copy(canSendMessage = false, phone = null, deadlineElapsedMs = null)
    }

    fun send() {
        if (!current() || sending || access?.canSendNow() != true) return
        val text = draft.trim()
        if (text.isEmpty()) return
        val attempt = pending?.takeIf { it.text == text } ?: ArchivedMessageAttempt(text, UUID.randomUUID().toString())
        pending = attempt
        val started = revision
        writeRevision++
        sending = true
        feedback = null
        scope.launch {
            val latest = ApiClient.getCompletedBookingContact(bookingId, null, generation)
            if (!current() || revision != started) return@launch
            writeRevision++
            access = latest.getOrNull()
            if (access?.canSendNow() != true) {
                sending = false
                if (latest.exceptionOrNull().deniesCompletedContact()) {
                    deny()
                } else if (latest.isFailure) {
                    feedback = ArchivedChatFeedback.Failed
                }
                return@launch
            }
            val result = ApiClient.sendCompletedBookingMessage(bookingId, attempt.text, attempt.requestKey, generation) {
                current() && revision == started && access?.canSendNow() == true
            }
            if (!current() || revision != started) return@launch
            sending = false
            val status = (result.exceptionOrNull() as? ApiException)?.status
            when {
                status == 401 || status == 403 || status == 404 -> {
                    deny()
                    loadRequest++
                }
                status == 409 -> {
                    revision++
                    access = null
                    loadingOlder = false
                    loadRequest++
                }
                result.isFailure -> feedback = ArchivedChatFeedback.RetrySend
                else -> {
                    draft = ""
                    pending = null
                    loadRequest++
                }
            }
        }
    }

    fun loadOlder() {
        val cursor = olderCursor ?: return
        if (!current() || loadingOlder) return
        val started = revision
        val startedHistory = historyRevision
        loadingOlder = true
        scope.launch {
            val result = ApiClient.getBookingChatMessagePage(bookingId, cursor, generation, freshRead = true)
            if (!current() || revision != started) return@launch
            if (result.exceptionOrNull().deniesCompletedContact()) {
                deny()
                return@launch
            }
            if (historyRevision != startedHistory || olderCursor != cursor) return@launch
            loadingOlder = false
            result.onSuccess { page ->
                olderMessages = (page.messages + olderMessages).distinctBy { it.id }
                loadedOlder = true
                olderCursor = page.nextBeforeId.takeIf { page.hasMore }
            }.onFailure { feedback = ArchivedChatFeedback.Failed }
        }
    }

    fun hideMessage(messageId: Int) {
        if (!historyOnly || !current() || accessDenied || hidingMessage || messageId in hiddenByViewer) return
        val started = revision
        hidingMessage = true
        scope.launch {
            val result = ApiClient.deleteMessage(bookingId, messageId, "me", expectedGeneration = generation)
            if (!current() || revision != started) return@launch
            hidingMessage = false
            when {
                result.exceptionOrNull().deniesCompletedContact() -> deny()
                result.isSuccess -> {
                    hiddenByViewer = hiddenByViewer + messageId
                    loadRequest++
                }
                else -> feedback = ArchivedChatFeedback.Failed
            }
        }
    }

    val canSend = current() && !accessDenied && access?.canSendNow() == true
    val visible = (messages + olderMessages).filterNot { it.id in hiddenByViewer }.distinctBy { it.id }.sortedBy { it.id }
    val visibleFeedback = if (accessDenied) ArchivedChatFeedback.AccessDenied else feedback
    val actionRevision = revision
    val openTrip: (() -> Unit)? = onOpenTrip?.takeUnless { accessDenied }?.let { action ->
        { if (current() && revision == actionRevision && !accessDenied) action() }
    }
    val emergencyHelp: (() -> Unit)? = onEmergencyHelp?.takeIf { accessDenied }?.let { action ->
        { if (current() && revision == actionRevision && accessDenied) action() }
    }
    TripAuthorityContent({ lifecycleState.isAtLeast(Lifecycle.State.RESUMED) && current() }) {
        CompletedChatLayout(
            listState, visible, self, onBack, canSend, starting, visibleFeedback, draft, sending,
            olderCursor != null, loadingOlder, onDraftChange = {
                if (it.codePointCount(0, it.length) <= 4_000) draft = it
            }, onSend = ::send, onLoadOlder = ::loadOlder, onRetry = { loadRequest++ },
            onOpenTrip = openTrip, onEmergencyHelp = emergencyHelp,
            onHideMessage = (::hideMessage).takeIf { historyOnly && !accessDenied && !hidingMessage },
        )
    }
}

@Composable
private fun CompletedChatLayout(
    listState: androidx.compose.foundation.lazy.LazyListState,
    visible: List<MessageDto>,
    self: Int,
    onBack: () -> Unit,
    canSend: Boolean,
    starting: Boolean,
    feedback: ArchivedChatFeedback?,
    draft: String,
    sending: Boolean,
    hasOlder: Boolean,
    loadingOlder: Boolean,
    onDraftChange: (String) -> Unit,
    onSend: () -> Unit,
    onLoadOlder: () -> Unit,
    onRetry: () -> Unit,
    onOpenTrip: (() -> Unit)?,
    onEmergencyHelp: (() -> Unit)?,
    onHideMessage: ((Int) -> Unit)?,
) {
    ChatLayout(
        listState = listState, messages = visible, myId = self,
        modifier = Modifier.background(CanonBg),
        header = { ScreenTopBar(appText("Чат поездки", "Сәфәр чаты"), onBack) },
        composer = {
            Column(Modifier.fillMaxWidth().padding(CanonSpace.md), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                if (canSend) {
                    ChatSafetyDisclaimer()
                    OutlinedTextField(
                        value = draft, onValueChange = onDraftChange, enabled = !sending,
                        label = { Text(appText("Сообщение", "Хәбәр")) },
                        modifier = Modifier.fillMaxWidth(), maxLines = 4,
                    )
                    AppButton(
                        text = if (feedback == ArchivedChatFeedback.RetrySend) appText("Повторить отправку", "Ебәреүҙе ҡабатлау")
                            else appText("Отправить", "Ебәреү"),
                        onClick = onSend, enabled = draft.isNotBlank(), loading = sending,
                    )
                } else if (!starting && feedback == null) {
                    Text(appText("Переписка доступна для чтения.", "Яҙышыуҙы уҡырға мөмкин."), style = CanonCaption, color = CanonMuted)
                }
                if (onOpenTrip != null) InboxTripDetailsButton(onOpenTrip)
                if (onEmergencyHelp != null) {
                    AppButton(appText("SOS — нужна помощь", "SOS — ярҙам кәрәк"), onClick = onEmergencyHelp, style = AppButtonStyle.Danger)
                }
            }
        },
    ) {
        items(visible.asReversed(), key = { it.id }) { message ->
            MessageBubble(
                text = message.text, voiceUrl = message.voiceUrl, mine = message.senderId == self,
                deleted = message.deleted, edited = message.edited, flag = message.flag,
                fromAdmin = message.fromAdmin, rideshare = true,
                canDeleteMine = onHideMessage != null,
                onDelete = { scope -> if (scope == "me") onHideMessage?.invoke(message.id) },
            )
        }
        if (hasOlder) item(key = "older-messages") {
            AppButton(
                text = appText("Предыдущие сообщения", "Алдағы хәбәрҙәр"),
                onClick = onLoadOlder, loading = loadingOlder, style = AppButtonStyle.Secondary,
            )
        }
        if (feedback == ArchivedChatFeedback.Failed) item(key = "reload-chat") {
            AppErrorState(onRetry = onRetry)
        }
        if (visible.isEmpty() && feedback != ArchivedChatFeedback.Failed) item {
            when {
                starting -> Text(appText("Загружаем переписку…", "Яҙышыуҙы тейәйбеҙ…"), style = CanonBody, color = CanonText)
                feedback == ArchivedChatFeedback.AccessDenied -> Text(
                    appText("Переписка недоступна.", "Яҙышыу мөмкин түгел."), style = CanonBody, color = CanonText,
                )
                else -> Text(appText("Сообщений пока нет.", "Әлегә хәбәрҙәр юҡ."), style = CanonBody, color = CanonText)
            }
        }
    }
}

private fun CompletedBookingContact.canSendNow(): Boolean =
    canSendMessage && (deadlineElapsedMs ?: 0L) > SystemClock.elapsedRealtime()
