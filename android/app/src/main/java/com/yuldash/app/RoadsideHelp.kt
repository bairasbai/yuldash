package com.yuldash.app

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationManager
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.key
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.core.content.ContextCompat
import com.yuldash.app.data.ApiClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * «Застрял на трассе» — мягкий сигнал помощи для попутки, такси и доставки.
 * Обёртка хранит форму у своего блока. Попутка держит её выше прокручиваемой строки,
 * чтобы обновление списка не закрыло диалог и не потеряло подтверждение.
 */
@Composable
fun RoadsideHelpAction(
    key: Any?,
    modifier: Modifier = Modifier,
    ownerGeneration: Long? = null,
    isCurrentParent: () -> Boolean = { true },
    send: suspend (Double?, Double?, Long) -> Result<ApiClient.RoadsideResult>,
) {
    val generation = remember { ownerGeneration ?: ApiClient.queueSessionGeneration() }
    if (ownerGeneration != null && ownerGeneration != generation) return
    val action = rememberRoadsideHelpState(key, generation, isCurrentParent) ?: return
    RoadsideHelpControl(action, modifier)
    RoadsideHelpDialog(action, send)
}

@Composable
internal fun rememberRoadsideHelpState(
    target: Any?,
    generation: Long,
    isCurrentParent: () -> Boolean,
): RoadsideHelpState? {
    val session by ApiClient.sessionChanges.collectAsState()
    if (session != generation || !ApiClient.isCurrentSession(generation)) return null
    return key(target, generation) {
        val context = LocalContext.current.applicationContext
        val scope = rememberCoroutineScope()
        val currentParent by rememberUpdatedState(isCurrentParent)
        remember(context) { RoadsideHelpState(context, generation, scope) { currentParent() } }
    }
}

private fun Context.hasRoadsideLocationPermission(): Boolean = try {
    ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) ==
        PackageManager.PERMISSION_GRANTED
} catch (_: RuntimeException) {
    false
}

internal fun Context.roadsideFixAtConfirmation(): Location? {
    return try {
        if (!hasRoadsideLocationPermission()) return null
        val manager = getSystemService(LocationManager::class.java) ?: return null
        val selected = listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER, LocationManager.PASSIVE_PROVIDER)
            .mapNotNull { provider ->
                val fix = try {
                    manager.getLastKnownLocation(provider)
                } catch (_: IllegalArgumentException) {
                    null
                }
                freshSosLocation(fix, hasRoadsideLocationPermission())
            }
            .maxByOrNull { it.elapsedRealtimeNanos }
        // While reading later providers, permission may be revoked or the selected fix may expire.
        freshSosLocation(selected, hasRoadsideLocationPermission())
    } catch (_: RuntimeException) {
        null
    }
}

internal class RoadsideHelpState(
    private val context: Context,
    private val generation: Long,
    private val scope: CoroutineScope,
    private val isCurrentParent: () -> Boolean,
) {
    private var openingVersion = 0
    var confirmation by mutableStateOf<Int?>(null)
        private set
    var busy by mutableStateOf(false)
        private set
    var result by mutableStateOf<ApiClient.RoadsideResult?>(null)
        private set

    private fun isCurrent() = scope.isActive && ApiClient.isCurrentSession(generation) && isCurrentParent()

    private fun commit(action: () -> Unit) {
        ApiClient.runIfCurrentSession(generation) { if (isCurrent()) action() }
    }

    fun open() = commit {
        if (!busy && result == null && confirmation == null) confirmation = ++openingVersion
    }

    fun dismiss(opening: Int) = commit {
        if (!busy && confirmation == opening) confirmation = null
    }

    fun submit(
        opening: Int,
        send: suspend (Double?, Double?, Long) -> Result<ApiClient.RoadsideResult>,
        onFailure: (Throwable) -> Unit,
    ) {
        var accepted = false
        commit {
            if (!busy && result == null && confirmation == opening) {
                busy = true
                accepted = true
            }
        }
        if (!accepted) return
        val point = context.roadsideFixAtConfirmation()
        scope.launch(Dispatchers.Main.immediate) {
            try {
                if (!isCurrent()) return@launch
                val fresh = point?.let { freshSosLocation(it, context.hasRoadsideLocationPermission()) }
                send(fresh?.latitude, fresh?.longitude, generation)
                    .onSuccess { receipt ->
                        commit {
                            result = receipt
                            confirmation = null
                        }
                    }
                    .onFailure { commit { onFailure(it) } }
            } finally {
                busy = false
            }
        }
    }
}

@Composable
internal fun RoadsideHelpControl(action: RoadsideHelpState, modifier: Modifier = Modifier) {
    val result = action.result
    if (result == null) {
        RoadsideHelpButton(sending = action.busy, sent = false, onClick = action::open, modifier = modifier)
        return
    }
    Surface(color = CanonWarnBg, shape = CanonItemShape, modifier = modifier) {
        Text(
            when {
                result.deliveryUnconfirmed -> appText(
                    "Сигнал уже сохранён в Юлдаш. Доставка сообщений не подтверждена. Позвони 112 и близким, если можешь.",
                    "Сигнал Юлдашта һаҡланған. Хәбәрҙәрҙең барып етеүе раҫланмаған. Мөмкин булһа, 112-гә һәм яҡындарыңа шылтырат.",
                )
                result.notified > 0 -> appText(
                    "Сигнал сохранён в Юлдаш. Попробуем отправить сообщение близким. Если можешь, позвони им и 112 сам.",
                    "Сигнал Юлдашта һаҡланды. Яҡындарыңа хәбәр ебәреп ҡарайбыҙ. Мөмкин булһа, уларға һәм 112-гә үҙең шылтырат.",
                )
                result.contactsTotal == 0 -> appText(
                    "Сигнал сохранён в Юлдаш. Близких в списке нет — добавь их " +
                        "в «Доверенных», чтобы в следующий раз им тоже ушло SMS.",
                    "Сигнал Юлдашта һаҡланды. Яҡындар исемлектә юҡ — уларҙы " +
                        "«Ышаныслы кешеләр»гә өҫтә, киләһе юлы SMS уларға ла китһен.",
                )
                else -> appText(
                    "Сигнал сохранён в Юлдаш. Сообщение близким сейчас не " +
                        "уходит — позвони им сам, если можешь.",
                    "Сигнал Юлдашта һаҡланды. Яҡындарға хәбәр хәҙер китмәй — " +
                        "мөмкин булһа, үҙең шылтырат.",
                )
            },
            color = CanonWarn,
            style = CanonCaption,
            modifier = Modifier.fillMaxWidth().padding(CanonSpace.md),
        )
    }
}

@Composable
internal fun RoadsideHelpDialog(
    action: RoadsideHelpState,
    send: suspend (Double?, Double?, Long) -> Result<ApiClient.RoadsideResult>,
) {
    val opening = action.confirmation ?: return
    val context = LocalContext.current
    val failMsg = appText(
        "Не удалось подтвердить отправку. Проверь связь, повтори сигнал или позвони 112 и близким, если можешь.",
        "Ебәрелеүҙе раҫлап булманы. Бәйләнеште тикшер, сигналды ҡабатла йәки, мөмкин булһа, 112-гә һәм яҡындарыңа шылтырат.",
    )
    AlertDialog(
        onDismissRequest = { action.dismiss(opening) },
        containerColor = CanonSurface,
        title = {
            Text(
                appText("Позвать помощь?", "Ярҙам саҡырырғамы?"),
                color = CanonText, fontWeight = FontWeight.Bold,
            )
        },
        text = {
            Text(
                appText(
                    "Отправим сигнал в Юлдаш. Если место доступно, приложим его. Если угрожает опасность — звони 112.",
                    "Юлдашҡа сигнал ебәрәбеҙ. Урын билдәле булһа, уны ла өҫтәйбеҙ. Хәүеф янаһа — 112-гә шылтырат.",
                ),
                color = CanonMuted, style = CanonCaption,
            )
        },
        confirmButton = {
            TextButton(enabled = !action.busy, onClick = {
                action.submit(opening, send) {
                    android.widget.Toast.makeText(context, serverSaid(it, failMsg), android.widget.Toast.LENGTH_LONG).show()
                }
            }) {
                Text(
                    appText("Позвать помощь", "Ярҙам саҡырыу"),
                    color = CanonWarn, fontWeight = FontWeight.Bold,
                )
            }
        },
        dismissButton = {
            TextButton(enabled = !action.busy, onClick = { action.dismiss(opening) }) {
                Text(appText("Отмена", "Кире алыу"), color = CanonMuted)
            }
        },
    )
}

/**
 * Красный SOS в рабочем экране курьера.
 *
 * Почему отдельно от мягкой кнопки. Довод, которым добавили «застрял на трассе», для настоящей
 * опасности звучит сильнее: курьер едет ОДИН, рядом нет пассажира, который заметит беду.
 * Мягкую кнопку ему дали, а красная осталась только на вкладке «Карта» — в беде человек
 * не ходит по вкладкам (аудит 2026-08-06).
 *
 * Ведёт на общий экран SOS (звонок 112/102/103 + сигнал близким и дежурному), а не шлёт сигнал
 * молча: в опасности выбор «кому звонить» должен остаться у человека.
 *
 * @param route подпись-контекст дежурному («Доставка #12 Баймак → Сибай»). У сигнала нет поля
 *              под доставку, а знать, что человек был в рейсе, дежурному нужно — поэтому она
 *              уходит в заметку сигнала, тем же путём, каким туда попадают координаты.
 */
@Composable
internal fun CourierSosButton(route: String, modifier: Modifier = Modifier) {
    AppButton(
        text = appText("SOS — нужна помощь", "SOS — ярҙам кәрәк"),
        onClick = { NavSignals.openSosWithNote.value = route },
        style = AppButtonStyle.Danger,
        icon = Icons.Default.Shield,
        modifier = modifier.fillMaxWidth(),
    )
}
