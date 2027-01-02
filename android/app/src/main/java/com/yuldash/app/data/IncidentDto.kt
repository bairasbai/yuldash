package com.yuldash.app.data

import org.json.JSONObject

/** Спор «Справедливости» (двусторонний разбор). Поля `reporterId/Name/Phone` и
 *  `respondentId/Name/Phone` заполнены ТОЛЬКО в админ-выдаче: участникам телефон второй
 *  стороны не отдаём — это приватность, не забывчивость.
 *  (Здесь нельзя писать «reporter» со звёздочкой перед косой чертой: пара символов закрывает
 *  KDoc раньше времени, и весь остаток файла компилятор читает как код.)
 *
 *  status: open | awaiting_response | under_review | appealed | resolved | closed
 *  myRole: reporter (я подал) | respondent (обвинили меня) | admin
 *  resolution: «» пока не решено; dismissed | warning | strike | suspend | ban | mutual_resolved */
data class TaxiPaymentDisputeSummary(val id: Int, val status: String)

data class IncidentDto(
    val id: Int,
    val bookingId: Int?,
    val type: String,
    val severe: Boolean,          // тяжёлый тип — сразу к человеку, без ожидания объяснения
    val status: String,
    val reporterRole: String,     // кем был заявитель в поездке: driver | passenger
    val description: String,
    val respondentStatement: String,
    val respondedAt: String?,
    val resolution: String,
    val fault: String,            // none | reporter | respondent | both | unclear
    val resolutionNote: String,   // человеческое объяснение решения — видят ОБЕ стороны
    val compensationKop: Int,
    val appealText: String,
    val appealStatus: String,     // «» | requested | accepted | rejected
    val createdAt: String,
    val updatedAt: String,
    val resolvedAt: String?,
    val myRole: String,
    val otherName: String,        // имя второй стороны (без телефона)
    val evidenceUrls: List<String>,            // фото заявителя (приватные /secure/evidence)
    val respondentEvidenceUrls: List<String>,  // фото обвинённого
    val route: String?,           // маршрут поездки/доставки/такси-заказа — контекст спора
    // Только админ-выдача:
    val reporterId: Int = 0,
    val reporterName: String = "",
    val reporterPhone: String = "",
    val respondentId: Int = 0,
    val respondentName: String = "",
    val respondentPhone: String = "",
    val disruptionRevision: Int? = null,
    val childRestraintRevision: Int? = null,
    val disruptionAt: String? = null,
    val disruptionPickupAt: String? = null,
    val detourKind: String? = null,
    val detourRevision: Int? = null,
    val detourOwnerAnswer: DetourCaseOwnerAnswer? = null,
    val detourOwnerAnswerTarget: DetourOwnerAnswerTarget? = null,
    val detourDutyFollowup: DetourDutyFollowup? = null,
    val detourDutyAdmin: DetourDutyAdmin? = null,
    val controlCallReviewRevision: Int? = null,
    val taxiBoardingRevision: Int? = null,
    val taxiBoardingMotionDetected: Boolean? = null,
) {
    /** Спор ещё живой — по нему можно что-то сделать. */
    val isTaxiBoarding: Boolean get() = type == "taxi_boarding_dispute"
    val isActive: Boolean get() = status == "open" || status == "awaiting_response" ||
        status == "under_review" || status == "appealed"
    /** Ждём МОЕГО объяснения (меня обвинили и я ещё не ответил). */
    val needsMyStatement: Boolean get() = myRole == "respondent" && respondentStatement.isBlank() &&
        status != "resolved" && status != "closed"
    /** Решение вынесено — можно обжаловать (один раз). */
    val canAppeal: Boolean get() = !isTaxiBoarding && status == "resolved" && appealStatus.isBlank()
    /** «Решили миром» — только заявитель и только до вердикта. */
    val canWithdraw: Boolean get() = !isTaxiBoarding && myRole == "reporter" &&
        (status == "open" || status == "awaiting_response" || status == "under_review")
}

internal fun JSONObject.toIncidentDto(): IncidentDto {
    fun optionalInt(key: String): Int? = if (isNull(key)) null else optInt(key)
    fun optionalString(key: String): String? = if (isNull(key)) null else optString(key).takeIf { it.isNotBlank() }
    fun urls(key: String): List<String> =
        optJSONArray(key)?.let { a -> (0 until a.length()).map { a.optString(it) }.filter { it.isNotBlank() } } ?: emptyList()
    return IncidentDto(
        id = optInt("id"),
        bookingId = optionalInt("booking_id"),
        type = optString("type"),
        severe = optBoolean("severe"),
        status = optString("status"),
        reporterRole = optString("reporter_role"),
        description = optString("description"),
        respondentStatement = optString("respondent_statement"),
        respondedAt = optionalString("responded_at"),
        resolution = optString("resolution"),
        fault = optString("fault"),
        resolutionNote = optString("resolution_note"),
        compensationKop = optInt("compensation_kop"),
        appealText = optString("appeal_text"),
        appealStatus = optString("appeal_status"),
        createdAt = optString("created_at"),
        updatedAt = optString("updated_at"),
        resolvedAt = optionalString("resolved_at"),
        myRole = optString("my_role"),
        otherName = optString("other_name"),
        evidenceUrls = urls("evidence_urls"),
        respondentEvidenceUrls = urls("respondent_evidence_urls"),
        route = optionalString("booking_route"),
        // Только в админ-выдаче (у участников пусто — приватность: телефон второй стороны не отдаём).
        reporterId = optInt("reporter_id"),
        reporterName = optString("reporter_name"),
        reporterPhone = optString("reporter_phone"),
        respondentId = optInt("respondent_id"),
        respondentName = optString("respondent_name"),
        respondentPhone = optString("respondent_phone"),
        disruptionRevision = optionalInt("disruption_revision"),
        taxiBoardingRevision = (opt("taxi_boarding_revision") as? Int)?.takeIf { it > 0 },
        taxiBoardingMotionDetected = opt("taxi_boarding_motion_detected") as? Boolean,
        childRestraintRevision = optionalInt("child_restraint_revision"),
        disruptionAt = optionalString("disruption_at"),
        disruptionPickupAt = optionalString("disruption_pickup_at"),
        detourKind = (optJSONObject("detour_context")?.opt("kind") as? String)?.takeIf { it in detourKinds },
        detourRevision = detourRevision(),
        detourOwnerAnswer = optJSONObject("detour_owner_answer")?.detourCaseOwnerAnswer(),
        detourOwnerAnswerTarget = optJSONObject("detour_owner_answer_target")?.detourOwnerAnswerTarget(),
        detourDutyFollowup = optJSONObject("detour_followup")?.let { runCatching { it.detourDutyFollowup() }.getOrNull() },
        detourDutyAdmin = optJSONObject("detour_followup_admin")?.let { runCatching { it.detourDutyAdmin() }.getOrNull() },
        controlCallReviewRevision = (opt("control_call_review_revision") as? Int)?.takeIf { it >= 0 },
    )
}
