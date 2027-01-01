package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.EscalatorWarning
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * «Едет пассажир младше 18» — отметка и взрослый, который за него отвечает.
 *
 * Возраст у нас не спрашивался нигде: подросток регистрировался и садился к незнакомому
 * человеку, водитель об этом не знал, а отвечать в случае чего пришлось бы ему. Запрещать
 * нельзя — сайт прямо обещает «школьник доберётся», и в районе это реальная нужда: до школы,
 * в райцентр, к врачу. Поэтому не запрет, а взрослый на связи + честная видимость.
 *
 * Имя и телефон взрослого обязательны (сервер без них бронь не создаст): это и есть запись
 * согласия, и водителю есть кому позвонить, если что-то пойдёт не так.
 */
@Composable
internal fun MinorPassengerBlock(
    checked: Boolean,
    guardianName: String,
    guardianPhone: String,
    onChecked: (Boolean) -> Unit,
    onName: (String) -> Unit,
    onPhone: (String) -> Unit,
    modifier: Modifier = Modifier,
    showContacts: Boolean = true,
    accompanied: Boolean = false,
    onAccompanied: (Boolean) -> Unit = {},
    accompaniedSeats: Boolean = true,
    needsAdultSeat: Boolean = false,
    editable: Boolean = true,
) {
    Surface(modifier = modifier.fillMaxWidth(), color = CanonSurface, shape = CanonCardShape, border = BorderStroke(1.dp, CanonBorder)) {
        Column(Modifier.padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            SettingSwitchRow(
                Icons.Default.EscalatorWarning,
                appText("Едет пассажир младше 18", "18-ҙән кесе юлсы бара"),
                appText("Водитель увидит это до подтверждения", "Йөрөтөүсе быны раҫлауға тиклем күрер"),
                checked,
                enabled = editable,
                toggleFromRow = true,
            ) { onChecked(it) }
            if (checked) {
                if (showContacts) ManualBookingToggle(
                    appText("Взрослый едет вместе с подростком", "Оло кеше үҫмер менән бергә бара"),
                    accompanied, editable, onAccompanied,
                )
                if (!accompaniedSeats) Text(
                    appText("Нужны два пассажирских места.", "Юлсылар өсөн ике урын кәрәк."),
                    color = CanonMuted, style = CanonCaption, modifier = Modifier.padding(horizontal = CanonSpace.md),
                )
                if (needsAdultSeat) Text(
                    appText("Оставь взрослому место без детского кресла или бустера.",
                        "Оло кешегә балалар ултырғысы йәки бустерһыҙ урын ҡалдыр."),
                    color = CanonMuted, style = CanonCaption, modifier = Modifier.padding(horizontal = CanonSpace.md),
                )
            }
            AnimatedVisibility(visible = checked && showContacts) {
                Column(Modifier.padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        appText("Кто из взрослых отвечает за поездку. Водителю будет кому позвонить.",
                            "Сәфәр өсөн ҡайһы оло кеше яуаплы. Йөрөтөүсегә шылтыратырға кем булыр."),
                        color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp,
                    )
                    OutlinedTextField(
                        guardianName, onName,
                        label = { Text(appText("Имя взрослого", "Оло кешенең исеме")) },
                        modifier = Modifier.fillMaxWidth(), singleLine = true,
                    )
                    OutlinedTextField(
                        guardianPhone, onPhone,
                        label = { Text(appText("Телефон взрослого", "Оло кешенең телефоны")) },
                        modifier = Modifier.fillMaxWidth(), singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                    )
                }
            }
            if (checked && !showContacts) {
                Text(
                    appText("Имя и телефон взрослого понадобятся после входа.",
                        "Оло кешенең исеме һәм телефоны ингәндән һуң кәрәк буласаҡ."),
                    color = CanonMuted, style = CanonCaption, modifier = Modifier.padding(horizontal = CanonSpace.md),
                )
            }
        }
    }
}
