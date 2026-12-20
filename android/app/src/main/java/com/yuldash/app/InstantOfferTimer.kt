package com.yuldash.app

import androidx.compose.animation.AnimatedContent
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

@Composable
internal fun InstantOfferTimer(secondsLeft: Int, progress: Float, active: Boolean) {
    val accent = if (!active || secondsLeft <= 5) CanonRed else CanonGreen2
    Box(Modifier.size(62.dp), contentAlignment = Alignment.Center) {
        CircularProgressIndicator(
            progress = { progress },
            modifier = Modifier.fillMaxSize(),
            color = accent,
            trackColor = CanonBorder,
            strokeWidth = 4.dp,
        )
        AnimatedContent(targetState = secondsLeft, label = "offerTimer") { seconds ->
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text(seconds.toString(), style = CanonBody, color = accent, fontWeight = FontWeight.Bold)
                Text(appText("сек", "сек"), style = CanonMicro, color = CanonMuted)
            }
        }
    }
}
