package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics

@Composable
internal fun PartialFeedHint(visible: Boolean, empty: Boolean) {
    AnimatedVisibility(visible, enter = fadeIn(tween(CanonMotion.NORMAL)), exit = fadeOut(tween(CanonMotion.QUICK))) {
        Text(
            text = if (empty) appText(
                "В просмотренной части совпадений нет. Поиск проверил не все варианты.",
                "Ҡаралған өлөштә тап килгәндәре юҡ. Эҙләү бөтә варианттарҙы ла тикшермәне.",
            ) else appText("Показаны не все результаты.", "Бөтә һөҙөмтәләр ҙә күрһәтелмәгән."),
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            style = CanonCaption,
            color = CanonMuted,
        )
    }
}
