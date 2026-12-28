package com.yuldash.app.data

import java.time.LocalDate
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import org.json.JSONObject

internal object PretripApi {
    private const val PATH = "/taxi/pretrip"
    private val timestamp = Regex(
        """[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})?""",
    )

    suspend fun read(owner: Long): Result<PretripDto> =
        ApiClient.authorized("GET", PATH, null, owner, freshRead = true).mapCatching(::parse)

    suspend fun confirm(owner: Long, note: String): Result<PretripDto> = ApiClient.authorized(
        "POST", PATH, JSONObject().put("health_ok", true).put("car_ok", true)
            .put("no_alcohol", true).put("note", note.take(300)),
        owner, oneShot = true, retryOnNetwork = false, withoutAuthReplay = true,
    ).mapCatching(::parse)

    private fun parse(body: JSONObject): PretripDto {
        val required = body.get("required") as Boolean
        val confirmed = body.get("confirmed") as Boolean
        val day = body.get("day") as String
        require(day.length == 10 && LocalDate.parse(day).toString() == day)
        val confirmedAt = when (val value = body.get("confirmed_at")) {
            JSONObject.NULL -> null
            is String -> {
                require(timestamp.matches(value))
                LocalDateTime.parse(value, DateTimeFormatter.ISO_DATE_TIME)
                value
            }
            else -> error("Invalid pretrip confirmation time")
        }
        require(!confirmed || confirmedAt != null)
        return PretripDto(required, confirmed, day, confirmedAt, body.get("note") as String)
    }
}
