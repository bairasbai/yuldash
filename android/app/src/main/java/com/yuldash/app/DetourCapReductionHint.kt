package com.yuldash.app

import androidx.compose.material3.Text
import androidx.compose.runtime.Composable

@Composable
internal fun DetourCapReductionHint() {
    Text(
        appText(
            "Сумма может уменьшиться, если расходы на заезд получится разделить.",
            "Өҫтәмә инеү сығымдарын бүлешеп булһа, сумма кәмеүе мөмкин.",
        ),
        style = CanonCaption,
        color = CanonMuted,
    )
}
