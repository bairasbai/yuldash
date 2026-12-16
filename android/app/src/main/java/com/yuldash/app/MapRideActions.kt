package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.DirectionsCar
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.dp

@Composable
internal fun MapRideActions(onFind: () -> Unit, onDriver: () -> Unit) {
    val findTitle = appText("Найти попутку", "Юлдаш табыу")
    val driverTitle = appText("Я водитель", "Мин йөрөтөүсе")
    val titleStyle = CanonCaption.copy(fontWeight = FontWeight.SemiBold)
    val measurer = rememberTextMeasurer()
    val density = LocalDensity.current
    val findWeight = 1.25f
    val driverWeight = 0.95f
    val iconSize = 20.dp
    val contentPadding = PaddingValues(horizontal = CanonSpace.md, vertical = CanonSpace.sm)

    BoxWithConstraints(Modifier.fillMaxWidth()) {
        val buttonRowWidth = maxWidth - CanonSpace.md
        fun fitsWithIcon(title: String, weight: Float): Boolean {
            val widestWord = title.split(' ').maxOf { word ->
                measurer.measure(AnnotatedString(word), style = titleStyle, maxLines = 1).size.width
            }
            val buttonWidth = buttonRowWidth * (weight / (findWeight + driverWeight))
            val titleWidth = buttonWidth - CanonSpace.md * 2 - iconSize - CanonSpace.sm
            return widestWord <= with(density) { titleWidth.roundToPx() }
        }
        val showIcons = fitsWithIcon(findTitle, findWeight) && fitsWithIcon(driverTitle, driverWeight)

        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(CanonSpace.md)) {
            Button(
                onClick = onFind,
                modifier = Modifier.weight(findWeight).heightIn(min = 56.dp),
                shape = CanonItemShape,
                colors = ButtonDefaults.buttonColors(containerColor = CanonGreen2),
                contentPadding = contentPadding,
            ) {
                if (showIcons) {
                    Icon(Icons.Default.Search, contentDescription = null, modifier = Modifier.size(iconSize))
                    Spacer(Modifier.width(CanonSpace.sm))
                }
                Text(findTitle, style = titleStyle)
            }
            Button(
                onClick = onDriver,
                modifier = Modifier.weight(driverWeight).heightIn(min = 56.dp),
                shape = CanonItemShape,
                colors = ButtonDefaults.buttonColors(containerColor = CanonGold, contentColor = CanonGoldInk),
                contentPadding = contentPadding,
            ) {
                if (showIcons) {
                    Icon(Icons.Default.DirectionsCar, contentDescription = null, modifier = Modifier.size(iconSize))
                    Spacer(Modifier.width(CanonSpace.sm))
                }
                Text(driverTitle, style = titleStyle)
            }
        }
    }
}
