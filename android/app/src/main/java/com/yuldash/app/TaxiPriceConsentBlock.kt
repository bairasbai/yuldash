package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import com.yuldash.app.data.TaxiPriceConsent

@Composable
internal fun TaxiPriceConsentBlock(
    proposal: TaxiPriceConsent,
    busy: Boolean,
    enabled: Boolean,
    onConfirm: () -> Unit,
) {
    val previous = formatTaxiKop(proposal.previousKop)
    val total = formatTaxiKop(proposal.totalKop)
    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
        Text(
            if (proposal.reason == "pickup") appText("Подача машины стоит дороже", "Машинаның килеп алыуы ҡиммәтерәк")
            else appText("Цена предзаказа изменилась", "Алдан заказдың хаҡы үҙгәрҙе"),
            style = CanonBody, color = CanonText,
        )
        Text(appText("Было $previous. К оплате $total", "$previous ине. Түләүгә $total"),
            style = CanonBody, color = CanonText)
        AppButton(
            text = appText("Согласиться на $total", "$total хаҡына ризалашырға"),
            enabled = enabled && !busy,
            loading = busy,
            onClick = onConfirm,
        )
    }
}

@Composable
internal fun taxiConsentCheckMessage() = appText(
    "Не удалось подтвердить цену. Проверь статус заказа.",
    "Хаҡты раҫлап булманы. Заказдың хәлен тикшер.",
)
