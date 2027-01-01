package com.yuldash.app.data

import android.content.Context
import android.content.SharedPreferences
import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

internal const val TAXI_DRAFT = "taxi_route_draft"
internal const val TAXI_REVISION = "taxi_route_revision"
internal const val TAXI_DRAFT_TTL = 24 * 60 * 60 * 1000L

internal fun TaxiStop.draftPoint() = JSONArray().put(lat).put(lng).put(text)
internal fun JSONArray.draftStop(): TaxiStop {
    require(length() == 3)
    val lat = getDouble(0)
    val lng = getDouble(1)
    require(lat in -90.0..90.0 && lng in -180.0..180.0)
    return TaxiStop(lat, lng, getString(2))
}

internal data class TaxiRouteDraft(
    val pickup: TaxiStop?, val destination: TaxiStop?, val stops: List<TaxiStop>,
    val category: String, val options: String, val womenOnly: Boolean,
    val roundTrip: Boolean, val waitMinutes: Int, val scheduled: Long?,
    val breakdownSourceId: Int? = null,
) {
    fun encode(owner: String, at: Long) = JSONObject()
        .put("owner", owner).put("at", at)
        .put("pickup", pickup?.draftPoint()).put("destination", destination?.draftPoint())
        .put("stops", JSONArray().also { array -> stops.forEach { array.put(it.draftPoint()) } })
        .put("category", category).put("options", options).put("women", womenOnly)
        .put("round", roundTrip).put("wait", waitMinutes).put("scheduled", scheduled ?: JSONObject.NULL)
        .put("breakdown_source_id", breakdownSourceId)
        .toString()

    companion object {
        fun decode(raw: String, owner: String, now: Long): TaxiRouteDraft? = runCatching {
            val obj = JSONObject(raw)
            require(obj.getString("owner") == owner)
            require(now - obj.getLong("at") in 0L until TAXI_DRAFT_TTL)
            val stops = obj.getJSONArray("stops")
            require(stops.length() <= com.yuldash.app.InstantStopsMax)
            require(obj.has("scheduled"))
            TaxiRouteDraft(
                obj.optJSONArray("pickup")?.draftStop(), obj.optJSONArray("destination")?.draftStop(),
                List(stops.length()) { stops.getJSONArray(it).draftStop() },
                obj.getString("category"), obj.getString("options"), obj.getBoolean("women"),
                obj.getBoolean("round"), obj.getInt("wait"),
                if (obj.isNull("scheduled")) null else obj.getLong("scheduled"),
                obj.optInt("breakdown_source_id").takeIf { it > 0 },
            )
        }.getOrNull()
    }
}

/** Используем выбранное хранилище авторизации. Счётчик поколения живёт только до перезапуска. */
internal class TaxiDraftStore private constructor(
    private val prefs: SharedPreferences, private val generation: Long,
    private val owner: String, val revision: String, val initial: TaxiRouteDraft?,
) {
    fun ordinaryInitial(context: Context): TaxiRouteDraft? = initial?.takeUnless { route ->
        route.breakdownSourceId?.let { TaxiOrderAttempt.breakdownSchedulePending(context, generation, it) } == true
    }

    fun discard() {
        ApiClient.runIfCurrentSession(generation) {
            if (prefs.getString(TAXI_REVISION, null) == revision) {
                prefs.edit().remove(TAXI_DRAFT).remove(TAXI_REVISION).apply()
            }
        }
    }

    private var previous = initial
    fun save(route: TaxiRouteDraft?): Boolean {
        var ok = false
        ApiClient.runIfCurrentSession(generation) {
            if (prefs.getString(TAXI_REVISION, null) != revision) return@runIfCurrentSession
            if (route != previous) {
                prefs.edit().putString(TAXI_DRAFT, route?.encode(owner, System.currentTimeMillis())).apply()
                previous = route
            }
            ok = true
        }
        return ok
    }

    companion object {
        fun open(prefs: SharedPreferences?, generation: Long): TaxiDraftStore? {
            val store = prefs ?: return null
            val uid = ApiClient.myUserId() ?: return null
            val scope = store.getString(SNAPSHOT_AUTH_SCOPE, null) ?: return null
            val owner = UUID.nameUUIDFromBytes("${ApiClient.apiBase()}/$uid/$scope".toByteArray()).toString()
            val raw = store.getString(TAXI_DRAFT, null)
            val route = raw?.let { TaxiRouteDraft.decode(it, owner, System.currentTimeMillis()) }
            val revision = store.getString(TAXI_REVISION, null)?.takeIf { raw == null || route != null }
                ?: UUID.randomUUID().toString().also {
                    store.edit().remove(TAXI_DRAFT).putString(TAXI_REVISION, it).apply()
                }
            return TaxiDraftStore(store, generation, owner, revision, route)
        }
    }
}
