package com.yuldash.app.data

import org.json.JSONArray
import org.json.JSONObject

internal val directDriverPayMethods = listOf("cash", "sbp")

internal fun driverPayMethodList(array: JSONArray?): List<String> {
    if (array == null) return emptyList()
    val values = (0 until array.length()).mapNotNull { array.opt(it) as? String }.toSet()
    return directDriverPayMethods.filter { it in values }
}

internal data class DriverPaySettingsDto(
    val methods: List<String>,
    val updatedAt: String?,
    val cardBlockers: List<LocalizedSwitchBlocker> = emptyList(),
    val cardTestMode: Boolean = false,
    val cardSwitchOn: Boolean = false,
    val acceptsCard: Boolean = false,
    val cardRecipientVersion: String? = null,
)

internal fun JSONObject.toDriverPaySettings(): DriverPaySettingsDto =
    DriverPaySettingsDto(
        driverPayMethodList(getJSONArray("methods")),
        if (isNull("updated_at")) null else getString("updated_at"),
        localizedSwitchBlockers(optJSONArray("card_blockers")),
        cardTestMode = opt("card_test_mode") == true,
        cardSwitchOn = opt("card_switch_on") == true && optJSONArray("card_blockers") != null,
        acceptsCard = opt("accepts_card") == true,
        cardRecipientVersion = (opt("card_recipient_version") as? String)?.takeIf { it.matches(Regex("[a-f0-9]{32}")) },
    )

internal suspend fun ApiClient.getDriverPaySettings(generation: Long): Result<DriverPaySettingsDto> =
    accountSettingsRequest("GET", "/driver/pay-settings", generation).mapCatching(JSONObject::toDriverPaySettings)

internal suspend fun ApiClient.setDriverPaySettings(
    methods: List<String>, expectedUpdatedAt: String?, generation: Long,
    acceptsCard: Boolean? = null, expectedRecipientVersion: String? = null,
): Result<DriverPaySettingsDto> {
    val body = JSONObject().put("methods", JSONArray(methods))
        .put("expected_updated_at", expectedUpdatedAt ?: JSONObject.NULL)
    if (acceptsCard != null) body.put("accepts_card", acceptsCard)
    if (acceptsCard == true && expectedRecipientVersion != null) {
        body.put("expected_recipient_version", expectedRecipientVersion)
    }
    return accountSettingsRequest("PUT", "/driver/pay-settings", generation, body).mapCatching(JSONObject::toDriverPaySettings)
}
