package com.yuldash.app.data

import java.util.UUID
import org.json.JSONObject

data class RideshareCodriverDto(val name: String, val verified: Boolean)

internal fun JSONObject.readCodriver(): RideshareCodriverDto? {
    val member = optJSONObject("codriver") ?: return null
    val name = (member.opt("name") as? String)?.trim()?.takeIf(String::isNotEmpty) ?: return null
    val verified = member.opt("verified") as? Boolean ?: return null
    return RideshareCodriverDto(name, verified)
}

internal fun JSONObject.readCodriverCrewVersion(): Long? = nonNegativeVersion("codriver_crew_version")

internal fun JSONObject.readExpectedCodriverVersion(): Long? =
    if (has("expected_codriver_version")) requireNotNull(nonNegativeVersion("expected_codriver_version")) else null

private fun JSONObject.nonNegativeVersion(key: String): Long? = when (val value = opt(key)) {
    is Int -> value.toLong().takeIf { it >= 0L }
    is Long -> value.takeIf { it >= 0L }
    else -> null
}

internal enum class CodriverStatus(val wire: String) {
    Requested("requested"), Pending("pending"), Accepted("accepted"), Declined("declined");

    companion object {
        fun read(value: String): CodriverStatus = entries.single { it.wire == value }
    }
}

internal data class CodriverOwnerState(val canInvite: Boolean, val invitationId: UUID?, val status: CodriverStatus?)

internal data class CodriverInvitation(
    val id: UUID,
    val status: CodriverStatus,
    val driverName: String,
    val from: String,
    val to: String,
    val departAt: String,
    val termsVersion: Long,
    val rideId: Int,
    val expiresAt: String,
)

internal object RideshareCodriverApi {
    private const val INBOX = "/rideshare/codriver/invitations"

    suspend fun owner(ride: Int, owner: Long): Result<CodriverOwnerState> =
        ApiClient.authorized("GET", "/rides/$ride/codriver", null, owner, freshRead = true).mapCatching { body ->
            val invitation = (body.opt("invitation_id") as? String)?.let(::readCodriverId)
            val status = (body.opt("status") as? String)?.let { CodriverStatus.read(it) }
            require((invitation == null) == (status == null))
            require(status == null || status == CodriverStatus.Requested || status == CodriverStatus.Accepted)
            CodriverOwnerState(invitation == null && body.opt("can_invite") == true, invitation, status)
        }

    suspend fun invite(ride: Int, invitation: UUID, phone: String, owner: Long): Result<Unit> =
        mutate("POST", ownerPath(ride), JSONObject().put("invitation_id", invitation.toString()).put("phone", phone), owner)
            .mapCatching { require(readCodriverId(it.getString("invitation_id")) == invitation) }

    suspend fun revoke(ride: Int, invitation: UUID, owner: Long): Result<Unit> =
        mutate("DELETE", "${ownerPath(ride)}/$invitation", null, owner).map { Unit }

    suspend fun inbox(owner: Long): Result<List<CodriverInvitation>> =
        ApiClient.authorized("GET", INBOX, null, owner, arrayResponse = true, freshRead = true).mapCatching { body ->
            val rows = body.getJSONArray("items")
            List(rows.length()) { index ->
                val row = rows.getJSONObject(index)
                val status = CodriverStatus.read(row.getString("status"))
                require(status == CodriverStatus.Pending || status == CodriverStatus.Accepted)
                CodriverInvitation(
                    id = readCodriverId(row.getString("invitation_id")),
                    status = status,
                    driverName = row.optString("driver_name"),
                    from = row.getString("from_city"),
                    to = row.getString("to_city"),
                    departAt = row.getString("depart_at"),
                    termsVersion = requireNotNull(row.nonNegativeVersion("terms_version")),
                    rideId = requireNotNull(row.positiveIntId("ride_id")),
                    expiresAt = row.getString("expires_at"),
                )
            }
        }

    suspend fun answer(invitation: CodriverInvitation, accept: Boolean, owner: Long): Result<Unit> {
        if (invitation.termsVersion < 0L) return Result.failure(IllegalArgumentException("Invalid terms version"))
        val body = JSONObject().put("accept", accept).put("expected_terms_version", invitation.termsVersion)
        return mutate("POST", "$INBOX/${invitation.id}/answer", body, owner).mapCatching { receipt ->
            val status = if (accept) CodriverStatus.Accepted else CodriverStatus.Declined
            require(readCodriverId(receipt.getString("invitation_id")) == invitation.id && receipt.getString("status") == status.wire)
        }
    }

    private fun ownerPath(ride: Int) = "/rides/$ride/codriver/invitations"

    private suspend fun mutate(method: String, path: String, body: JSONObject?, owner: Long): Result<JSONObject> =
        ApiClient.bookingCommandRequest(method, path, body?.toString(), owner, ApiClient.apiBase(), blockDuringDeletion = true)
}

private val compactInvitationId = Regex("[0-9a-fA-F]{32}")
private val canonicalInvitationId = Regex("[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")

internal fun readCodriverId(value: String): UUID {
    val canonical = if (compactInvitationId.matches(value)) {
        "${value.substring(0, 8)}-${value.substring(8, 12)}-${value.substring(12, 16)}-" +
            "${value.substring(16, 20)}-${value.substring(20, 32)}"
    } else {
        require(canonicalInvitationId.matches(value))
        value
    }
    return UUID.fromString(canonical).also { require(it.version() == 4 && it.variant() == 2) }
}
