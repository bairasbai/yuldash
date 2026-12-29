package com.yuldash.app

import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.GeoHit
import com.yuldash.app.data.GeocoderClient
import com.yuldash.app.data.SettlementDto
import kotlinx.coroutines.CancellationException

private fun parcelDistrictParts(text: String): Pair<String, String>? {
    val opening = text.lastIndexOf('(')
    if (!text.endsWith(')') || opening <= 0) return null
    val place = stripSettlementPrefix(text.substring(0, opening))
    val district = text.substring(opening + 1, text.lastIndex).trim()
    return (place to district).takeIf { place.isNotBlank() && district.isNotBlank() }
}

internal fun hasExplicitParcelDistrict(input: String): Boolean = parcelDistrictParts(input.trim()) != null

private fun SettlementDto.matchesParcelName(key: String): Boolean =
    foldSettlementLabel(nameRu) == key || nameBa?.let(::foldSettlementLabel) == key

internal suspend fun parcelEstimatePoint(
    input: String,
    exactSearch: suspend (String) -> Result<List<SettlementDto>> = { ApiClient.searchSettlements(it) },
    regularSearch: suspend (String) -> GeoHit? = ::parcelEstimatePointWithoutDistrict,
): Result<GeoHit?> {
    val text = input.trim()
    val qualified = parcelDistrictParts(text)
    return try {
        if (qualified == null) {
            Result.success(regularSearch(text))
        } else {
            val (place, district) = qualified
            exactSearch(text).map { candidates ->
                val literal = candidates.filter { it.matchesParcelName(foldSettlementLabel(text)) }
                val matches = literal.ifEmpty {
                    candidates.filter {
                        it.matchesParcelName(foldSettlementLabel(place)) &&
                            foldSettlementLabel(it.district.orEmpty()) == foldSettlementLabel(district)
                    }
                }
                matches.distinctBy { it.id }.singleOrNull()?.let { GeoHit(text, it.lat, it.lng) }
            }
        }
    } catch (canceled: CancellationException) {
        throw canceled
    } catch (error: Exception) {
        Result.failure(error)
    }
}

private suspend fun parcelEstimatePointWithoutDistrict(city: String): GeoHit? {
    val settlement = ApiClient.settlementByName(city)
        ?: return GeocoderClient.suggest(city).firstOrNull()
    val district = settlement.district?.trim().orEmpty()
    val title = if (settlement.kind == "village" && district.isNotEmpty()) "${settlement.nameRu} ($district)" else settlement.nameRu
    return GeoHit(title, settlement.lat, settlement.lng)
}
