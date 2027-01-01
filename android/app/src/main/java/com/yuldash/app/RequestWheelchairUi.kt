package com.yuldash.app

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.material3.RadioButton
import androidx.compose.material3.RadioButtonDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import com.yuldash.app.data.RequestWheelchairType

@Composable
internal fun requestWheelchairLabel(type: RequestWheelchairType?): String = when (type) {
    RequestWheelchairType.Folded -> appText("Складная коляска", "Бөкләнә торған коляска")
    RequestWheelchairType.Seated -> appText("Еду в коляске", "Коляскала барам")
    null -> appText("Коляска", "Коляска")
}

@Composable
internal fun requestWheelchairUnconfirmedText(): String =
    appText("Подходящая машина пока не подтверждена", "Яраҡлы машина әлегә раҫланмаған")

@Composable
internal fun RequestWheelchairNotice(onSupport: (() -> Unit)?, enabled: Boolean = true) {
    Column {
        Text(requestWheelchairUnconfirmedText(), style = CanonBody, color = CanonText,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        onSupport?.let {
            TextButton(onClick = it, enabled = enabled, modifier = Modifier.heightIn(min = CanonSpace.huge)) {
                Text(appText("Помощь", "Ярҙәм"), color = CanonGreen2)
            }
        }
    }
}

@Composable
internal fun RequestWheelchairFields(
    type: RequestWheelchairType?,
    enabled: Boolean,
    onTypeChange: (RequestWheelchairType?) -> Unit,
) {
    Column(Modifier.fillMaxWidth().padding(horizontal = CanonSpace.lg)) {
        Text(requestWheelchairLabel(null), style = CanonBodyStrong, color = CanonText)
        Column(Modifier.selectableGroup()) {
            (listOf<RequestWheelchairType?>(null) + RequestWheelchairType.entries).forEach { option ->
                Row(
                    Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge).selectable(
                        selected = option == type,
                        enabled = enabled,
                        role = Role.RadioButton,
                        onClick = { onTypeChange(option) },
                    ),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    RadioButton(
                        selected = option == type,
                        onClick = null,
                        enabled = enabled,
                        colors = RadioButtonDefaults.colors(selectedColor = CanonGreen2, unselectedColor = CanonMuted),
                    )
                    Text(
                        if (option == null) appText("Без коляски", "Коляскаһыҙ") else requestWheelchairLabel(option),
                        modifier = Modifier.weight(1f).padding(start = CanonSpace.sm),
                        style = CanonBody,
                        color = CanonText,
                    )
                }
            }
        }
        if (type != null) RequestWheelchairNotice(onSupport = null)
    }
}
