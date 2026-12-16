package com.yuldash.app.data

/** Только номер текущего назначения. Детали запрашиваются отдельно с проверкой роли водителя. */
internal suspend fun ApiClient.taxiAssignment(generation: Long): Result<Int?> =
    authorized("GET", "/instant/driver/assignment", null, generation, freshRead = true, retryOnNetwork = false)
        .mapCatching { response ->
            require(response.has("order_id"))
            if (response.isNull("order_id")) null
            else (response.get("order_id") as Int).also { require(it > 0) }
        }
