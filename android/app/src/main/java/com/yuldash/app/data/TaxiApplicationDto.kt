package com.yuldash.app.data

import java.io.IOException
import org.json.JSONArray
import org.json.JSONObject

/** Заявка «Стать таксистом» (580-ФЗ). В админ-списке дополнительно приходят user_id/name/phone. */
data class TaxiApplicationDto(
    val id: Int,
    val status: String,          // pending | approved | rejected
    val inn: String,
    val permitNumber: String,
    val permitPhotoUrl: String,
    val osagoUrl: String,
    val selfieUrl: String,           // селфи с правами в руках (сверка лица) — Уровень 1
    val criminalRecordUrl: String,   // справка о несудимости (опц.)
    val birthDate: String,       // YYYY-MM-DD
    val licenseSinceYear: Int,
    val licenseSinceDate: String? = null,
    // Сроки документов (580-ФЗ). null = не указан. Значения по умолчанию — на случай старого сервера.
    val osagoUntil: String? = null,
    val permitUntil: String? = null,
    val inspectionUntil: String? = null,   // диагностическая карта (техосмотр)
    // ОСГОП — страховка ответственности перевозчика, обязательна с 01.09.2024. Была в базе,
    // но не доезжала до экрана: не показывалась и никогда не истекала (аудит 30.08).
    val osgopUntil: String? = null,
    val osagoPhotoRequired: Boolean = false,
    val docsExpired: Boolean = false,      // допуск к такси снят до обновления документа
    val docsMissing: List<String> = emptyList(),   // какие сроки не заполнены (модератору и водителю)
    val docsDaysLeft: Int? = null,         // дней до ближайшего истечения (отрицательное = просрочен)
    // Что ответил государственный реестр (580-ФЗ). Три состояния, и различать их обязательно:
    // проверяли и подтвердили; проверяли и разрешения нет; не спрашивали или реестр молчал —
    // тогда не показываем ничего, человек не виноват в нашем таймауте.
    val permitRegistryChecked: Boolean = false,
    val permitRegistryOk: Boolean = false,
    val permitRegistryUntil: String? = null,
    val comment: String,         // комментарий админа при отклонении
    val createdAt: String,
    val reviewedAt: String?,
    // Только в списке админа (в личной заявке пустые):
    val userId: Int = 0,
    val name: String = "",
    val phone: String = "",
    val invitedBy: String? = null,   // «кто пригласил» (доверие между своими) — только в админ-списке
    val vehicle: AdminTaxiVehicleDto? = null,
    val reviewVersion: String? = null,
    val classReviewSupported: Boolean = false,
)

data class AdminTaxiVehicleDto(
    val make: String,
    val model: String,
    val color: String,
    val year: Int?,
    val seats: Int,
    val ac: Boolean,
    val sedan: Boolean,
    val leather: Boolean,
    val lightSalon: Boolean,
    val classes: List<String>,
)

data class AdminTaxiClassReview(
    val confirmedClasses: List<String>,
    val premiumVerified: Boolean,
    val vehicleChanges: AdminTaxiVehicleChanges? = null,
)

data class AdminTaxiVehicleChanges(
    val year: Int?,
    val ac: Boolean?,
    val sedan: Boolean?,
    val leather: Boolean?,
    val lightSalon: Boolean?,
)

internal fun adminTaxiApprovalBody(reviewVersion: String?, review: AdminTaxiClassReview?) =
    JSONObject().put("review_version", reviewVersion).apply {
        if (!reviewVersion.isNullOrBlank() && review != null) {
            put("confirmed_classes", JSONArray(review.confirmedClasses))
            if (review.premiumVerified) put("car_premium_verified", true)
            review.vehicleChanges?.let {
                put("car_year", it.year)
                put("car_ac", it.ac)
                put("car_sedan", it.sedan)
                put("car_leather", it.leather)
                put("car_light_salon", it.lightSalon)
            }
        }
    }

private fun JSONObject.toAdminTaxiVehicleDto() = AdminTaxiVehicleDto(
    make = optNullableString("make").orEmpty(),
    model = optNullableString("model").orEmpty(),
    color = optNullableString("color").orEmpty(),
    year = if (isNull("year")) null else optInt("year"),
    seats = optInt("seats"),
    ac = optBoolean("ac"),
    sedan = optBoolean("sedan"),
    leather = optBoolean("leather"),
    lightSalon = optBoolean("light_salon"),
    classes = optJSONArray("classes")?.let { a ->
        (0 until a.length()).mapNotNull { a.opt(it) as? String }
    }.orEmpty(),
)

internal fun JSONObject.toTaxiApplicationDto() = TaxiApplicationDto(
    id = optInt("id"),
    status = optString("status"),
    inn = optString("inn"),
    permitNumber = optString("permit_number"),
    permitPhotoUrl = optString("permit_photo_url"),
    osagoUrl = optString("osago_url"),
    selfieUrl = optString("selfie_url"),
    criminalRecordUrl = optString("criminal_record_url"),
    birthDate = optString("birth_date"),
    licenseSinceYear = optInt("license_since_year"),
    licenseSinceDate = optString("license_since_date").takeIf { !isNull("license_since_date") && it.isNotBlank() },
    osagoUntil = if (isNull("osago_until")) null else optString("osago_until").ifBlank { null },
    permitUntil = if (isNull("permit_until")) null else optString("permit_until").ifBlank { null },
    inspectionUntil = if (isNull("inspection_until")) null else optString("inspection_until").ifBlank { null },
    osgopUntil = if (isNull("osgop_until")) null else optString("osgop_until").ifBlank { null },
    osagoPhotoRequired = optBoolean("osago_photo_required"),
    docsExpired = optBoolean("docs_expired"),
    docsMissing = optJSONArray("docs_missing")?.let { a -> (0 until a.length()).map { a.optString(it) } } ?: emptyList(),
    docsDaysLeft = if (isNull("docs_days_left")) null else optInt("docs_days_left"),
    permitRegistryChecked = optBoolean("permit_registry_checked"),
    permitRegistryOk = optBoolean("permit_registry_ok"),
    permitRegistryUntil = optString("permit_registry_until").ifBlank { null },
    comment = optString("comment"),
    createdAt = optString("created_at"),
    reviewedAt = if (isNull("reviewed_at")) null else optString("reviewed_at").ifBlank { null },
    userId = optInt("user_id"),
    name = optString("name"),
    phone = optString("phone"),
    invitedBy = if (isNull("invited_by")) null else optString("invited_by").ifBlank { null },
    vehicle = optJSONObject("vehicle")?.toAdminTaxiVehicleDto(),
    reviewVersion = optNullableString("review_version"),
    classReviewSupported = opt("class_review_supported") == true,
)

internal fun JSONObject.toOwnTaxiApplicationDto(): TaxiApplicationDto {
    val id = opt("id") as? Number
    require(id != null && id.toInt() > 0 && id.toDouble() == id.toInt().toDouble())
    require(opt("status") in setOf("pending", "approved", "rejected"))
    require(opt("docs_expired") is Boolean && opt("osago_photo_required") is Boolean)
    return toTaxiApplicationDto()
}

internal suspend fun confirmTaxiApplicationWrite(
    response: Result<TaxiApplicationDto>,
    read: suspend () -> Result<TaxiApplicationDto>,
    matches: (TaxiApplicationDto) -> Boolean,
): Result<TaxiApplicationDto> {
    response.getOrNull()?.takeIf(matches)?.let { return Result.success(it) }
    val error = response.exceptionOrNull()
    if (error == null) return Result.failure(IllegalArgumentException("Taxi application write not confirmed"))
    if (error !is IOException) return response
    val observed = read().getOrNull()?.takeIf(matches)
    return observed?.let { Result.success(it) } ?: response
}
