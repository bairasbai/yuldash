package com.yuldash.app

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.KeyboardType
import com.yuldash.app.data.AdminTaxiClassReview
import com.yuldash.app.data.AdminTaxiVehicleChanges
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.TaxiApplicationDto
import java.time.LocalDate

@Composable
internal fun AdminTaxiClassReviewDialog(
    application: TaxiApplicationDto,
    busy: Boolean,
    error: ApiException?,
    onDismiss: () -> Unit,
    onSubmit: (AdminTaxiClassReview) -> Unit,
) {
    val editingApproved = application.status == "approved"
    val vehicle = application.vehicle
    val classOptions = InstantClasses.filter { it.category != "standard" }
    var selected by remember {
        mutableStateOf(if (editingApproved) vehicle?.classes.orEmpty().toSet() else emptySet())
    }
    var premiumVerified by remember { mutableStateOf(false) }
    var editingVehicle by remember { mutableStateOf(false) }
    var year by remember { mutableStateOf(vehicle?.year?.toString().orEmpty()) }
    var ac by remember { mutableStateOf(vehicle?.ac == true) }
    var sedan by remember { mutableStateOf(vehicle?.sedan == true) }
    var leather by remember { mutableStateOf(vehicle?.leather == true) }
    var lightSalon by remember { mutableStateOf(vehicle?.lightSalon == true) }
    val yearValue = year.toIntOrNull()
    val maxYear = remember { LocalDate.now().year + 1 }
    val validYear = (yearValue != null && yearValue in 1950..maxYear) ||
        (year.isEmpty() && vehicle?.year == null)
    val businessSelected = "business" in selected
    val canSubmit = !busy && (!editingVehicle || validYear) && (!businessSelected || premiumVerified)

    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        containerColor = CanonSurface,
        shape = CanonCardShape,
        title = { Text(appText("Классы для подтверждения", "Раҫлау өсөн кластар"), color = CanonText) },
        text = {
            Column {
                if (error != null) {
                    val ru = error.detail?.optString("ru").orEmpty()
                    val ba = error.detail?.optString("ba").orEmpty()
                    Text(
                        appText(
                            ru.ifBlank { "Проверь сведения о машине и выбранные классы." },
                            ba.ifBlank { "Машина мәғлүмәттәрен һәм һайланған кластарҙы тикшер." },
                        ),
                        color = CanonRed, style = CanonBody,
                    )
                }
                Column(Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState())) {
                    Text(appText("Эконом включён по умолчанию", "Эконом баштан уҡ ҡушылған"), color = CanonText, style = CanonBody)
                    classOptions.forEach { option ->
                        val code = option.category
                        ReviewCheck(appText(option.titleRu, option.titleBa), code in selected, !busy) { checked ->
                            selected = if (checked) selected + code else selected - code
                            if (code == "business" && !checked) premiumVerified = false
                        }
                    }
                    AnimatedVisibility(businessSelected) {
                        ReviewCheck(
                            appText("Очный осмотр пройден", "Машина урында ҡаралды"),
                            premiumVerified, !busy,
                        ) { premiumVerified = it }
                    }
                    if (editingApproved) {
                        TextButton(
                            onClick = { editingVehicle = !editingVehicle },
                            enabled = !busy,
                            modifier = Modifier.heightIn(min = CanonSpace.huge),
                        ) {
                            Text(if (editingVehicle) appText("Скрыть редактор машины", "Машина мөхәррирен йәшерергә")
                                else appText("Уточнить данные машины", "Машина мәғлүмәтен аныҡларға"))
                        }
                    }
                    AnimatedVisibility(editingVehicle) {
                        Column {
                            OutlinedTextField(
                                value = year,
                                onValueChange = { year = it.filter(Char::isDigit).take(4) },
                                label = { Text(appText("Год выпуска", "Сығарылған йыл")) },
                                supportingText = if (validYear) null else {
                                    { Text(appText("Год от 1950 до $maxYear", "Йыл 1950-нән $maxYear-гә тиклем")) }
                                },
                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                                isError = !validYear,
                                singleLine = true,
                                enabled = !busy,
                                shape = CanonFieldShape,
                                modifier = Modifier.fillMaxWidth(),
                            )
                            ReviewCheck(appText("Рабочий кондиционер", "Эшләгән кондиционер"), ac, !busy) { ac = it }
                            ReviewCheck(appText("Кузов седан", "Кузовы седан"), sedan, !busy) { sedan = it }
                            ReviewCheck(appText("Кожаный салон", "Күн салон"), leather, !busy) { leather = it }
                            ReviewCheck(appText("Светлый салон", "Яҡты салон"), lightSalon, !busy) { lightSalon = it }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(
                enabled = canSubmit,
                modifier = Modifier.heightIn(min = CanonSpace.huge),
                onClick = {
                    val changes = if (editingVehicle) AdminTaxiVehicleChanges(
                        year = yearValue.takeUnless { it == vehicle?.year },
                        ac = ac.takeUnless { it == (vehicle?.ac == true) },
                        sedan = sedan.takeUnless { it == (vehicle?.sedan == true) },
                        leather = leather.takeUnless { it == (vehicle?.leather == true) },
                        lightSalon = lightSalon.takeUnless { it == (vehicle?.lightSalon == true) },
                    ) else null
                    onSubmit(AdminTaxiClassReview(
                        confirmedClasses = classOptions.map { it.category }.filter { it in selected },
                        premiumVerified = businessSelected && premiumVerified,
                        vehicleChanges = changes,
                    ))
                },
            ) {
                Text(if (editingApproved) appText("Сохранить классы", "Кластарҙы һаҡларға")
                    else appText("Подтвердить допуск", "Эшкә рөхсәтте раҫларға"))
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, enabled = !busy, modifier = Modifier.heightIn(min = CanonSpace.huge)) {
                Text(appText("Отмена", "Баш тартыу"))
            }
        },
    )
}

@Composable
private fun ReviewCheck(label: String, checked: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = CanonSpace.huge)
            .toggleable(value = checked, enabled = enabled, role = Role.Checkbox, onValueChange = onChange),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(checked = checked, onCheckedChange = null, enabled = enabled)
        Text(label, color = CanonText, style = CanonBody)
    }
}
