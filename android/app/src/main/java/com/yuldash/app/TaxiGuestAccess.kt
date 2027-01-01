package com.yuldash.app

import android.content.Intent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.InstantOrderDto
import java.security.SecureRandom
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONObject

private class GuestAccess(
    val revision: Long,
    val active: Boolean,
    val issue: Boolean,
    val revoke: Boolean,
    val confirm: Boolean,
    val confirmed: Boolean,
    val url: String?,
)

private enum class GuestAction { Read, Issue, Revoke, Confirm }

private fun guestUrl(url: String): String {
    val origin = url.substringBefore("/taxi-guest#")
    require(origin == "https://app.yulbash.ru" ||
        (BuildConfig.DEBUG && origin == ApiClient.apiBase() &&
            origin.matches(Regex("http://(127[.]0[.]0[.]1|10[.]0[.]2[.]2|localhost)(:[0-9]{1,5})?"))))
    require(url.substringAfter("/taxi-guest#", "").matches(Regex("[0-9a-f]{64}")))
    return url
}

private suspend fun guestRequest(
    orderId: Int, generation: Long, action: GuestAction, body: JSONObject?, revision: Long?,
): Result<GuestAccess> {
    val method = when (action) {
        GuestAction.Read -> "GET"
        GuestAction.Revoke -> "DELETE"
        GuestAction.Issue, GuestAction.Confirm -> "POST"
    }
    val path = "/instant/orders/$orderId/guest-access" + when (action) {
        GuestAction.Confirm -> "/confirm"
        GuestAction.Revoke -> "?revision=${requireNotNull(revision)}"
        else -> ""
    }
    return ApiClient.authorized(method, path, body, generation, oneShot = action != GuestAction.Read,
        freshRead = action == GuestAction.Read, retryOnNetwork = false).mapCatching { response ->
        val received = response.get("revision")
        require(received is Int || received is Long)
        val active = response.get("active") as Boolean
        GuestAccess(
            (received as Number).toLong().also { require(it >= 0) }, active,
            response.get("issue_allowed") as Boolean,
            response.get("revoke_allowed") as Boolean,
            response.get("confirm_allowed") as Boolean,
            response.get("confirmed") as Boolean,
            if (action == GuestAction.Issue) {
                require(active)
                guestUrl(response.getString("url"))
            } else null,
        )
    }
}

@Composable
internal fun ClosedTaxiGuestAccess(order: InstantOrderDto, generation: Long, ownsOrder: () -> Boolean = { true }) {
    if (!order.forOther || order.role != "passenger") return
    val active = LocalTaxiCompletionActive.current
    val tab = LocalHomeTabActionGate.current
    TaxiGuestAccess(order.id, generation, driver = false, closed = true) {
        ownsOrder() && tab.isCurrent() && active(order.id)
    }
}

@Composable
internal fun TaxiGuestAccess(
    orderId: Int, generation: Long, driver: Boolean, closed: Boolean = false, isCurrent: () -> Boolean,
) {
    key(orderId, generation, driver, closed) {
        var open by remember { mutableStateOf(false) }
        val title = if (driver) appText("Код и ссылка пассажира", "Пассажирҙың коды һәм һылтанмаһы")
            else appText("Ссылка для пассажира", "Пассажир өсөн һылтанма")
        AppButton(text = title, style = AppButtonStyle.Secondary, onClick = {
            if (ApiClient.isCurrentSession(generation) && isCurrent()) open = true
        })
        if (open) GuestDialog(orderId, generation, driver, closed, title,
            isCurrent = { open && isCurrent() }, dismiss = { open = false })
    }
}

@Composable
private fun GuestDialog(
    orderId: Int, generation: Long, driver: Boolean, closed: Boolean, title: String,
    isCurrent: () -> Boolean, dismiss: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val parent by rememberUpdatedState(isCurrent)
    var access by remember { mutableStateOf<GuestAccess?>(null) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var code by remember { mutableStateOf("") }
    // Храним исходную ревизию и ключ вместе только до ответа или закрытия окна.
    var pending by remember { mutableStateOf<JSONObject?>(null) }
    val failed = appText("Не получилось. Проверь связь и повтори.", "Булманы. Бәйләнеште тикшереп ҡабатла.")
    val unavailable = appText("Сейчас доступ закрыт.", "Әлегә инеп булмай.")
    val wrongCode = appText("Проверь код у пассажира.", "Кодты пассажирҙан аныҡла.")
    val changed = appText("Доступ изменился. Проверь статус.", "Инеү хоҡуғы үҙгәрҙе. Хәлде тикшер.")
    fun current() = scope.isActive && ApiClient.isCurrentSession(generation) && parent()

    fun submit(action: GuestAction) {
        if (busy || !current()) return
        if (closed && action != GuestAction.Read && action != GuestAction.Revoke) return
        val revision = access?.revision
        if (action == GuestAction.Revoke && (driver || access?.revoke != true)) return
        if (action == GuestAction.Confirm && (!driver || access?.confirm != true || code.length != 8)) return
        val body = when (action) {
            GuestAction.Issue -> pending ?: run {
                val revision = access?.takeIf { it.issue }?.revision ?: return
                val key = ByteArray(32).also { SecureRandom().nextBytes(it) }
                    .joinToString("") { "%02x".format(it.toInt() and 255) }
                JSONObject().put("revision", revision).put("key", key).also { pending = it }
            }
            GuestAction.Confirm -> JSONObject().put("code", code)
            else -> null
        }
        busy = true
        error = null
        scope.launch {
            val result = guestRequest(orderId, generation, action, body, revision)
            if (!current()) return@launch
            val status = (result.exceptionOrNull() as? ApiException)?.status
            val refresh = status == 409 && action != GuestAction.Read
            val next = if (refresh) guestRequest(orderId, generation, GuestAction.Read, null, null) else result
            ApiClient.runIfCurrentSession(generation) {
                if (!current()) return@runIfCurrentSession
                busy = false
                if (result.isSuccess || status in listOf(400, 403, 404, 409, 422)) pending = null
                if (action == GuestAction.Confirm && status == 400) {
                    error = wrongCode
                    return@runIfCurrentSession
                }
                access = next.getOrNull()
                code = ""
                error = when {
                    refresh && next.isSuccess -> changed
                    next.isSuccess -> null
                    status == 404 || status == 403 -> unavailable
                    else -> failed
                }
            }
        }
    }
    LaunchedEffect(Unit) { submit(GuestAction.Read) }
    val state = access
    AlertDialog(
        onDismissRequest = dismiss,
        containerColor = CanonSurface,
        title = { Text(title, style = CanonHeading, color = CanonText) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
                if (closed && state?.revoke == true) Text(
                    appText("После отзыва пассажир больше не сможет открыть поездку по ссылке.",
                        "Һылтанманы кире алғас, пассажир уның аша сәфәрҙе аса алмаясаҡ."),
                    style = CanonBody, color = CanonText,
                )
                if (!closed) Text(if (driver) appText("После посадки сверь код с экрана пассажира. Запасная ссылка даёт просмотр и помощь без права оценки.",
                    "Пассажир ултырғас, уның экранындағы кодты тикшер. Өҫтәмә һылтанма аша сәфәрҙе күреп, ярҙам һорап була. Баһа ҡуйып булмай.")
                else appText("Отправь ссылку только пассажиру. Он увидит поездку и сможет попросить о помощи. После сверки кода с водителем сможет поставить оценку.",
                    "Һылтанманы пассажирға ғына ебәр. Ул сәфәрҙе күрер һәм ярҙам һорай алыр. Йөрөтөүсе кодты тикшергәс, баһа ҡуя алыр."),
                    style = CanonBody, color = CanonText)
                error?.let { Text(it, style = CanonBody, color = CanonRed) }
                if (busy) {
                    Text(appText("Подожди…", "Көтөп тор…"), style = CanonBody, color = CanonMuted)
                } else if (state == null) {
                    AppButton(text = appText("Повторить", "Ҡабатларға"), onClick = {
                        submit(if (pending != null) GuestAction.Issue else GuestAction.Read)
                    })
                } else {
                    Text(when {
                        driver && state.confirmed -> appText("Посадка подтверждена", "Ултырыу раҫланды")
                        state.active -> appText("Ссылка действует", "Һылтанма эшләй")
                        closed || state.issue -> appText("Действующей ссылки нет", "Ғәмәлдәге һылтанма юҡ")
                        else -> unavailable
                    }, style = CanonBodyStrong, color = CanonText)
                    if (driver && state.confirm && !state.confirmed) {
                        OutlinedTextField(
                            value = code,
                            onValueChange = { value ->
                                val input = value.trim().lowercase()
                                if (input.matches(Regex("[0-9a-f]{0,8}"))) code = input
                            },
                            singleLine = true, modifier = Modifier.fillMaxWidth(),
                            label = { Text(appText("Код из 8 знаков", "8 билдәле код")) },
                            shape = CanonFieldShape, textStyle = CanonBody,
                            colors = OutlinedTextFieldDefaults.colors(
                                focusedTextColor = CanonText, unfocusedTextColor = CanonText,
                                focusedBorderColor = CanonGreen2, unfocusedBorderColor = CanonBorder,
                                focusedLabelColor = CanonGreen2, unfocusedLabelColor = CanonMuted, cursorColor = CanonGreen2,
                            ),
                        )
                        AppButton(text = appText("Подтвердить код", "Кодты раҫларға"),
                            enabled = code.length == 8, onClick = { submit(GuestAction.Confirm) })
                    }
                    if (state.url != null) {
                        AppButton(text = appText("Отправить пассажиру", "Пассажирға ебәрергә"), onClick = {
                            if (!busy && current() && access === state) {
                                val send = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, state.url)
                                runCatching { context.startActivity(Intent.createChooser(send, title)) }
                                    .onFailure { error = failed }
                            }
                        })
                    } else if (!closed && state.issue) {
                        if (state.active) Text(
                            appText("Старая ссылка и подтверждение кода перестанут действовать.",
                                "Элекке һылтанма һәм кодты раҫлау ғәмәлдән сығасаҡ."),
                            style = CanonCaption, color = CanonMuted,
                        )
                        AppButton(text = when {
                            driver -> appText("Создать запасную ссылку", "Өҫтәмә һылтанма яһарға")
                            state.active -> appText("Заменить ссылку", "Һылтанманы алмаштырырға")
                            else -> appText("Создать ссылку", "Һылтанма яһарға")
                        }, onClick = { submit(GuestAction.Issue) })
                    }
                    if (!driver && state.revoke) {
                        AppButton(text = appText("Отозвать ссылку", "Һылтанманы кире алырға"),
                            style = AppButtonStyle.Secondary, onClick = { submit(GuestAction.Revoke) })
                    }
                    if (driver && !state.confirm && state.url == null) {
                        AppButton(text = appText("Обновить", "Яңыртыу"), style = AppButtonStyle.Secondary,
                            onClick = { submit(GuestAction.Read) })
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = dismiss) { Text(appText("Закрыть", "Ябырға"), style = CanonButton, color = CanonGreen2) }
        },
    )
}
