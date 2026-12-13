package com.yuldash.app.data

/** Спор «Справедливости» (двусторонний разбор). Поля `reporterId/Name/Phone` и
 *  `respondentId/Name/Phone` заполнены ТОЛЬКО в админ-выдаче: участникам телефон второй
 *  стороны не отдаём — это приватность, не забывчивость.
 *  (Здесь нельзя писать «reporter» со звёздочкой перед косой чертой: пара символов закрывает
 *  KDoc раньше времени, и весь остаток файла компилятор читает как код.)
 *
 *  status: open | awaiting_response | under_review | appealed | resolved | closed
 *  myRole: reporter (я подал) | respondent (обвинили меня) | admin
 *  resolution: «» пока не решено; dismissed | warning | strike | suspend | ban | mutual_resolved */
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
    val disruptionAt: String? = null,
    val disruptionPickupAt: String? = null,
    val detourKind: String? = null,
    val detourRevision: Int? = null,
    val detourOwnerAnswer: DetourCaseOwnerAnswer? = null,
    val detourOwnerAnswerTarget: DetourOwnerAnswerTarget? = null,
    val detourDutyFollowup: DetourDutyFollowup? = null,
    val detourDutyAdmin: DetourDutyAdmin? = null,
) {
    /** Спор ещё живой — по нему можно что-то сделать. */
    val isActive: Boolean get() = status == "open" || status == "awaiting_response" ||
        status == "under_review" || status == "appealed"
    /** Ждём МОЕГО объяснения (меня обвинили и я ещё не ответил). */
    val needsMyStatement: Boolean get() = myRole == "respondent" && respondentStatement.isBlank() &&
        status != "resolved" && status != "closed"
    /** Решение вынесено — можно обжаловать (один раз). */
    val canAppeal: Boolean get() = status == "resolved" && appealStatus.isBlank()
    /** «Решили миром» — только заявитель и только до вердикта. */
    val canWithdraw: Boolean get() = myRole == "reporter" &&
        (status == "open" || status == "awaiting_response" || status == "under_review")
}
