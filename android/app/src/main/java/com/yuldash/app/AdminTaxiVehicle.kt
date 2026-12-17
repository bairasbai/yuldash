package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.text.font.FontWeight
import com.yuldash.app.data.AdminTaxiVehicleDto

@Composable
internal fun AdminTaxiVehicle(vehicle: AdminTaxiVehicleDto?) {
    if (vehicle == null) {
        Text(appText("Нет данных о машине", "Машина тураһында мәғлүмәт юҡ"), color = CanonMuted, style = CanonCaption)
        return
    }

    val model = listOf(vehicle.make, vehicle.model).filter { it.isNotBlank() }.joinToString(" ")
    val details = listOf(model, vehicle.color, vehicle.year?.toString().orEmpty())
        .filter { it.isNotBlank() }.joinToString(" · ").ifEmpty { "—" }
    val yes = appText("да", "эйе")
    val no = appText("нет", "юҡ")
    fun yesNo(value: Boolean) = if (value) yes else no
    val features = listOf(
        appText("С кондиционером", "Кондиционерлы") + ": " + yesNo(vehicle.ac),
        appText("Кузов седан", "Кузовы седан") + ": " + yesNo(vehicle.sedan),
        appText("Кожаный салон", "Күн салон") + ": " + yesNo(vehicle.leather),
        appText("Светлый салон", "Яҡты салон") + ": " + yesNo(vehicle.lightSalon),
    ).joinToString(" · ")
    val classes = vehicle.classes.map { code ->
        val category = if (code == "economy") "standard" else code
        InstantClasses.firstOrNull { it.category == category }?.let { appText(it.titleRu, it.titleBa) } ?: code
    }

    Column(verticalArrangement = Arrangement.spacedBy(CanonSpace.xs)) {
        Text(
            appText("Машина (со слов водителя)", "Машина (йөрөтөүсе һүҙҙәренән)"),
            color = CanonText, style = CanonCaption, fontWeight = FontWeight.Bold,
        )
        Text(details, color = CanonText, style = CanonCaption)
        Text(appText("Мест: ${vehicle.seats}", "Урын: ${vehicle.seats}"), color = CanonText, style = CanonCaption)
        Text(features, color = CanonText, style = CanonCaption)
        val classNames = classes.joinToString(", ").ifEmpty { "—" }
        Text(
            appText("Текущие классы: $classNames", "Әлеге кластар: $classNames"),
            color = CanonText, style = CanonCaption,
        )
    }
}
