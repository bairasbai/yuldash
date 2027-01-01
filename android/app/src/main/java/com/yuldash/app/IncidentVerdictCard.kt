package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Report
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import com.yuldash.app.data.IncidentDto

/** Решение: главное — человеческое объяснение, которое видят ОБЕ стороны одинаковым текстом. */
@Composable
internal fun IncidentVerdictCard(i: IncidentDto) {
    AppCard {
        Column(Modifier.padding(FairCardPad), verticalArrangement = Arrangement.spacedBy(FairGap)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                val disruptionConfirmed = i.isDriverDisruption && i.resolution == DRIVER_DISRUPTION_CONFIRMED
                if (disruptionConfirmed) StatusBadge(Icons.Default.Report, CanonWarn, CanonWarnBg)
                else StatusBadge(Icons.Default.CheckCircle, CanonGreen2, CanonMint)
                Spacer(Modifier.width(FairGap))
                Text(
                    when {
                        i.isTaxiBoarding -> incidentResolutionLabel(i.resolution)
                        i.isDriverDisruption -> driverDisruptionResolutionLabel(i.resolution)
                        i.type == AGREED_DETOUR_INCIDENT_TYPE -> detourCaseResolutionLabel(i.resolution)
                        else -> appText("Решение", "Ҡарар")
                    },
                    color = CanonText,
                    fontWeight = FontWeight.Bold,
                    fontSize = FairTitle,
                    lineHeight = FairTitleLine,
                )
            }
            Text(
                i.resolutionNote.ifBlank { appText("Решение принято.", "Ҡарар ҡабул ителде.") },
                color = CanonText,
                fontSize = FairBody,
                lineHeight = FairBodyLine,
            )
            if (i.isDriverDisruption && i.appealStatus in listOf("upheld", "overturned")) {
                Text(
                    if (i.appealStatus == "upheld") appText("Решение осталось в силе", "Ҡарар үҙ көсөндә ҡалды")
                    else appText("Решение изменено по апелляции", "Ялыу буйынса ҡарар үҙгәртелде"),
                    color = CanonMutedStrong, style = CanonCaption,
                )
            }
            if (i.compensationKop > 0) {
                Surface(color = CanonMint, shape = CanonItemShape) {
                    Column(
                        Modifier.fillMaxWidth().padding(FairRowPad),
                        verticalArrangement = Arrangement.spacedBy(FairGapHair),
                    ) {
                        Text(
                            appText("Компенсация", "Компенсация"),
                            color = CanonGreen2,
                            fontSize = FairMeta,
                            lineHeight = FairMetaLine,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            kopToRub(i.compensationKop),
                            color = CanonGreen2,
                            fontWeight = FontWeight.Bold,
                            fontSize = FairTitle,
                            lineHeight = FairTitleLine,
                        )
                        Text(
                            appText(
                                "Переводом напрямую, как договоритесь.",
                                "Килешкәнсә, туранан-тура күсереп.",
                            ),
                            color = CanonMutedStrong,
                            fontSize = FairMeta,
                            lineHeight = FairMetaLine,
                        )
                    }
                }
            }
            i.resolvedAt?.let {
                // Русский: «Решено 12.07, 14:30». Башкирский: дата впереди, глагол сзади.
                Text(
                    appText("Решено " + formatDepart(it), formatDepart(it) + " — хәл ителде"),
                    color = CanonMuted,
                    fontSize = FairMeta,
                    lineHeight = FairMetaLine,
                )
            }
        }
    }
}
