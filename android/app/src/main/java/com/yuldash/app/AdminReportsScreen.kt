package com.yuldash.app

import android.widget.Toast
import androidx.compose.foundation.layout.padding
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
import kotlinx.coroutines.launch

/**
 * Админ: жалобы пользователей — умная обёртка. Держит стейт, грузит список, ходит в ApiClient.
 * Весь рендер вынесен в чистый [AdminReportsContent] → его покрывают Robolectric-тесты на JVM.
 */
@Composable
internal fun AdminReportsScreen(onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    var list by remember { mutableStateOf<List<com.yuldash.app.data.AdminReportDto>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    val loadErr = appText("Не удалось загрузить. Проверь интернет.", "Йөкләп булманы. Интернетты тикшер.")
    val doneMsg = appText("Готово", "Әҙер")
    val pauseSet = appText("Ручная пауза установлена. Попутка работает.", "Ҡулдан пауза ҡуйылды. Юлдаш эшләй.")
    val pauseCleared = appText("Ручная пауза снята.", "Ҡулдан ҡуйылған пауза алынды.")
    val pauseRemains = appText(
        "Ручная пауза снята. Другие ограничения ещё действуют.",
        "Ҡулдан ҡуйылған пауза алынды. Башҡа сикләүҙәр әле ғәмәлдә.",
    )
    val actionErr = appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла.")
    // error отделяет «сеть упала» от «жалоб нет» — иначе сбой выглядит как «всё хорошо».
    fun reload() {
        loading = true; error = null
        screenTrace { "экран Жалобы: reload() позвали (поток ${Thread.currentThread().name})" }
        scope.launch {
            screenTrace { "экран Жалобы: корутина стартовала (поток ${Thread.currentThread().name})" }
            val r = ApiClient.getAdminReports()
            screenTrace { "экран Жалобы: результат вернулся, успех=${r.isSuccess} (поток ${Thread.currentThread().name})" }
            r.onSuccess { list = it }.onFailure { error = loadErr }
            loading = false
            screenTrace { "экран Жалобы: стейт записан, loading=false (поток ${Thread.currentThread().name})" }
        }
    }
    fun <T> act(message: (T) -> String = { doneMsg }, block: suspend () -> Result<T>) {
        scope.launch {
            block().onSuccess { result -> Toast.makeText(ctx, message(result), Toast.LENGTH_SHORT).show(); reload() }
                .onFailure { Toast.makeText(ctx, serverSaid(it, actionErr), Toast.LENGTH_LONG).show() }
        }
    }
    LaunchedEffect(Unit) { reload() }
    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Жалобы", "Ялыуҙар"), onBack) }) { padding ->
        AdminReportsContent(
            loading = loading,
            error = error,
            reports = list,
            onRetry = { reload() },
            modifier = Modifier.padding(padding),
            onResolve = { r, keepPause -> act { ApiClient.adminResolveReport(r.id, resolution = "", keepPause = keepPause) } },
            onReject = { r -> act { ApiClient.adminRejectReport(r.id) } },
            onPause = { userId -> act({ pauseSet }) { ApiClient.adminQualityPause(userId, hours = 72) } },
            onUnpause = { userId ->
                act({ remains: Boolean -> if (remains) pauseRemains else pauseCleared }) {
                    ApiClient.adminQualityUnpause(userId)
                }
            },
        )
    }
}
