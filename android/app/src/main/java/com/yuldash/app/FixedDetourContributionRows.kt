package com.yuldash.app

import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import com.yuldash.app.data.DetourContributionScope
import com.yuldash.app.data.FixedDetourContribution

@Composable
internal fun FixedDetourContributionRows(contributions: List<FixedDetourContribution>) {
    contributions.forEach { contribution ->
        val label = when (contribution.scope) {
            DetourContributionScope.Pickup -> appText("Доля заезда · Посадка", "Өҫтәмә инеү өлөшө · Ултырыу")
            DetourContributionScope.Dropoff -> appText("Доля заезда · Высадка", "Өҫтәмә инеү өлөшө · Төшөү")
            DetourContributionScope.Both -> appText("Доля заезда · Обе точки", "Өҫтәмә инеү өлөшө · Ике урын")
        }
        val amount = kopToRub(rideshareRubToKop(contribution.shareRubles.toLong()))
        Text("$label · $amount", style = CanonCaption, color = CanonText)
    }
}
