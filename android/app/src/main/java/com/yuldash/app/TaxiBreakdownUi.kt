package com.yuldash.app

import android.Manifest
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.yuldash.app.data.InstantOrderDto
import com.yuldash.app.data.TaxiArrivalFix
import com.yuldash.app.data.TaxiBreakdownReason
import com.yuldash.app.data.TaxiStop
import com.yuldash.app.data.draftPoint
import com.yuldash.app.data.draftStop
import org.json.JSONObject

internal data class TaxiBreakdownRebook(
    val pickup: TaxiStop?,
    val destination: TaxiStop?,
    val forOther: Boolean,
)

internal val TaxiBreakdownRebookSaver = Saver<TaxiBreakdownRebook?, String>(
    save = { draft ->
        draft?.let {
            JSONObject().put("pickup", it.pickup?.draftPoint())
                .put("destination", it.destination?.draftPoint()).put("for_other", it.forOther).toString()
        }
    },
    restore = { raw -> runCatching {
        val draft = JSONObject(raw)
        TaxiBreakdownRebook(
            pickup = draft.optJSONArray("pickup")?.draftStop(),
            destination = draft.optJSONArray("destination")?.draftStop(),
            forOther = draft.getBoolean("for_other"),
        )
    }.getOrNull() },
)

internal fun InstantOrderDto.toTaxiBreakdownRebook() = TaxiBreakdownRebook(
    pickup = breakdownStop,
    destination = taxiOrderMapPoint(toLat, toLng)?.let { TaxiStop(toLat, toLng, toText) },
    forOther = forOther,
)

@Composable
internal fun TaxiBreakdownReasonNote(reason: String) {
    if (reason == TaxiBreakdownReason) {
        Text(
            appText("Поездка завершена досрочно. Машина сломалась.", "Сәфәр иртәрәк тамамланды. Машина ватылды."),
            modifier = Modifier.fillMaxWidth(),
            style = CanonBodyStrong,
            color = CanonText,
        )
    }
}

@Composable
internal fun TaxiBreakdownAction(
    order: InstantOrderDto,
    enabled: Boolean,
    onConfirm: (TaxiArrivalFix?) -> Unit,
) {
    var showDialog by remember(order.id, order.reassigns, order.boardingRevision) { mutableStateOf(false) }
    LaunchedEffect(enabled) { if (!enabled) showDialog = false }
    AppButton(
        text = appText("Машина сломалась", "Машина ватылды"),
        onClick = { showDialog = true },
        enabled = enabled,
        style = AppButtonStyle.Secondary,
    )
    if (showDialog && enabled) {
        TaxiBreakdownDialog(onDismiss = { showDialog = false }, onConfirm = { stop ->
            showDialog = false
            onConfirm(stop)
        })
    }
}

@Composable
private fun TaxiBreakdownDialog(onDismiss: () -> Unit, onConfirm: (TaxiArrivalFix?) -> Unit) {
    val context = LocalContext.current
    var capture by remember { mutableStateOf<TaxiArrivalLocation?>(null) }
    var locationDenied by remember { mutableStateOf(false) }
    val nowMs by rememberNowMs()
    rememberMyLocationFix(active = capture != null, stationary = true, arrival = capture)
    val stop = capture?.fix?.takeIf { context.hasPreciseTaxiLocation() && it.isFresh(nowMs = nowMs) }
    val askLocation = rememberPermissionGate(
        permission = Manifest.permission.ACCESS_FINE_LOCATION,
        titleRu = "Поделиться точкой остановки?",
        titleBa = "Туҡтаған урын менән бүлешергәме?",
        whyRu = "Заказчик сможет взять эту точку для следующей поездки.",
        whyBa = "Заказсы был нөктәне киләһе сәфәр өсөн һайлай аласаҡ.",
        onGranted = { locationDenied = false; capture = TaxiArrivalLocation() },
        onDenied = { locationDenied = true },
    )
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = CanonSurface,
        titleContentColor = CanonText,
        textContentColor = CanonText,
        title = { Text(appText("Машина сломалась", "Машина ватылды"), style = CanonTitle) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(CanonSpace.sm),
            ) {
                Text(
                    appText(
                        "Завершим поездку и рассчитаем оплату за пройденный участок по доступным данным.",
                        "Сәфәрҙе тамамларбыҙ һәм булған мәғлүмәт буйынса үтелгән юл өсөн хаҡты иҫәпләрбеҙ.",
                    ),
                    style = CanonBody,
                )
                if (locationDenied || capture != null) {
                    Text(
                        when {
                            locationDenied -> appText("Доступ к геолокации закрыт.", "Геолокацияға рөхсәт юҡ.")
                            stop != null -> appText("Свежая точка найдена.", "Яңы нөктә табылды.")
                            else -> appText("Уточняем точку остановки…", "Туҡтаған урынды асыҡлайбыҙ…")
                        },
                        style = CanonCaption,
                        color = CanonMuted,
                    )
                }
                TextButton(
                    onClick = { if (capture == null) askLocation() else capture = null },
                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                ) {
                    Text(
                        if (capture == null) appText(
                            "Передать заказчику точку остановки",
                            "Туҡтаған урынды заказсыға ебәрергә",
                        )
                        else appText("Продолжить без точки", "Нөктәһеҙ дауам итеү"),
                        style = CanonBodyStrong,
                        color = CanonGreen2,
                    )
                }
            }
        },
        confirmButton = {
            TextButton(
                onClick = { onConfirm(stop) },
                enabled = capture == null || stop != null,
                modifier = Modifier.heightIn(min = 48.dp),
            ) { Text(appText("Завершить досрочно", "Иртәрәк тамамларға"), style = CanonBodyStrong) }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, modifier = Modifier.heightIn(min = 48.dp)) {
                Text(appText("Продолжить поездку", "Сәфәрҙе дауам итеү"), style = CanonBodyStrong)
            }
        },
    )
}
