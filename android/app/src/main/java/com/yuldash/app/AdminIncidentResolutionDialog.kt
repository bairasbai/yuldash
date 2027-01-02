package com.yuldash.app

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.RadioButtonChecked
import androidx.compose.material.icons.filled.RadioButtonUnchecked
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.IncidentDto
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

private data class ResolutionUi(val key: String, val ru: String, val ba: String, val strike: Boolean)

internal const val CONTROL_CALL_REVIEW_TYPE = "control_call_review"
private val controlCallOutcomes = listOf("boarded", "not_boarded")

@Composable
internal fun controlCallReviewLabel() = appText("Сверка контрольного звонка", "Тикшереү шылтыратыуын асыҡлау")

@Composable
internal fun controlCallOutcomeLabel(resolution: String): String = when (resolution) {
    "boarded" -> appText("Пассажир сел", "Юлсы ултырҙы")
    "not_boarded" -> appText("Пассажир не сел", "Юлсы ултырманы")
    else -> incidentResolutionLabel(resolution)
}

private val resolutionOptions = listOf(
    ResolutionUi("dismissed", "Не подтвердилось", "Раҫланманы", false),
    ResolutionUi("mutual_resolved", "Договорились", "Килештеләр", false),
    ResolutionUi("warning", "Предупреждение", "Иҫкәртеү", false),
    ResolutionUi("strike", "Страйк", "Страйк", true),
    ResolutionUi("suspend", "Пауза аккаунта", "Аккаунт паузаһы", true),
)

private data class FaultUi(val key: String, val ru: String, val ba: String)

private val faultOptions = listOf(
    FaultUi("respondent", "Вторая сторона", "Икенсе яҡ"),
    FaultUi("reporter", "Заявитель", "Ялыусы"),
    FaultUi("both", "Оба", "Икеһе лә"),
    FaultUi("none", "Никто", "Бер кем дә"),
    FaultUi("unclear", "Не ясно", "Асыҡ түгел"),
)

@Composable
internal fun incidentResolutionLabel(key: String): String = when (key) {
    "taxi_boarding_restore" -> appText("Заказ возвращён на подачу", "Заказ ултыртыу этабына ҡайтарылды")
    "taxi_boarding_keep" -> appText("Поездка продолжается", "Сәфәр дауам итә")
    "taxi_boarding_no_trip" -> appText("Поездка не состоялась", "Сәфәр булманы")
    "dismissed" -> appText("Не подтвердилось", "Раҫланманы")
    "mutual_resolved" -> appText("Договорились", "Килештеләр")
    "warning" -> appText("Предупреждение", "Иҫкәртеү")
    "strike" -> appText("Страйк", "Страйк")
    "suspend" -> appText("Пауза аккаунта", "Аккаунт паузаһы")
    "ban" -> appText("Блокировка", "Блоклау")
    else -> appText("Решение принято", "Ҡарар ҡабул ителде")
}

@Composable
internal fun ResolveIncidentDialog(inc: IncidentDto, session: Long, onDismiss: () -> Unit, onReload: () -> Unit) {
    val scope = rememberCoroutineScope()
    val paymentCase = inc.type == TAXI_PAYMENT_DISPUTE_TYPE
    var resolution by remember(inc.id) { mutableStateOf(if (paymentCase) "none" else "") }
    var fault by remember(inc.id) { mutableStateOf(if (paymentCase) "none" else "respondent") }
    var note by remember { mutableStateOf("") }
    var suspendDays by remember { mutableStateOf("3") }
    var busy by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<String?>(null) }
    var stale by remember { mutableStateOf(false) }

    val detour = inc.type == AGREED_DETOUR_INCIDENT_TYPE
    val controlCallReview = inc.type == CONTROL_CALL_REVIEW_TYPE
    val callRevision = inc.controlCallReviewRevision.takeIf { controlCallReview }
    val childRestraint = inc.type == CHILD_RESTRAINT_INCIDENT_TYPE
    val boarding = inc.isTaxiBoarding
    val canRestore = inc.taxiBoardingMotionDetected == false
    val refresh = (inc.isDriverDisruption && inc.disruptionRevision == null) ||
        (boarding && inc.taxiBoardingRevision == null) ||
        (childRestraint && inc.childRestraintRevision == null) ||
        (detour && inc.detourRevision == null) || (controlCallReview && callRevision == null) || stale
    val refreshHint = appText("Обнови материалы перед решением.", "Ҡарар алдынан мәғлүмәтте яңырт.")
    val errFallback = appText("Не получилось сохранить решение. Проверь сеть.", "Ҡарарҙы һаҡлап булманы. Селтәрҙе тикшер.")
    val chosen = resolutionOptions.firstOrNull { it.key == resolution }
    val conflict = fault == "reporter" && chosen != null &&
        chosen.key in listOf("warning", "strike", "suspend")
    val canSave = !busy && resolution.isNotBlank() && note.isNotBlank() && !conflict &&
        (!boarding || (inc.status == "under_review" && (resolution in setOf("taxi_boarding_keep", "taxi_boarding_no_trip") ||
            (canRestore && resolution == "taxi_boarding_restore")))) &&
        (!controlCallReview || (inc.status == "under_review" && resolution in controlCallOutcomes))

    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        containerColor = CanonSurface,
        title = {
            Text(
                when {
                    controlCallReview -> controlCallReviewLabel()
                    inc.isDriverDisruption || detour || childRestraint || boarding || paymentCase -> incidentTypeLabel(inc.type)
                    else -> appText("Решение по спору #${inc.id}", "#${inc.id} бәхәс буйынса ҡарар")
                },
                color = CanonText, fontWeight = FontWeight.Bold, fontSize = 19.sp, lineHeight = 25.sp,
            )
        },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Surface(color = CanonBg, shape = CanonItemShape, border = BorderStroke(1.dp, CanonBorder)) {
                    Column(Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(
                            if (inc.isSystemIncident) incidentSystemSourceLabel()
                            else appText("Заявитель: ", "Ялыусы: ") + inc.reporterName,
                            color = CanonMutedStrong, fontSize = 14.sp, lineHeight = 20.sp,
                        )
                        Text(
                            (if (inc.isDriverDisruption) appText("Водитель: ", "Йөрөтөүсе: ")
                                else appText("Вторая сторона: ", "Икенсе яҡ: ")) + inc.respondentName,
                            color = CanonMutedStrong, fontSize = 14.sp, lineHeight = 20.sp,
                        )
                    }
                }
                Text(appText("Что решаем", "Нимә хәл итәбеҙ"), color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (paymentCase) {
                        ChoiceRow(appText("Дать ответ", "Яуап бирергә"), resolution == "none") { resolution = "none" }
                        ChoiceRow(incidentResolutionLabel("dismissed"), resolution == "dismissed") { resolution = "dismissed" }
                    } else if (boarding) {
                        if (canRestore) {
                            ChoiceRow(
                                appText("Вернуть заказ на подачу", "Заказды ултыртыу этабына ҡайтарырға"),
                                resolution == "taxi_boarding_restore",
                            ) { resolution = "taxi_boarding_restore" }
                        } else if (inc.taxiBoardingMotionDetected == true) {
                            Text(
                                appText("После посадки обнаружено движение", "Ултырғандан һуң хәрәкәт теркәлгән"),
                                style = CanonBodyStrong, color = CanonText,
                            )
                        }
                        ChoiceRow(
                            appText("Оставить поездку в пути", "Сәфәрҙе юлда ҡалдырырға"),
                            resolution == "taxi_boarding_keep",
                        ) { resolution = "taxi_boarding_keep" }
                        Text(
                            appText("Если машина уже уехала без пассажира", "Машина пассажирһыҙ киткән булһа"),
                            style = CanonCaption, color = CanonMutedStrong,
                        )
                        ChoiceRow(
                            appText("Закрыть как несостоявшуюся", "Сәфәр булманы тип ябырға"),
                            resolution == "taxi_boarding_no_trip",
                        ) { resolution = "taxi_boarding_no_trip" }
                    } else if (controlCallReview) {
                        controlCallOutcomes.forEach { key ->
                            ChoiceRow(controlCallOutcomeLabel(key), resolution == key) { resolution = key }
                        }
                    } else if (detour) {
                        ChoiceRow(
                            appText("Подтвердить нарушение", "Ҡағиҙә боҙолоуын раҫларға"),
                            resolution == DETOUR_VIOLATION_CONFIRMED,
                        ) { resolution = DETOUR_VIOLATION_CONFIRMED }
                        ChoiceRow(detourCaseResolutionLabel("dismissed"), resolution == "dismissed") { resolution = "dismissed" }
                    } else if (inc.isDriverDisruption) {
                        for (key in listOf(DRIVER_DISRUPTION_CONFIRMED, "dismissed")) {
                            ChoiceRow(driverDisruptionResolutionLabel(key), resolution == key) { resolution = key }
                        }
                    } else resolutionOptions.filter { !childRestraint || it.key in setOf("dismissed", "warning", "strike") }.forEach { r ->
                        ChoiceRow(appText(r.ru, r.ba), resolution == r.key) { resolution = r.key }
                    }
                }
                AnimatedVisibility(visible = chosen?.strike == true) {
                    Surface(color = CanonWarnBg, shape = CanonItemShape) {
                        Row(
                            modifier = Modifier.fillMaxWidth().padding(12.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Icon(Icons.Default.Warning, contentDescription = null, tint = CanonWarn, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(8.dp))
                            Text(
                                appText(
                                    "Это наказание: останется в истории и повлияет на доступ к заказам.",
                                    "Был яза: тарихта ҡала һәм заказдарға инеүгә тәьҫир итә.",
                                ),
                                color = CanonWarn, fontSize = 14.sp, lineHeight = 20.sp,
                            )
                        }
                    }
                }

                if (!paymentCase && !boarding && !inc.isDriverDisruption && !detour && !controlCallReview && !childRestraint) {
                    Text(appText("Кто виноват", "Кем ғәйепле"), color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        faultOptions.forEach { f ->
                            ChoiceRow(appText(f.ru, f.ba), fault == f.key) { fault = f.key }
                        }
                    }
                }

                AnimatedVisibility(visible = resolution == "suspend") {
                    OutlinedTextField(
                        value = suspendDays,
                        onValueChange = { v -> suspendDays = v.filter { it.isDigit() }.take(3) },
                        label = { Text(appText("Пауза, дней", "Пауза, көн"), fontSize = 14.sp) },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                        shape = CanonItemShape,
                    )
                }
                OutlinedTextField(
                    value = note,
                    onValueChange = { note = it.take(2000) },
                    label = {
                        Text(
                            if (boarding) appText("Обязательное пояснение для обеих сторон", "Ике яҡҡа ла мотлаҡ аңлатма")
                            else if (inc.isDriverDisruption) appText("Объяснение для водителя", "Йөрөтөүсе өсөн аңлатма")
                            else appText("Объяснение для обеих сторон", "Ике яҡҡа ла аңлатма"),
                            style = CanonCaption,
                        )
                    },
                    minLines = 3,
                    modifier = Modifier.fillMaxWidth(),
                    shape = CanonItemShape,
                )
                Text(
                    if (inc.isDriverDisruption) appText(
                        "Проверь объяснение водителя и учти уважительные причины, например ДТП, поломку или закрытие дороги.",
                        "Йөрөтөүсе аңлатмаһын тикшер. Юл фажиғәһе, ватылыу йәки юл ябылыуы кеүек етди сәбәптәрҙе иҫәпкә ал.",
                    ) else appText(
                        "Этот текст увидят оба участника — напиши так, чтобы решение было понятно и тому, кто с ним не согласен.",
                        "Был текстты ике ҡатнашыусы ла күрә — килешмәгән кешегә лә аңлайышлы итеп яҙ.",
                    ),
                    color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                )
                AnimatedVisibility(visible = conflict) {
                    Surface(color = CanonDangerBg, shape = CanonItemShape, border = BorderStroke(1.dp, CanonDangerBorder)) {
                        Row(
                            modifier = Modifier.fillMaxWidth().padding(12.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Icon(Icons.Default.Warning, contentDescription = null, tint = CanonRed, modifier = Modifier.size(16.dp))
                            Spacer(Modifier.width(8.dp))
                            Text(
                                appText(
                                    "Вина на заявителе — наказание легло бы на обвинённого. Заведи встречный спор, где заявитель будет второй стороной.",
                                    "Ғәйеп ялыусыла — яза ғәйепләнеүсегә төшөр ине. Ялыусы икенсе яҡ булған ҡаршы бәхәс ас.",
                                ),
                                color = CanonRed, fontSize = 14.sp, lineHeight = 20.sp, fontWeight = FontWeight.Bold,
                            )
                        }
                    }
                }
                (err ?: refreshHint.takeIf { refresh })?.let {
                    Text(it, color = CanonRed, style = CanonCaption, fontWeight = FontWeight.Bold)
                }
            }
        },
        confirmButton = {
            TextButton(
                enabled = !busy && (refresh || canSave),
                modifier = Modifier.heightIn(min = 48.dp),
                onClick = action@{
                    if (refresh) { onReload(); return@action }
                    if (!canSave || !ApiClient.isCurrentSession(session)) return@action
                    busy = true; err = null
                    scope.launch {
                        val result = ApiClient.adminResolveIncident(
                            inc.id,
                            resolution = resolution,
                            fault = when {
                                 controlCallReview || boarding || paymentCase -> "none"
                                childRestraint -> if (resolution == "dismissed") "none" else "respondent"
                                !inc.isDriverDisruption && !detour -> fault
                                resolution in setOf(DRIVER_DISRUPTION_CONFIRMED, DETOUR_VIOLATION_CONFIRMED) -> "respondent"
                                else -> "none"
                            },
                             note = if (controlCallReview || boarding || paymentCase) note.trim() else note,
                            strike = !childRestraint && chosen?.strike == true,
                            expectedChildRestraintRevision = inc.childRestraintRevision.takeIf { childRestraint },
                            suspendDays = if (resolution == "suspend") suspendDays.toIntOrNull() ?: 3 else null,
                            expectedDisruptionRevision = inc.disruptionRevision.takeIf { inc.isDriverDisruption },
                            expectedDetourRevision = inc.detourRevision.takeIf { detour },
                            expectedGeneration = session,
                            expectedControlCallReviewRevision = callRevision,
                            expectedBoardingRevision = inc.taxiBoardingRevision.takeIf { boarding },
                        )
                        if (!isActive || !ApiClient.isCurrentSession(session)) return@launch
                        result.onSuccess { onReload() }.onFailure {
                            val refusal = it as? ApiException
                            if (boarding && (refusal == null || refusal.status == 409 || refusal.status >= 500)) {
                                // Только обновлённая очередь содержит сведения о движении и версию для решения.
                                onReload()
                                return@launch
                            }
                            stale = (inc.isDriverDisruption || detour || controlCallReview || childRestraint) && refusal?.status == 409
                            if ((detour || controlCallReview || childRestraint) && (refusal == null || refusal.status >= 500)) {
                                val fresh = ApiClient.getIncident(inc.id, expectedGeneration = session).getOrNull()
                                if (!isActive || !ApiClient.isCurrentSession(session)) return@launch
                                if (fresh?.status == "resolved" && fresh.resolution == resolution &&
                                    fresh.resolutionNote == note.trim()
                                ) {
                                    onReload()
                                    return@launch
                                }
                                stale = controlCallReview || fresh == null || fresh.detourRevision != inc.detourRevision
                            }
                            err = refusal?.message ?: errFallback
                        }
                        busy = false
                    }
                },
            ) {
                AnimatedContent(targetState = busy, label = "resolveBusy") { saving ->
                    if (saving) {
                        CircularProgressIndicator(modifier = Modifier.size(20.dp), color = CanonGreen2, strokeWidth = 2.dp)
                    } else {
                        Text(
                            if (refresh) appText("Обновить разбор", "Тикшереүҙе яңыртыу")
                            else appText("Сохранить решение", "Ҡарарҙы һаҡлау"),
                            color = if (refresh || canSave) CanonGreen2 else CanonMuted,
                            fontSize = 16.sp, fontWeight = FontWeight.Bold,
                        )
                    }
                }
            }
        },
        dismissButton = {
            TextButton(enabled = !busy, onClick = onDismiss, modifier = Modifier.heightIn(min = 48.dp)) {
                Text(appText("Отмена", "Кире алыу"), color = CanonMuted, fontSize = 16.sp, fontWeight = FontWeight.Bold)
            }
        },
    )
}

@Composable
private fun ChoiceRow(label: String, selected: Boolean, onClick: () -> Unit) {
    Surface(
        onClick = onClick,
        color = if (selected) CanonMint else CanonBg,
        shape = CanonItemShape,
        border = BorderStroke(1.dp, if (selected) CanonGreen2 else CanonBorder),
        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(
                if (selected) Icons.Default.RadioButtonChecked else Icons.Default.RadioButtonUnchecked,
                contentDescription = null,
                tint = if (selected) CanonGreen2 else CanonMuted,
                modifier = Modifier.size(20.dp),
            )
            Spacer(Modifier.width(12.dp))
            Text(
                label, color = CanonText, fontSize = 16.sp, lineHeight = 23.sp,
                fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal,
            )
        }
    }
}
