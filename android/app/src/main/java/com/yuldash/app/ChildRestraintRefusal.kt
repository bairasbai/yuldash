package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import com.yuldash.app.data.BookingDecisionAction
import com.yuldash.app.data.CommandIntent
import kotlinx.coroutines.launch

internal const val CHILD_RESTRAINT_INCIDENT_TYPE = "rideshare_child_restraint_missing"

@Composable
internal fun childRestraintIncidentLabel(): String =
    appText("Отказ в посадке без детского кресла", "Балалар ултырғыһыҙ ултыртыуҙан баш тартыу")

@Composable
internal fun ChildRestraintRefusal(
    bookingId: Int,
    available: Boolean,
    decisions: DriverDecisionUi?,
    isCurrent: () -> Boolean,
    onApplied: () -> Unit,
) {
    if (bookingId <= 0) return
    val scope = rememberCoroutineScope()
    var confirm by remember(bookingId) { mutableStateOf(false) }
    val enabled = decisions != null && !decisions.blocked(bookingId) && isCurrent()
    AnimatedVisibility(visible = available && decisions != null) {
        TextButton(onClick = { if (enabled) confirm = true }, enabled = enabled) {
            Text(appText("Нет подходящего детского кресла", "Балаға яраҡлы ултырғыс юҡ"))
        }
    }
    if (confirm && available && decisions != null && isCurrent()) AlertDialog(
        onDismissRequest = { confirm = false },
        containerColor = CanonSurface,
        title = { Text(appText("Отказаться от посадки?", "Ултыртыуҙан баш тартырғамы?"), style = CanonTitle) },
        text = { Text(appText("Отменим бронь без штрафа водителю. Случай проверит модератор",
            "Бронь йөрөтөүсе өсөн штрафһыҙ кире алынасаҡ. Осраҡты модератор ҡараясаҡ"), style = CanonBody) },
        confirmButton = {
            TextButton(enabled = enabled, onClick = {
                if (enabled) {
                    confirm = false
                    scope.launch {
                        val result = decisions.driverStatus(bookingId, BookingDecisionAction.ChildRestraintRefusal).getOrNull()
                        if (isCurrent() && result?.state == CommandIntent.State.Applied && result.childRestraintRefusal) onApplied()
                    }
                }
            }) { Text(appText("Отказаться и открыть разбор", "Баш тартырға һәм тикшереү асырға")) }
        },
        dismissButton = { TextButton(onClick = { confirm = false }) { Text(appText("Назад", "Артҡа")) } },
    )
}

@Composable
internal fun childRestraintExplanation(reporterRole: String): String = if (reporterRole == "passenger") appText(
    "Пассажир сообщил, что при посадке не оказалось обещанного кресла или бустера. В разборе можешь описать, что случилось",
    "Юлсы ултырғанда вәғәҙә ителгән ултырғыс йәки бустер булманы тип хәбәр итте. Тикшереүҙә ни булғанын һөйләй алаһың",
) else appText(
    "Водитель сообщил, что для ребёнка нет подходящего кресла. В разборе можешь описать, что случилось",
    "Йөрөтөүсе балаға яраҡлы ултырғыс юҡ тип хәбәр итте. Тикшереүҙә ни булғанын һөйләй алаһың",
)

@Composable
internal fun childRestraintPeaceNotice(): String = appText(
    "Спасибо. По таким обращениям решение всё равно принимает Юлдаш: речь о безопасности других людей в дороге.",
    "Рәхмәт. Бындай мөрәжәғәттәр буйынса ҡарарҙы барыбер Юлдаш ҡабул итә: һүҙ юлдағы башҡа кешеләрҙең хәүефһеҙлеге тураһында.",
)
