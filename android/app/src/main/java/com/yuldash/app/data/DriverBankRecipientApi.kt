package com.yuldash.app.data

import java.net.URI
import java.time.Instant
import org.json.JSONObject

private const val RECIPIENT_PATH = "/driver/bank-recipient"
private val recipientVersionPattern = Regex("[a-f0-9]{32}")
private val widgetTicketPattern = Regex("[A-Za-z0-9_-]{32,2048}={0,2}")

internal enum class DriverBankRecipientState(val wire: String) {
    Disabled("disabled"),
    Unconfigured("unconfigured"),
    Configured("configured"),
    RequiresReconnect("requires_reconnect"),
}

internal data class DriverBankRecipient(
    val state: DriverBankRecipientState,
    val version: String?,
    val canRevoke: Boolean,
)

internal enum class DriverBankRecipientMode(val wire: String) {
    Synthetic("synthetic"),
    YooKassaTest("yookassa_test"),
}

internal data class DriverBankRecipientSetup(
    val id: String,
    val version: String?,
    val expiresAt: Instant,
    val viaWidget: Boolean = false,
    val mode: DriverBankRecipientMode = DriverBankRecipientMode.Synthetic,
) {
    init {
        require(viaWidget || mode == DriverBankRecipientMode.Synthetic)
    }

    fun toJson(): JSONObject = JSONObject()
        .put("setup_id", id)
        .put("version", version ?: JSONObject.NULL)
        .put("mode", mode.wire)
        .put("expires_at", expiresAt.toString())
        .apply { if (viaWidget) put("flow", "widget") }
}

internal data class DriverBankRecipientConfirmation(val version: String)

internal class DriverBankWidgetLaunch(val setup: DriverBankRecipientSetup, val ticket: String)

internal data class DriverBankRecipientProgress(
    val confirmation: DriverBankRecipientConfirmation?,
    val captureReady: Boolean,
)

internal fun driverBankWidgetUrl(
    apiBase: String, launch: DriverBankWidgetLaunch, language: String, dark: Boolean, allowLocalHttp: Boolean,
): String {
    val base = URI(apiBase)
    require(base.host != null && base.rawUserInfo == null && base.rawQuery == null && base.rawFragment == null)
    val localHost = base.host in setOf("localhost", "127.0.0.1", "10.0.2.2", "[::1]")
    require(base.scheme == "https" || (base.scheme == "http" && allowLocalHttp && localHost))
    require(recipientVersionPattern.matches(launch.setup.id) && widgetTicketPattern.matches(launch.ticket))
    require(language == "ru" || language == "ba")
    val theme = if (dark) "dark" else "light"
    val originPath = apiBase.trimEnd('/') + RECIPIENT_PATH + "/widget-page"
    require(launch.setup.viaWidget)
    val mode = if (launch.setup.mode == DriverBankRecipientMode.Synthetic) "" else "&mode=${launch.setup.mode.wire}"
    return "$originPath#id=${launch.setup.id}&ticket=${launch.ticket}&lang=$language&theme=$theme$mode"
}

private fun JSONObject.recipientVersion(): String? =
    if (get("version") == JSONObject.NULL) null
    else getString("version").also { require(recipientVersionPattern.matches(it)) }

private fun JSONObject.toDriverBankRecipient(): DriverBankRecipient = DriverBankRecipient(
    state = DriverBankRecipientState.entries.first { it.wire == getString("state") },
    version = recipientVersion(),
    canRevoke = getBoolean("can_revoke"),
)

internal fun JSONObject.toDriverBankRecipientSetup(fromWidget: Boolean = false): DriverBankRecipientSetup {
    val mode = requireNotNull(DriverBankRecipientMode.entries.firstOrNull { it.wire == getString("mode") })
    val flow = opt("flow")
    require(flow == null || flow == "widget")
    return DriverBankRecipientSetup(
        id = getString("setup_id").also { require(recipientVersionPattern.matches(it)) },
        version = recipientVersion(),
        expiresAt = Instant.parse(getString("expires_at")),
        viaWidget = fromWidget || flow == "widget",
        mode = mode,
    )
}

private fun JSONObject.toDriverBankRecipientConfirmation(): DriverBankRecipientConfirmation =
    DriverBankRecipientConfirmation(requireNotNull(recipientVersion()))

internal suspend fun ApiClient.getDriverBankRecipient(generation: Long): Result<DriverBankRecipient> =
    accountSettingsRequest("GET", RECIPIENT_PATH, generation).mapCatching(JSONObject::toDriverBankRecipient)

internal suspend fun ApiClient.startDriverBankRecipient(
    version: String?, generation: Long,
): Result<DriverBankWidgetLaunch> {
    val body = JSONObject().put("version", version ?: JSONObject.NULL)
    return accountSettingsRequest("POST", "$RECIPIENT_PATH/setup/widget", generation, body).mapCatching {
        val ticket = it.getString("ticket").also { value -> require(widgetTicketPattern.matches(value)) }
        DriverBankWidgetLaunch(it.toDriverBankRecipientSetup(fromWidget = true), ticket)
    }
}

internal suspend fun ApiClient.confirmDriverBankRecipient(
    setup: DriverBankRecipientSetup, generation: Long,
): Result<DriverBankRecipientConfirmation> {
    val action = if (setup.viaWidget) "widget-confirm" else "confirm"
    val body = JSONObject().put("consent", true)
    if (!setup.viaWidget) body.put("token", "synthetic-${setup.id}")
    return accountSettingsRequest("POST", "$RECIPIENT_PATH/setup/${setup.id}/$action", generation, body)
        .mapCatching(JSONObject::toDriverBankRecipientConfirmation)
}

internal suspend fun ApiClient.getDriverBankRecipientProgress(
    setup: DriverBankRecipientSetup, generation: Long,
): Result<DriverBankRecipientProgress> {
    val action = if (setup.viaWidget) "widget" else "receipt"
    return accountSettingsRequest("GET", "$RECIPIENT_PATH/setup/${setup.id}/$action", generation).mapCatching {
        val confirmation = if (it.get("confirmation") == JSONObject.NULL) null
        else it.getJSONObject("confirmation").toDriverBankRecipientConfirmation()
        DriverBankRecipientProgress(confirmation, !setup.viaWidget || it.getBoolean("capture_ready"))
    }
}

internal suspend fun ApiClient.cancelDriverBankWidget(
    setup: DriverBankRecipientSetup, generation: Long,
): Result<Unit> {
    require(setup.viaWidget)
    return accountSettingsRequest("DELETE", "$RECIPIENT_PATH/setup/${setup.id}/widget", generation).map { Unit }
}

internal suspend fun ApiClient.revokeDriverBankRecipient(
    version: String, generation: Long,
): Result<DriverBankRecipient> =
    accountSettingsRequest("POST", "$RECIPIENT_PATH/revoke", generation, JSONObject().put("version", version))
        .mapCatching(JSONObject::toDriverBankRecipient)
