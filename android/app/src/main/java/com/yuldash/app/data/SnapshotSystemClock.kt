package com.yuldash.app.data

import android.content.Context
import android.os.SystemClock
import android.provider.Settings

internal fun sampleSnapshotClock(boot: Int): SnapshotClock {
    val before = SystemClock.elapsedRealtime()
    return SnapshotClock(boot, System.currentTimeMillis(), before, SystemClock.elapsedRealtime())
}

internal fun readBootSnapshotClock(context: Context): SnapshotClock? = runCatching {
    val resolver = context.contentResolver
    val boot = Settings.Global.getInt(resolver, Settings.Global.BOOT_COUNT)
    val sample = sampleSnapshotClock(boot)
    require(boot == Settings.Global.getInt(resolver, Settings.Global.BOOT_COUNT))
    sample.takeIf { it.valid }
}.getOrNull()
