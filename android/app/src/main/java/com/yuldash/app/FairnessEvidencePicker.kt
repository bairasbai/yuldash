package com.yuldash.app

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.PhotoCamera
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier

/** Прикрепление фото-доказательств: приватные, видят только стороны спора и разбирающий. */
@Composable
internal fun EvidencePicker(photos: List<String>, uploading: Boolean, canPick: Boolean = true, onPick: () -> Unit) {
    // Раньше вместо снимков стояли зелёные плашки «Фото 1», «Фото 2». Приложил не тот кадр —
    // и понять это было нельзя до самой отправки. Теперь видно, что именно уходит.
    var viewerAt by remember(photos) { mutableIntStateOf(-1) }
    Column(verticalArrangement = Arrangement.spacedBy(FairGapTight)) {
        if (photos.isNotEmpty()) {
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(FairGapTight),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                photos.forEachIndexed { idx, url ->
                    Box(Modifier.appearIn(idx.coerceAtMost(4))) {
                        EvidenceThumb(
                            url = url,
                            index = idx,
                            total = photos.size,
                            onClick = { viewerAt = idx },
                        )
                    }
                }
            }
        }
        if (viewerAt >= 0) {
            EvidenceViewer(photos = photos, startAt = viewerAt, onClose = { viewerAt = -1 })
        }
        // Кнопка на пределе в 10 фото раньше просто гасла молча — теперь честно объясняет, почему.
        AppButton(
            text = when {
                uploading -> appText("Загружаем фото…", "Фото йөкләнә…")
                photos.size >= 10 -> appText("Больше 10 фото не нужно", "10 фотонан артыҡ кәрәкмәй")
                else -> appText("Приложить фото", "Фото тағыу")
            },
            onClick = onPick,
            style = AppButtonStyle.Secondary,
            icon = Icons.Default.PhotoCamera,
            loading = uploading,
            enabled = canPick && !uploading && photos.size < 10,
        )
        Text(
            appText(
                "Фото видят только вы двое и тот, кто разбирает спор. В общий доступ они не попадают.",
                "Фотоны тик икегеҙ һәм бәхәсте ҡараусы күрә. Дөйөм ҡулланыуға улар эләкмәй.",
            ),
            color = CanonMuted,
            fontSize = FairMeta,
            lineHeight = FairMetaLine,
        )
    }
}
