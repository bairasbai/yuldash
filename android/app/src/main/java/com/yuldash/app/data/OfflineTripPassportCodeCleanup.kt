package com.yuldash.app.data

/** Rebind an already verified legacy boarding grant without replacing its clock or tickets. */
internal fun restoreWithoutUsedCode(
    value: ColdTripPassport,
    candidate: TripPassSecureCandidate,
    disk: SnapshotDisk,
    scrubUsedCode: (TripPassSecureCandidate) -> TripPassSecureCandidate?,
    rebind: (ColdTripPassportGrant) -> Boolean,
): ColdTripPassport? {
    val saved = value.snapshot
    val grant = value.grant
    if (passportBoardingCodeMatches(saved.state.status, value.pass.boardingCode)) return value
    if (saved.state.status != "onboard" || grant.fromBoardedDetails || value.pass.boardingCode.isBlank()) return null

    val coldKey = saved.owner.barrier("cold-booking", saved.bookingId)
    val marker = "blocked:" + snapshotHash("used-boarding-code:" + grant.tripPassSha256)
    if (!disk.setBarrier(coldKey, marker)) return null
    val cleaned = scrubUsedCode(candidate) ?: return null
    if (cleaned.bookingId != saved.bookingId || cleaned.pass != value.pass.copy(boardingCode = "") ||
        cleaned.raw != cleaned.pass.toJson().toString() || cleaned.payloadSha256 != snapshotHash(cleaned.raw)) return null
    val rebound = grant.copy(tripPassSha256 = cleaned.payloadSha256)
    if (!rebind(rebound) || disk.barrier(coldKey) != marker || !disk.setBarrier(coldKey, null)) return null
    return ColdTripPassport(saved, cleaned.pass, rebound)
}
