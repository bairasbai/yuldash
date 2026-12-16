package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.DriverStatusDto
import com.yuldash.app.data.TaxiApplicationDto
import com.yuldash.app.data.TaxiWorkdayDto
import kotlinx.coroutines.isActive

internal fun taxiAdmissionConfirmed(loaded: Boolean, application: TaxiApplicationDto?, driverVerified: Boolean) =
    loaded && driverVerified && application?.status == "approved" && !application.docsExpired

internal fun DriverStatusDto.taxiDriverCheckCurrent() = verified && docsStatus in setOf("none", "verified")

/** Один экземпляр на вход. Новая попытка отменяет публикацию старого ответа. */
internal class CabinetAdmission {
    var application by mutableStateOf<TaxiApplicationDto?>(null)
        private set
    var loaded by mutableStateOf(false)
        private set
    var failed by mutableStateOf(false)
        private set
    var online by mutableStateOf(false)
        private set
    var onlineKnown by mutableStateOf(false)
        private set
    var changing by mutableStateOf(false)
        private set
    var driverVerified by mutableStateOf(false)
        private set
    private var attempt = 0L
    private var lineRevision = 0L

    val approved get() = taxiAdmissionConfirmed(loaded, application, driverVerified)

    // Продолжаем текущую смену только до явного выхода или отзыва доступа.
    fun preserveServiceWhileLoading(taxiOn: Boolean, currentSession: Boolean) =
        taxiOn && currentSession && !loaded && !failed && (!onlineKnown || online)

    fun begin(): Long {
        loaded = false
        failed = false
        application = null
        driverVerified = false
        return ++attempt
    }

    fun guest() {
        loaded = true
    }

    fun finish(ticket: Long, result: Result<TaxiApplicationDto>, statusKnown: Boolean, driverVerified: Boolean) {
        if (ticket != attempt) return
        val app = result.getOrNull()
        val missing = (result.exceptionOrNull() as? ApiException)?.status == 404
        loaded = missing || app?.status in setOf("pending", "rejected") ||
            (app?.status == "approved" && statusKnown)
        failed = !loaded
        application = app.takeIf { loaded }
        this.driverVerified = driverVerified
    }

    // Ответ чтения, начатого до смены статуса, не должен вернуть водителя на линию.
    fun statusRevision() = lineRevision

    fun observeOnline(revision: Long, value: Boolean) {
        if (revision != lineRevision || changing) return
        online = value
        onlineKnown = true
    }

    suspend fun changeLine(
        requested: Boolean,
        maySend: () -> Boolean,
        cityEnabled: suspend () -> Boolean,
        send: suspend (Boolean) -> Result<Unit>,
        onConfirmed: () -> Unit,
        onFailure: (Throwable) -> Unit,
    ) {
        if (!maySend() || (requested && (!approved || online)) || !beginChange()) return
        var confirmed: Boolean? = null
        try {
            if (requested && !cityEnabled()) return
            if (!maySend() || (requested && !approved)) return
            send(requested).onSuccess {
                confirmed = requested
                if (maySend()) onConfirmed()
            }.onFailure { if (maySend()) onFailure(it) }
        } finally {
            endChange(confirmed)
        }
    }

    private fun beginChange(): Boolean {
        if (changing) return false
        changing = true
        lineRevision++
        return true
    }

    private fun endChange(confirmed: Boolean?) {
        if (confirmed != null) {
            online = confirmed
            onlineKnown = true
        }
        lineRevision++
        changing = false
    }
}

/** Вне линии загружаем один раз, на линии обновляем раз в минуту. */
@Composable
internal fun rememberCabinetWorkday(
    meetingSession: Long,
    admission: CabinetAdmission,
    online: Boolean,
    taxiAllowed: Boolean,
): TaxiWorkdayDto? {
    var workday by remember(meetingSession) { mutableStateOf<TaxiWorkdayDto?>(null) }
    LaunchedEffect(admission, online, taxiAllowed) {
        if (!taxiAllowed || !ApiClient.isCurrentSession(meetingSession)) return@LaunchedEffect
        do {
            ApiClient.getTaxiWorkday().onSuccess {
                if (isActive && admission.approved && ApiClient.isCurrentSession(meetingSession)) workday = it
            }
            if (!online) break
            kotlinx.coroutines.delay(60_000)
        } while (isActive && admission.approved && ApiClient.isCurrentSession(meetingSession))
    }
    return workday
}

@Composable
internal fun CabinetAdmissionNotice(
    loaded: Boolean,
    failed: Boolean,
    online: Boolean,
    changing: Boolean,
    onRetry: () -> Unit,
    onOffline: () -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
        if (failed) {
            AppErrorState(
                onRetry = onRetry,
                title = appText("Не получилось проверить допуск", "Рөхсәтте тикшереп булманы"),
                text = appText("Проверь связь и повтори попытку.", "Бәйләнеште тикшереп, ҡабатлап ҡара."),
            )
        } else if (!loaded) {
            AppLoading(appText("Проверяем допуск к линии", "Линияға сығыу рөхсәтен тикшерәбеҙ"))
        }
        if (online) {
            AppButton(
                text = appText("Уйти с линии", "Линиянан төшөү"),
                onClick = onOffline,
                style = AppButtonStyle.Secondary,
                loading = changing,
            )
        }
    }
}
