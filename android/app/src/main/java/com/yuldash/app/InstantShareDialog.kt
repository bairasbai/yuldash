package com.yuldash.app

import android.widget.Toast
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Person
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.referentialEqualityPolicy
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ContactDto
import com.yuldash.app.data.ContactsRepository
import com.yuldash.app.data.TripShareDto
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/** Выбор близкого для шаринга такси-заказа: сервер заводит ссылку live-поездки (B7c), а пассажиру
 *  тут же показываем её — скопировать или отправить самому (share-sheet). SMS не обещаем: на проде они выключены.
 *  Состояния честные: загрузка / пусто (подсказка добавить контакт) / список / ошибка / ссылка. */
@Composable
internal fun InstantShareDialog(
    orderId: Int, onDismiss: () -> Unit,
    ownerGeneration: Long? = null,
    isCurrentParent: () -> Boolean = { true },
    readShares: suspend (Int, Long) -> Result<List<TripShareDto>> = { id, generation ->
        ApiClient.getInstantShares(id, expectedGeneration = generation)
    },
    operations: InstantShareOperations = DefaultInstantShareOperations,
) {
    val generation = remember { ownerGeneration ?: ApiClient.queueSessionGeneration() }
    val session by ApiClient.sessionChanges.collectAsState()
    if (session != generation || !ApiClient.isCurrentSession(generation) ||
        (ownerGeneration != null && ownerGeneration != generation)) return
    key(orderId, generation) { InstantShareContent(orderId, onDismiss, generation, isCurrentParent, readShares, operations) }
}

internal class InstantShareOperations(
    val contacts: suspend (Long) -> Result<List<ContactDto>> = { generation ->
        ContactsRepository.shared.read(generation)
    },
    val create: suspend (Int, Int, Long) -> Result<TripShareDto?> = { id, contact, generation ->
        ApiClient.shareInstantTrip(id, contact, expectedGeneration = generation)
    },
    val revoke: suspend (Int, Int, Long) -> Result<Unit> = { id, share, generation ->
        ApiClient.revokeInstantShare(id, share, expectedGeneration = generation)
    },
)

internal val DefaultInstantShareOperations = InstantShareOperations()

private data class PendingInstantShareMutation(
    val contactId: Int? = null,
    val share: TripShareDto? = null,
    val error: Throwable,
)

private fun TripShareDto.isActiveTaxiShare(nowMs: Long = System.currentTimeMillis()): Boolean =
    !link.isNullOrBlank() && (expiresAtMs ?: 0L) > nowMs

@Composable
private fun InstantShareContent(
    orderId: Int,
    onDismiss: () -> Unit,
    generation: Long,
    isCurrentParent: () -> Boolean,
    readShares: suspend (Int, Long) -> Result<List<TripShareDto>>,
    operations: InstantShareOperations,
) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val parentState = remember { mutableStateOf(isCurrentParent, referentialEqualityPolicy()) }
    parentState.value = isCurrentParent
    val currentParent by parentState
    // Observe parent state in composition, including while the pending branch hides the link.
    val parentIsCurrent = currentParent()
    val parentContext = remember { object { var wasCurrent = true; var revision = 0L } }
    SideEffect {
        if (parentContext.wasCurrent && !parentIsCurrent) parentContext.revision++
        parentContext.wasCurrent = parentIsCurrent
    }
    val readerState = remember { mutableStateOf(readShares, referentialEqualityPolicy()) }
    readerState.value = readShares
    val currentReadShares by readerState
    val currentOperations by rememberUpdatedState(operations)
    val dismiss by rememberUpdatedState(onDismiss)
    var closed by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var loading by remember { mutableStateOf(true) }
    fun isCurrent() = scope.isActive && !closed && ApiClient.isCurrentSession(generation) && currentParent()
    fun commit(action: () -> Unit) { ApiClient.runIfCurrentSession(generation) { if (isCurrent()) action() } }
    fun commitContext(revision: Long, action: () -> Unit) {
        commit { if (parentContext.revision == revision) action() }
    }
    fun close() { commit { closed = true; dismiss() } }
    var contacts by remember { mutableStateOf<List<ContactDto>?>(null) }
    var loadError by remember { mutableStateOf(false) }
    var loadErrorText by remember { mutableStateOf<String?>(null) }   // объяснение сервера; null — обрыв сети
    // Это единственный путь дать близкому live-ссылку во время поездки: ошибка без «Повторить»
    // была тупиком прямо посреди дороги (аудит P1-7).
    var contactsTick by remember { mutableIntStateOf(0) }
    var liveLink by remember { mutableStateOf<String?>(null) }   // ссылка после share (B7c)
    // Приватность: активные ссылки этого заказа (сервер отдаёт GET shares) + отозвать.
    var activeShares by remember { mutableStateOf<List<TripShareDto>>(emptyList()) }
    var pending by remember { mutableStateOf<PendingInstantShareMutation?>(null) }
    LaunchedEffect(activeShares) {
        val deadline = activeShares.mapNotNull { it.expiresAtMs }.minOrNull() ?: return@LaunchedEffect
        delay((deadline - System.currentTimeMillis()).coerceAtLeast(0L))
        commit {
            activeShares = activeShares.filter { it.isActiveTaxiShare() }
            if (activeShares.none { it.link == liveLink }) liveLink = null
        }
    }
    // SMS на проде выключены, поэтому не обещаем их: ссылка готова, а отправляет её сам пассажир (как в попутке).
    val sharedMsg = appText("Ссылка готова", "Һылтанма әҙер")
    val shareFailMsg = appText("Не получилось. Повтори.", "Булманы. Ҡабатла.")
    val revokedMsg = appText("Ссылка отозвана", "Һылтанма кире алынды")
    // A failed mutation may already be committed. Read the full list before allowing another action.
    suspend fun recheck(attempt: PendingInstantShareMutation) {
        if (!isCurrent() || pending !== attempt) return
        val parentRevision = parentContext.revision
        val fresh = currentReadShares(orderId, generation)
        commit {
            if (pending !== attempt || parentContext.revision != parentRevision) return@commit
            fresh.onSuccess { shares ->
                activeShares = shares.filter { it.isActiveTaxiShare() }
                if (liveLink != null && activeShares.none { it.link == liveLink }) liveLink = null
                pending = null
                if (attempt.contactId != null) {
                    val stored = activeShares.firstOrNull { it.contactId == attempt.contactId }
                    if (stored != null) {
                        // Existence does not prove SMS delivery; do not show the normal SMS toast.
                        liveLink = stored.link
                    } else {
                        Toast.makeText(ctx, serverSaid(attempt.error, shareFailMsg), Toast.LENGTH_LONG).show()
                        close()
                    }
                } else if (activeShares.none { it.id == attempt.share?.id }) {
                    Toast.makeText(ctx, revokedMsg, Toast.LENGTH_SHORT).show()
                } else {
                    Toast.makeText(ctx, serverSaid(attempt.error, shareFailMsg), Toast.LENGTH_LONG).show()
                }
            }
            // Failed/schema-invalid GET keeps the pending state and retires all stale actions.
        }
    }
    fun clearBusy() { ApiClient.runIfCurrentSession(generation) { if (scope.isActive) busy = false } }
    fun retireUnsent(attempt: PendingInstantShareMutation) {
        // Only call before entering the operation: no server result is unknown yet.
        ApiClient.runIfCurrentSession(generation) {
            if (scope.isActive && pending === attempt) pending = null
        }
    }
    fun retryPending() {
        var attempt: PendingInstantShareMutation? = null
        commit { if (!busy && !loading && pending != null) { busy = true; attempt = pending } }
        attempt?.let { current -> scope.launch { try { recheck(current) } finally { clearBusy() } } }
    }
    fun retireLoad() {
        // Clearing private data is safe even while the mounted parent's lease is absent.
        ApiClient.runIfCurrentSession(generation) {
            if (scope.isActive && !closed) { contacts = emptyList(); loadError = true; loading = false }
        }
    }
    LaunchedEffect(contactsTick) {
        if (!isCurrent()) { retireLoad(); return@LaunchedEffect }
        val parentRevision = parentContext.revision
        commit { loading = true; contacts = null; loadError = false; loadErrorText = null }
        val loaded = currentOperations.contacts(generation)
        if (!isCurrent() || parentContext.revision != parentRevision) { retireLoad(); return@LaunchedEffect }
        if (loaded.isFailure) {
            commit { loadError = true; loadErrorText = serverText(loaded.exceptionOrNull()); contacts = emptyList(); loading = false }
            return@LaunchedEffect
        }
        val shares = currentReadShares(orderId, generation)
        if (!isCurrent() || parentContext.revision != parentRevision) { retireLoad(); return@LaunchedEffect }
        commitContext(parentRevision) {
            contacts = loaded.getOrThrow()
            shares.onSuccess { items -> activeShares = items.filter { it.isActiveTaxiShare() } }
                .onFailure { loadError = true; loadErrorText = serverText(it) }
            loading = false
        }
    }
    val shownLink = liveLink
    AlertDialog(
        onDismissRequest = ::close,
        containerColor = CanonSurface,
        title = {
            Text(
                if (liveLink != null) appText("Ссылка для близкого", "Яҡын кеше өсөн һылтанма")
                else appText("Поделиться поездкой", "Сәфәр менән бүлешеү"),
                color = CanonText, fontWeight = FontWeight.Bold,
            )
        },
        text = {
            val list = contacts
            val link = liveLink
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                when {
                    pending != null -> {
                        if (busy) CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp, color = CanonGreen2)
                        else AppErrorState(
                            onRetry = ::retryPending,
                            title = appText("Не удалось проверить ссылку", "Һылтанманы тикшереп булманы"),
                            text = appText("Доступ мог измениться. Повтори проверку перед новым действием.", "Инеү мөмкинлеге үҙгәргән булыуы мөмкин. Яңы ғәмәл алдынан ҡабат тикшер."),
                        )
                    }
                    link != null -> LiveLinkCard(link, ownerGeneration = generation,
                        isCurrentParent = {
                            isCurrent() && !busy && !loading && !loadError && pending == null && liveLink == link &&
                                activeShares.any { it.link == link && it.isActiveTaxiShare() }
                        })
                    list == null -> Row(verticalAlignment = Alignment.CenterVertically) {
                        CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp, color = CanonGreen2)
                        Spacer(Modifier.width(8.dp))
                        Text(appText("Загружаем близких…", "Яҡындарҙы йөкләйбеҙ…"), color = CanonMuted, fontSize = 14.sp)
                    }
                    loadError -> AppErrorState(
                        onRetry = { commit { if (!loading && !busy && loadError) { loading = true; contactsTick++ } } },
                        title = appText("Не удалось загрузить близких", "Яҡындарҙы йөкләп булманы"),
                        text = loadErrorText ?: appText(
                            "Проверь интернет и повтори — список никуда не пропал.",
                            "Интернетты тикшереп ҡабатла — исемлек юғалманы.",
                        ),
                    )
                    list.isEmpty() -> Text(appText("Добавь близкого в «Доверенные контакты» в профиле — и делись поездкой в одно касание.",
                        "Профилдә «Ышаныслы кешеләр»гә яҡыныңды өҫтә — сәфәр менән бер баҫыуҙа бүлеш."), color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp)
                    else -> Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        list.forEach { c ->
                            Row(
                                Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp))
                                    .clickable(enabled = !busy && !loading && !loadError && pending == null) {
                                        var attempt: PendingInstantShareMutation? = null
                                        var parentRevision = 0L
                                        commit { if (!busy && !loading && !loadError && pending == null && liveLink == null && contacts?.contains(c) == true) {
                                            busy = true; parentRevision = parentContext.revision
                                            attempt = PendingInstantShareMutation(contactId = c.id, error = java.io.IOException())
                                            pending = attempt
                                        } }
                                        attempt?.let { current -> scope.launch {
                                            try {
                                            if (!isCurrent() || parentContext.revision != parentRevision || pending !== current) { retireUnsent(current); return@launch }
                                            currentOperations.create(orderId, c.id, generation)
                                                .onSuccess { share ->
                                                    commitContext(parentRevision) {
                                                        if (pending !== current) return@commitContext
                                                        if (share == null || share.contactId == c.id) {
                                                            pending = null
                                                            if (share != null && !share.isActiveTaxiShare()) {
                                                                Toast.makeText(ctx, shareFailMsg, Toast.LENGTH_LONG).show()
                                                                return@commitContext
                                                            }
                                                            Toast.makeText(ctx, "$sharedMsg: ${c.name}", Toast.LENGTH_SHORT).show()
                                                            if (share != null) {
                                                                activeShares = activeShares.filterNot { it.id == share.id } + share
                                                                if (!share.link.isNullOrBlank()) liveLink = share.link
                                                            } else close()
                                                        }
                                                    }
                                                }
                                                .onFailure {
                                                    val failed = current.copy(error = it)
                                                    commitContext(parentRevision) { if (pending === current) pending = failed }
                                                    recheck(failed)
                                                }
                                            } finally { clearBusy() }
                                        } }
                                    }
                                    .padding(horizontal = 8.dp, vertical = 12.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Icon(Icons.Default.Person, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(20.dp))
                                Spacer(Modifier.width(8.dp))
                                Column {
                                    Text(c.name, color = CanonText, fontSize = 16.sp, fontWeight = FontWeight.Bold)
                                    if (c.relation.isNotBlank()) Text(c.relation, color = CanonMuted, fontSize = 12.sp)
                                }
                            }
                        }
                    }
                }
                // Приватность (B7c): активные ссылки заказа + «Отозвать» (сгорит /t/{token}, SMS-статусы стоп).
                if (!loadError && pending == null && activeShares.isNotEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    Text(appText("Активные ссылки", "Әүҙем һылтанмалар"), color = CanonMuted, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                    activeShares.forEach { share ->
                        val name = contacts?.firstOrNull { it.id == share.contactId }?.name
                            ?: appText("Близкий", "Яҡын кеше")
                        Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                            Icon(Icons.Default.Person, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.width(8.dp))
                            Text(name, color = CanonText, fontSize = 14.sp, modifier = Modifier.weight(1f), maxLines = 1)
                            TextButton(enabled = !busy && !loading && !loadError && pending == null, onClick = {
                                var attempt: PendingInstantShareMutation? = null
                                var parentRevision = 0L
                                commit { if (!busy && !loading && !loadError && pending == null && activeShares.contains(share) && share.isActiveTaxiShare()) {
                                    busy = true; parentRevision = parentContext.revision
                                    attempt = PendingInstantShareMutation(share = share, error = java.io.IOException())
                                    pending = attempt
                                } }
                                attempt?.let { current -> scope.launch {
                                    try {
                                        if (!isCurrent() || parentContext.revision != parentRevision || pending !== current) { retireUnsent(current); return@launch }
                                        currentOperations.revoke(orderId, share.id, generation)
                                        .onSuccess {
                                            commitContext(parentRevision) {
                                                if (pending !== current) return@commitContext
                                                pending = null
                                                activeShares = activeShares.filterNot { it.id == share.id }
                                                if (liveLink == share.link) liveLink = null
                                                Toast.makeText(ctx, revokedMsg, Toast.LENGTH_SHORT).show()
                                            }
                                        }
                                        .onFailure {
                                            val failed = current.copy(error = it)
                                            commitContext(parentRevision) { if (pending === current) pending = failed }
                                            recheck(failed)
                                        }
                                    } finally { clearBusy() }
                                } }
                            }, modifier = Modifier.heightIn(min = 48.dp)) {
                                Text(appText("Отозвать", "Кире алыу"), color = CanonRed, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            if (shownLink != null && pending == null && !loadError) TextButton(enabled = !busy, onClick = { commit { if (!busy && !loading && pending == null && !loadError && liveLink == shownLink) liveLink = null } }) {
                Text(appText("Поделиться ещё", "Йәнә бүлешеү"), color = CanonGreen2, fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(onClick = ::close) { Text(appText("Закрыть", "Ябыу"), color = CanonMuted) }
        },
    )
}
