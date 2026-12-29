package com.yuldash.app

import android.os.Bundle
import android.os.Looper
import android.os.SystemClock
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.TripLocationBus
import kotlin.math.abs
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Reads the live passenger bus on main. Node owns activity navigation and the stand.
 *
 * Use an existing, saved synthetic session in the dedicated local-API APK. Invoke
 * AndroidJUnitRunner without first opening the trip, wait for phase R, then open
 * MainActivity normally and navigate to the synthetic booking. The runner launch
 * can replace the existing target process; this watcher does not attach to it.
 *
 * Args: v5206GeoWitness=true, bookingId, passengerId, nonce (32 lowercase hex),
 * samples (A:lat:lng,B:lat:lng, etc.),
 * optional watchMs (1000..300000, default 120000). Uppercase R and Z are reserved.
 * Coordinates in samples are exclusively nearby synthetic fixture values. Use
 * distinct letters even when starting a new watcher after force-stop.
 */
@RunWith(AndroidJUnit4::class)
class V5206NativeLocationWitnessTest {
    private data class Sample(val phase: Char, val lat: Double, val lng: Double)

    private companion object {
        const val TOLERANCE = 0.00005
        const val POLL_MS = 100L
        val PHASES = setOf('A', 'B', 'C', 'D', 'E', 'F')
        val LOCAL_APIS = setOf("http://127.0.0.1:8000", "http://localhost:8000")
    }

    @Test
    fun observesFreshDriverFixesForTheSyntheticPassenger() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val arguments = InstrumentationRegistry.getArguments()
        assumeTrue("Run this observer only on the designated synthetic stand", arguments.getString("v5206GeoWitness") == "true")
        val bookingId = arguments.getString("bookingId")?.toIntOrNull()
        require(bookingId != null && bookingId > 0) { "Synthetic booking ID required" }
        val passengerId = arguments.getString("passengerId")?.toIntOrNull()
        require(passengerId != null && passengerId > 0) { "Synthetic passenger ID required" }
        val nonce = arguments.getString("nonce")
        require(nonce != null && nonce.matches(Regex("[0-9a-f]{32}"))) { "Valid run nonce required" }
        val sampleArg = arguments.getString("samples")
        require(!sampleArg.isNullOrEmpty() && sampleArg.length <= 400) { "Synthetic samples required" }
        val samples = parseSamples(sampleArg)
        val watchMs = (arguments.getString("watchMs") ?: "120000").toLongOrNull()
        require(watchMs != null && watchMs in 1000L..300_000L) { "Invalid watch duration" }
        check(Looper.myLooper() !== Looper.getMainLooper()) { "Watcher requires the instrumentation thread" }

        fun publish(phase: Char, match: Boolean) {
            instrumentation.sendStatus(0, Bundle().apply {
                putString("v5206_geo", "$nonce $phase $match ${SystemClock.elapsedRealtime()}")
            })
        }

        data class InitialSnapshot(val session: Long, val localApi: Boolean, val correctPassenger: Boolean, val emptyBus: Boolean)
        lateinit var initial: InitialSnapshot
        instrumentation.runOnMainSync {
            val session = ApiClient.queueSessionGeneration()
            initial = InitialSnapshot(
                session,
                ApiClient.apiBase().trimEnd('/') in LOCAL_APIS,
                ApiClient.isCurrentSession(session) && ApiClient.myUserId() == passengerId,
                TripLocationBus.bookingId == null && TripLocationBus.peer == null,
            )
        }
        check(initial.localApi) { "Isolated loopback API required" }
        check(initial.correctPassenger) { "Active session of the synthetic passenger required" }
        check(initial.emptyBus) { "Start watcher before opening the booking in the new process" }
        val session = initial.session
        publish('R', true)

        val outstanding = samples.toMutableList()
        val deadline = SystemClock.elapsedRealtime() + watchMs
        while (SystemClock.elapsedRealtime() < deadline) {
            var currentSession = false
            var matched: Sample? = null
            instrumentation.runOnMainSync {
                currentSession = ApiClient.isCurrentSession(session)
                if (currentSession && TripLocationBus.bookingId == bookingId) {
                    // The server routes driver fixes only to the opposite role's
                    // inbox. The service publishes those fixes on the main thread.
                    val peer = TripLocationBus.peer?.takeIf { it.role == "driver" }
                    if (peer != null) {
                        matched = outstanding.firstOrNull { sample ->
                            abs(peer.lat - sample.lat) < TOLERANCE && abs(peer.lng - sample.lng) < TOLERANCE
                        }
                    }
                }
            }
            check(currentSession) { "Synthetic session changed during the watch" }
            matched?.let { sample ->
                outstanding.remove(sample)
                publish(sample.phase, true)
            }
            SystemClock.sleep(POLL_MS)
        }

        outstanding.forEach { publish(it.phase, false) }
        publish('Z', outstanding.isEmpty())
        check(outstanding.isEmpty()) { "Expected driver fix was not observed" }
    }

    private fun parseSamples(argument: String): List<Sample> {
        val samples = argument.split(',').map { entry ->
            val fields = entry.split(':')
            require(fields.size == 3) { "Expected phase and synthetic point" }
            val phase = fields[0].singleOrNull()
            val lat = fields[1].toDoubleOrNull()
            val lng = fields[2].toDoubleOrNull()
            require(phase != null && phase in PHASES &&
                lat != null && lat in -90.0..90.0 && lng != null && lng in -180.0..180.0) {
                "Invalid synthetic sample"
            }
            Sample(phase, lat, lng)
        }
        require(samples.map { it.phase }.toSet().size == samples.size) { "Duplicate sample phase" }
        samples.forEachIndexed { index, sample ->
            require(samples.take(index).none {
                abs(it.lat - sample.lat) < 2 * TOLERANCE && abs(it.lng - sample.lng) < 2 * TOLERANCE
            }) { "Overlapping synthetic samples" }
        }
        return samples
    }
}
