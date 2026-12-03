package com.yuldash.app

import androidx.compose.runtime.Composable

/** Две серверные категории доставки используют собственный переключатель. */
internal fun rideCategoryClosed(category: String, features: FeatureSet = FeatureFlags.current): Boolean =
    !features.isOn(if (category == "parcel" || category == "cargo") Feature.Parcels else Feature.Rides)

/**
 * Категории формы «ищу попутку». «Посылка» и «Груз» — доставка: пока она закрыта, их не предлагаем
 * (сервер на них отвечает 403 «скоро»). Остальные — как были.
 */
internal fun requestCategories(features: FeatureSet = FeatureFlags.current): List<Pair<String, LocalizedText>> = listOf(
    "regular" to LocalizedText("Обычная", "Ғәҙәти"),
    "urgent" to LocalizedText("Срочно", "Ашығыс"),
    "parcel" to LocalizedText("Посылка", "Бандероль"),
    "cargo" to LocalizedText("Груз", "Йөк"),
    "kids" to LocalizedText("С детьми", "Балалар менән"),
).filterNot { rideCategoryClosed(it.first, features) }

@Composable
internal fun RideCategoryBlocked(
    category: String, onBack: () -> Unit, onFindRide: () -> Unit,
    onParcel: (() -> Unit)? = null, recovery: (@Composable () -> Unit)? = null,
    onMyTrips: () -> Unit = onFindRide, onRegular: (() -> Unit)? = null,
): Boolean {
    val features = rememberFeatures()
    if (!rideCategoryClosed(category, features)) return false
    val kind = if (category == "parcel" || category == "cargo") ComingSoonKind.Delivery else ComingSoonKind.Rides
    val alternate = if (kind == ComingSoonKind.Rides) onParcel.takeIf { features.isOn(Feature.Parcels) }
        else onRegular.takeIf { features.isOn(Feature.Rides) }
    val label = alternate?.let {
        if (kind == ComingSoonKind.Rides) appText("Посылка", "Бандероль") else appText("Обычная", "Ябай")
    }
    val primary = if (kind == ComingSoonKind.Rides) onMyTrips else onFindRide
    ComingSoonScreen(kind, onBack, primary, secondaryLabel = label, onSecondary = alternate, recovery = recovery)
    return true
}
