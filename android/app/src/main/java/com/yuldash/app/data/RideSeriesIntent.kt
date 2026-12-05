package com.yuldash.app.data

import java.time.OffsetDateTime
import java.time.temporal.ChronoUnit
import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

internal data class RideSeriesDate(
    val departureUtc: String,
    val commandKey: String,
    val payloadHash: String,
)

internal data class RideSeriesIntent(
    val baseKey: String,
    val rideBody: String,
    val dates: List<RideSeriesDate>,
) {
    fun requestBody(selected: List<RideSeriesDate> = dates): JSONObject {
        require(selected.isNotEmpty() && dates.containsAll(selected))
        return JSONObject()
            .put("ride", JSONObject(rideBody))
            .put("departures", JSONArray(selected.map { it.departureUtc }))
    }

    companion object {
        const val MAX_DATES = 10
        private val keyPattern = Regex("[A-Za-z0-9_-]{16,115}")
        private val hashPattern = Regex("[a-f0-9]{64}")

        fun minute(value: String): String =
            OffsetDateTime.parse(value).toInstant().truncatedTo(ChronoUnit.MINUTES).toString()

        fun storedDate(utc: String, key: String, hash: String): RideSeriesDate {
            require(minute(utc) == utc && hash.matches(hashPattern))
            val baseKey = key.substringBeforeLast('-')
            require(baseKey.matches(keyPattern) && key == commandKey(utc, baseKey))
            return RideSeriesDate(utc, key, hash)
        }

        private fun commandKey(utc: String, baseKey: String) = "$baseKey-${utc.take(16).filter(Char::isDigit)}"

        fun create(
            draft: JSONObject,
            departures: List<String>,
            baseKey: String = CommandFingerprint.KEY_PREFIX + UUID.randomUUID(),
        ): RideSeriesIntent {
            require(departures.size in 1..MAX_DATES)
            require(baseKey.matches(keyPattern))
            val ride = JSONObject(draft.toString()).apply { remove("depart_at") }
            val dates = departures.map(::minute).distinct().sorted()
            return RideSeriesIntent(baseKey, ride.toString(), dates.map { utc ->
                val dateBody = JSONObject().put("ride", ride).put("depart_at", utc)
                val fingerprint = CommandFingerprint.create("ride.create", null, dateBody)
                RideSeriesDate(utc, commandKey(utc, baseKey), fingerprint.payloadHash)
            })
        }
    }
}
