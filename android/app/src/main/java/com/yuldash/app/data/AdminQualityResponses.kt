package com.yuldash.app.data

import org.json.JSONObject

internal fun manualTaxiPauseRemains(body: JSONObject): Boolean {
    check(body.opt("ok") == true && body.has("taxi_paused_until")) { "Unconfirmed manual taxi pause release" }
    return when (val deadline = body.opt("taxi_paused_until")) {
        JSONObject.NULL -> false
        is String -> deadline.isNotBlank().also { check(it) { "Invalid taxi pause deadline" } }
        else -> error("Missing taxi pause deadline")
    }
}
