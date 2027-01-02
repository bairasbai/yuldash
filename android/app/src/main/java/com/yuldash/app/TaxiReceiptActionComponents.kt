package com.yuldash.app

import androidx.compose.animation.core.animateFloatAsState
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.KeyboardArrowRight
import androidx.compose.material3.Icon
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

@Composable
internal fun TaxiReceiptActionRow(
    icon: ImageVector,
    title: String,
    text: String,
    onClick: () -> Unit,
    busy: Boolean = false,
    enabled: Boolean = true,
    showFullText: Boolean = false,
) {
    val alpha by animateFloatAsState(if (enabled) 1f else 0.64f, label = "receipt-action-alpha")
    Surface(
        modifier = Modifier.fillMaxWidth().graphicsLayer { this.alpha = alpha },
        shape = CanonItemShape,
        color = CanonSurface,
        border = BorderStroke(1.dp, CanonBorder),
        onClick = onClick,
        enabled = enabled && !busy,
    ) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 68.dp).padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Surface(color = CanonMint, shape = CircleShape) {
                Icon(
                    icon,
                    contentDescription = title,
                    tint = CanonGreen2,
                    modifier = Modifier.padding(10.dp).size(20.dp),
                )
            }
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    title,
                    color = CanonText,
                    fontSize = MoneyType.Body,
                    lineHeight = MoneyType.BodyLine,
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    if (busy) appText("Подожди…", "Көт…") else text,
                    color = CanonMuted,
                    fontSize = MoneyType.Caption,
                    lineHeight = MoneyType.CaptionLine,
                    maxLines = if (showFullText) Int.MAX_VALUE else 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Spacer(Modifier.width(8.dp))
            Icon(
                Icons.Default.KeyboardArrowRight,
                contentDescription = null,
                tint = CanonMuted,
                modifier = Modifier.size(20.dp),
            )
        }
    }
}

/** Шапка карточки-действия: кружок с иконкой + заголовок и пояснение. */
@Composable
internal fun TaxiActionHead(
    icon: ImageVector,
    iconBg: Color,
    iconTint: Color,
    title: String,
    text: String,
) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Surface(color = iconBg, shape = CircleShape) {
            Icon(icon, contentDescription = null, tint = iconTint, modifier = Modifier.padding(12.dp).size(20.dp))
        }
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(
                title, color = CanonText, fontSize = MoneyType.Value, lineHeight = MoneyType.ValueLine,
                fontWeight = FontWeight.Bold,
            )
            Text(text, color = CanonMuted, fontSize = MoneyType.Body, lineHeight = MoneyType.BodyLine)
        }
    }
}
