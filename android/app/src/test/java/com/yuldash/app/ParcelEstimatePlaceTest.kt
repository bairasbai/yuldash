package com.yuldash.app

import com.yuldash.app.data.GeoHit
import com.yuldash.app.data.SettlementDto
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test

class ParcelEstimatePlaceTest {
    private val village = SettlementDto(1, "Берёзовка", "Ҡайынлыҡ", "РБ", "village", 54.0, 56.0, "Иглинский р-н")
    private val other = village.copy(id = 2, district = "Уфимский р-н", lat = 55.0)

    @Test fun usesTheWholeDistrictQueryAndKeepsTheLabelAndCoordinates() = runBlocking {
        val label = "д. Кайынлык (Иглинский р-н)"
        val result = parcelEstimatePoint(
            label,
            exactSearch = { query ->
                assertEquals(label, query)
                Result.success(listOf(other, village))
            },
            regularSearch = { error("A qualified address must stay in the catalog") },
        )
        assertEquals(GeoHit(label, village.lat, village.lng), result.getOrThrow())
    }

    @Test fun missingOrAmbiguousDistrictNeverFallsBackToAnotherSearch() = runBlocking {
        val label = "Берёзовка (Иглинский р-н)"
        for (candidates in listOf(listOf(other), listOf(village, village.copy(id = 5)))) {
            val result = parcelEstimatePoint(
                label, exactSearch = { Result.success(candidates) },
                regularSearch = { error("A qualified address must not fall back") },
            )
            assertNull(result.getOrThrow())
        }
    }

    @Test fun aLiteralNameInParenthesesKeepsItsOwnDistrict() = runBlocking {
        val label = "Берёзовка (Уфимский р-н)"
        val literal = village.copy(nameRu = label, lat = 53.0)
        val result = parcelEstimatePoint(
            label, exactSearch = { Result.success(listOf(other, literal)) },
            regularSearch = { error("A literal name must not fall back") },
        )
        assertEquals(GeoHit(label, literal.lat, literal.lng), result.getOrThrow())
    }

    @Test fun aFailedCatalogRemainsAnErrorWithoutGeocoderFallback() = runBlocking {
        val unavailable = IllegalStateException("synthetic catalog failure")
        val result = parcelEstimatePoint(
            "Берёзовка (Иглинский р-н)", exactSearch = { Result.failure(unavailable) },
            regularSearch = { error("An unavailable catalog must not fall back") },
        )
        assertSame(unavailable, result.exceptionOrNull())
    }

    @Test fun aNameWithoutDistrictKeepsTheOrdinaryLookup() = runBlocking {
        val place = GeoHit("Уфа", 54.0, 56.0)
        val result = parcelEstimatePoint(
            " Уфа ", exactSearch = { error("Ordinary lookup does not need a district query") },
            regularSearch = { query -> assertEquals("Уфа", query); place },
        )
        assertEquals(place, result.getOrThrow())
    }
}
