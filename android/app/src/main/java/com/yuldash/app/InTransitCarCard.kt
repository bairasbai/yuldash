package com.yuldash.app

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.DirectionsCar
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

private enum class CarView { Loading, Failed, Empty, Known }

@Composable
internal fun InTransitCarCard(car: InTransitCar?, loading: Boolean, failed: Boolean, onRetry: () -> Unit, modifier: Modifier) {
    val view = when {
        car?.known == true -> CarView.Known
        loading -> CarView.Loading
        failed -> CarView.Failed
        else -> CarView.Empty
    }
    AppCard(modifier) {
        Column(Modifier.fillMaxWidth().padding(CanonSpace.lg), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Default.DirectionsCar, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(20.dp))
                Spacer(Modifier.width(CanonSpace.sm))
                Text(appText("Машина и госномер", "Машина һәм дәүләт номеры"), style = CanonCaption, color = CanonMuted)
            }
            AnimatedContent(view, transitionSpec = {
                fadeIn(tween(CanonMotion.QUICK)) togetherWith fadeOut(tween(CanonMotion.QUICK))
            }, label = "in-transit-car") { shown ->
                Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
                    when (shown) {
                        CarView.Known -> {
                            car?.car?.takeIf { it.isNotBlank() }?.let { Text(it, style = CanonBodyStrong, color = CanonText) }
                            car?.plate?.takeIf { it.isNotBlank() }?.let { Text(it, style = CanonTitle, color = CanonText) }
                        }
                        CarView.Loading -> {
                            Text(appText("Загружаем машину и госномер", "Машина һәм дәүләт номерын йөкләйбеҙ"), style = CanonCaption, color = CanonMuted)
                            LinearProgressIndicator(Modifier.fillMaxWidth(), color = CanonGreen2)
                        }
                        CarView.Failed -> {
                            Text(appText("Не удалось загрузить машину и госномер", "Машина һәм дәүләт номерын йөкләп булманы"), style = CanonCaption, color = CanonMuted)
                            AppButton(appText("Повторить", "Ҡабатлау"), onClick = onRetry, style = AppButtonStyle.Secondary, icon = Icons.Default.Refresh)
                        }
                        CarView.Empty -> Text(
                            appText("Машина и госномер недоступны", "Машина һәм дәүләт номеры күрһәтелмәй"),
                            style = CanonCaption, color = CanonMuted,
                        )
                    }
                }
            }
        }
    }
}
