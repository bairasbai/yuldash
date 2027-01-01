package com.yuldash.app.data

import android.content.Context
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

/** Owns disk writes and their epoch. Repository creation uses the same monitor as the session authority. */
internal class OfflineTripSnapshotDisk(
    private val authorityMonitor: Any,
    private val changed: () -> Unit,
    private val logoutPending: () -> Unit,
    private val openRepository: (SnapshotDisk) -> OfflineTripSnapshotRepository,
) {
    val access = Mutex()
    @Volatile var epoch = 0L
        private set
    @Volatile var resetPending = false
        private set
    @Volatile var context: Context? = null
        private set
    @Volatile var opened: OfflineTripSnapshotRepository? = null
        private set
    private val writes = MutableStateFlow(SnapshotPersistence.UNCHANGED)
    val persistence = writes.asStateFlow()

    fun init(context: Context) {
        this.context = context.applicationContext
    }

    fun repository(): OfflineTripSnapshotRepository? {
        opened?.let { return it }
        return synchronized(authorityMonitor) {
            opened ?: context?.let { app -> runCatching {
                val cleanup = SnapshotLogoutCleanup(app)
                if (cleanup.pending() != false) {
                    if (cleanup.pending() == true) logoutPending()
                    return@runCatching null
                }
                openRepository(SnapshotPreferencesDisk.open(app)).also { opened = it }
            }.getOrNull() }
        }
    }

    fun record(result: SnapshotPersistence) {
        writes.value = result
    }

    suspend fun publish(
        epoch: Long = this.epoch,
        durableAck: Boolean = false,
        action: suspend () -> SnapshotPersistence,
    ): SnapshotPersistence {
        val write: suspend () -> SnapshotPersistence = {
            access.withLock {
                if (epoch != this.epoch) SnapshotPersistence.STALE
                else runCatching { action() }.getOrDefault(SnapshotPersistence.NOT_DURABLE)
            }
        }
        val result = if (durableAck) withContext(NonCancellable) { write() } else write()
        record(result)
        changed()
        return result
    }

    fun beginReset(): Long {
        resetPending = true
        epoch++
        changed()
        return epoch
    }

    suspend fun finishReset(context: Context, resetEpoch: Long) {
        access.withLock {
            if (resetEpoch != epoch) return@withLock
            record(SnapshotLogoutCleanup(context).run())
            opened = null
            if (resetEpoch == epoch) resetPending = writes.value != SnapshotPersistence.COMMITTED
            changed()
        }
    }

    fun ensureResetCommitted(): Boolean {
        if (resetPending) return false
        val app = context ?: return true
        val cleanup = SnapshotLogoutCleanup(app)
        return when (cleanup.pending()) {
            false -> true
            true -> {
                val result = cleanup.run()
                record(result)
                result == SnapshotPersistence.COMMITTED
            }
            null -> false
        }
    }

    fun resetForTest() {
        opened = null
        context = null
        resetPending = false
        epoch++
    }

    fun installForTest(repository: OfflineTripSnapshotRepository) {
        opened = repository
    }
}
