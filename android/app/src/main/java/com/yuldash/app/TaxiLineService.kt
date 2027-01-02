package com.yuldash.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import com.yuldash.app.data.OfflineTripSnapshots
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Foreground-сервис «Я на линии» (такси, B7a-1). ОБРАЗЕЦ — TripLocationService (та же схема
 * старт/стоп, канал, GPS-слушатель). Пока водитель на линии, ИЗ ФОНА (экран погашен,
 * приложение свёрнуто):
 *  • presence-heartbeat (~15с) → водитель виден matcher'у, смена (§8) честно тикает;
 *  • опрос входящего оффера (~5с) → полноэкранное уведомление «Новый заказ 🚕»
 *    (TaxiOfferNotifier) — страховка к пушу.
 * Без сервиса Android замораживает корутины свёрнутого приложения через ~1 мин, presence
 * протухает (TTL) — водитель «исчезал» с линии, хотя тумблер включён.
 *
 * Останов: тумблер выключен (ProfileScreen зовёт stop) ИЛИ сервер отверг heartbeat
 * (401 выход / 403 долг·8ч·пауза качества / 409 «включи Я на линии») — глушим сами.
 * Приватность: координаты не логируем, сервер держит их только в Redis с TTL.
 */
class TaxiLineService : Service() {
    private class Line(val generation: Long, val since: Long, @Volatile var startId: Int) {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        @Volatile var lastFix: Location? = null
        var misses = 0
        var lastNotifiedOrderId = -1
    }
    @Volatile private var line: Line? = null
    private var lm: LocationManager? = null
    private var listener: LocationListener? = null
    private var currentLang = AppLanguage.Ru
    private var lineLost = false    // сервер нас уже не видит → уведомление говорит об этом честно

    private fun active(owner: Line) = line === owner && owner.scope.isActive &&
        ApiClient.isCurrentSession(owner.generation) && hasPreciseTaxiLocation()

    private fun finish(owner: Line) {
        if (line !== owner) return
        owner.lastFix = null
        owner.scope.cancel()
        clearRestart(owner.generation)
        stopSelf(owner.startId)
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val generation = ApiClient.queueSessionGeneration()
        val namespace = OfflineTripSnapshots.currentOwner()?.takeIf { it.generation == generation }?.namespace
        // При START_STICKY поколение процесса уже другое. Подтверждаем именно тот же вход.
        val authorized = if (intent == null) {
            namespace != null && runCatching {
                ApiClient.encryptedAccountPreferences(generation) { it.getString(OWNER_KEY, null) } == namespace
            }.getOrDefault(false)
        } else intent.getLongExtra(EXTRA_GENERATION, -1L) == generation &&
            intent.getStringExtra(EXTRA_PROCESS) == processId
        // Не вошёл или нет ТОЧНОЙ геолокации → на линии стоять нечем (presence без координат мёртв).
        // Почему именно FINE, а не «примерное» (аудит такси, P0-1): по presence matcher выбирает
        // ближайшего водителя, считает подачу и рисует машину пассажиру на карте. Примерное
        // местоположение — это километры погрешности: заказы уходили бы мимо, ETA врало бы,
        // а машина на карте стояла бы не там. Честнее один раз попросить точную, чем тихо
        // работать «как получится». Поэтому ProfileScreen НЕ включает тумблер без FINE — здесь
        // это только страховка (разрешение могли отозвать в настройках, пока сервис жил).
        if (!authorized || !ApiClient.isCurrentSession(generation) || !hasPreciseTaxiLocation()) {
            line?.takeIf { active(it) }?.let { it.startId = startId; return START_STICKY }
            clearRestart(generation)
            stopSelf(); return START_NOT_STICKY
        }
        intent?.getStringExtra(EXTRA_LANG)?.let {
            currentLang = runCatching { AppLanguage.valueOf(it) }.getOrDefault(AppLanguage.Ru)
        }
        val existing = line?.takeIf { active(it) }
        if (existing == null) {
            releaseLine()
            lineLost = false
        }
        ServiceCompat.startForeground(
            this, NOTIF_ID, buildNotification(),
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION else 0,
        )
        if (existing != null) {
            existing.startId = startId
            return START_STICKY
        }
        val now = SystemClock.elapsedRealtimeNanos()
        val owner = Line(generation, intent?.getLongExtra(EXTRA_SINCE, now) ?: now, startId)
        line = owner
        if (!active(owner)) {
            finish(owner)
            return START_NOT_STICKY
        }
        if (intent != null && namespace != null) runCatching {
            ApiClient.encryptedAccountPreferences(generation) { it.edit().putString(OWNER_KEY, namespace).commit() }
        }
        startLocationUpdates(owner)
        startLoops(owner)
        return START_STICKY
    }

    /** GPS-слушатель (паттерн TripLocationService): GPS основной, NETWORK — фолбэк. */
    private fun startLocationUpdates(owner: Line) {
        if (!active(owner)) return
        val manager = getSystemService(Context.LOCATION_SERVICE) as LocationManager
        lm = manager
        val l = object : LocationListener {
            override fun onLocationChanged(loc: Location) {
                if (!active(owner)) {
                    finish(owner)
                    return
                }
                if (loc.elapsedRealtimeNanos >= owner.since) owner.lastFix = Location(loc)
            }
            override fun onProviderEnabled(p: String) {}
            override fun onProviderDisabled(p: String) {}
            @Deprecated("Deprecated in Java")
            override fun onStatusChanged(p: String?, s: Int, e: Bundle?) {}
        }
        listener = l
        runCatching {
            if (manager.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
                manager.getLastKnownLocation(LocationManager.GPS_PROVIDER)?.let(l::onLocationChanged)
                manager.requestLocationUpdates(LocationManager.GPS_PROVIDER, 10_000L, 0f, l)
            } else if (manager.isProviderEnabled(LocationManager.NETWORK_PROVIDER)) {
                manager.requestLocationUpdates(LocationManager.NETWORK_PROVIDER, 10_000L, 0f, l)
            }
        }
    }

    private fun startLoops(owner: Line) {
        // ① Presence ~15с. Сервер отверг (401/403/409) → линия закончилась (выход, долг,
        // 8-часовой лимит, пауза качества, «Я на линии» снят) → сервис больше не нужен.
        owner.scope.launch {
            while (isActive) {
                if (!active(owner)) return@launch finish(owner)
                val fix = owner.lastFix
                if (fix != null && canSendTaxiPresence(fix.elapsedRealtimeNanos)) {
                    val res = ApiClient.instantPresence(fix.latitude, fix.longitude, owner.generation) {
                        active(owner) && canSendTaxiPresence(fix.elapsedRealtimeNanos)
                    }
                    if (!active(owner)) return@launch finish(owner)
                    val отказ = res.exceptionOrNull() as? ApiException
                    val status = отказ?.status
                    if (status == 401 || status == 403 || status == 409) {
                        // Сервер снял с линии и СКАЗАЛ ПОЧЕМУ — раньше эти слова выбрасывались,
                        // сервис молча выключался, а тумблер в приложении оставался зелёным.
                        // Водитель стоял и ждал заказы, которых не будет (аудит сценариев
                        // 30.08, P0). Причина уходит в то же уведомление, которое человек и так
                        // держит перед глазами всю смену.
                        ApiClient.runIfCurrentSession(owner.generation) {
                            if (active(owner)) tellLineClosed(отказ?.message?.takeIf { it.isNotBlank() })
                        }
                        finish(owner)
                        return@launch
                    }
                    // Сетевая ошибка — сама по себе не страшна: следующий тик через 15с, а сервер
                    // держит presence ~60с. Но если тиков не проходит ПОДРЯД больше этого запаса,
                    // сервер нас уже забыл, а телефон всё ещё показывает «Ты на линии». Водитель
                    // стоит на трассе и ждёт заказы, которых не будет, потому что для сервера его
                    // нет (аудит 2026-08-06). Молчать тут — то же самое, что показать «заявок нет»
                    // при мёртвой сети: экран уверен, а человек обманут.
                    if (res.isSuccess) {
                        owner.misses = 0
                        setLineLost(owner, false)
                    } else {
                        if (++owner.misses >= PRESENCE_MISSES_TO_WARN) setLineLost(owner, true)
                    }
                } else {
                    if (++owner.misses >= PRESENCE_MISSES_TO_WARN) setLineLost(owner, true)
                }
                delay(PRESENCE_INTERVAL_MS)
            }
        }
        // ② Опрос оффера ~5с — страховка к push (B7a-2): нашли новый → полноэкранное уведомление.
        owner.scope.launch {
            while (isActive) {
                if (!active(owner)) return@launch finish(owner)
                val o = ApiClient.getDriverOffer(owner.generation).getOrNull()
                if (!active(owner)) return@launch finish(owner)
                ApiClient.runIfCurrentSession(owner.generation) {
                    if (active(owner) && o != null && o.status == "offered" && o.id != owner.lastNotifiedOrderId) {
                        owner.lastNotifiedOrderId = o.id
                        TaxiOfferNotifier.show(
                            this@TaxiLineService, o.id, o.fromText, o.toText, o.priceEstimate, currentLang,
                        )
                    }
                }
                delay(OFFER_POLL_MS)
            }
        }
        // ③ Сторож (паттерн TripLocationService): если ProfileScreen крашнулся и не позвал stop(),
        // не висим вечно. Смена ограничена 8ч на сервере (presence → 403), это второй пояс.
        owner.scope.launch { delay(MAX_LIFETIME_MS); finish(owner) }
    }

    /**
     * Сервер закрыл линию и объяснил причину — показать её ОТДЕЛЬНЫМ уведомлением.
     *
     * Постоянное уведомление смены гаснет вместе с сервисом, поэтому написать причину в него
     * бессмысленно: она мигнёт и исчезнет. Здесь обычное уведомление, которое остаётся на
     * экране и по нажатию открывает приложение — там человек починит то, о чём сказал сервер.
     *
     * Причины нет (сервер промолчал) — не выдумываем: тогда просто выключаемся, как раньше.
     */
    private fun tellLineClosed(reason: String?) {
        if (reason == null) return
        runCatching {
            val open = PendingIntent.getActivity(
                this, 1, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
            )
            val n = NotificationCompat.Builder(this, CHANNEL)
                .setContentTitle(appTextFor(currentLang, "Юлдаш · Линия закрыта", "Юлдаш · Линия ябыҡ"))
                .setContentText(reason)
                .setStyle(NotificationCompat.BigTextStyle().bigText(reason))
                .setSmallIcon(android.R.drawable.ic_dialog_alert)
                .setContentIntent(open)
                .setAutoCancel(true)
                .build()
            getSystemService(NotificationManager::class.java)?.notify(NOTIF_ID_CLOSED, n)
        }
    }

    /** Уведомление на экране — правда о том, видит ли нас сервер. Меняется на лету. */
    private fun setLineLost(owner: Line, lost: Boolean) {
        ApiClient.runIfCurrentSession(owner.generation) {
            if (active(owner) && lineLost != lost) {
                lineLost = lost
                runCatching { getSystemService(NotificationManager::class.java)?.notify(NOTIF_ID, buildNotification()) }
            }
        }
    }

    private fun buildNotification(): Notification {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(NotificationManager::class.java)
            if (nm.getNotificationChannel(CHANNEL) == null) {
                nm.createNotificationChannel(
                    NotificationChannel(
                        CHANNEL,
                        appTextFor(currentLang, "На линии (такси)", "Линияла (такси)"),
                        NotificationManager.IMPORTANCE_LOW,
                    )
                )
            }
        }
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(this, CHANNEL)
            .setContentTitle(
                if (lineLost) appTextFor(currentLang, "Юлдаш · Связь потеряна", "Юлдаш · Бәйләнеш юғалды")
                else appTextFor(currentLang, "Юлдаш · Ты на линии 🚕", "Юлдаш · Һин линияла 🚕")
            )
            .setContentText(
                if (lineLost) appTextFor(
                    currentLang,
                    "Сервер тебя больше не видит — заказы не придут. Проверь интернет, вернёмся сами.",
                    "Сервер һине күрмәй — заказдар килмәй. Интернетты тикшер, үҙебеҙ кире ҡайтабыҙ.",
                ) else appTextFor(
                    currentLang,
                    "Ждём заказы рядом. Сойдёшь с линии — уведомление исчезнет.",
                    "Яҡында заказдар көтәбеҙ. Линиянан төшһәң — белдереү юғала.",
                )
            )
            .setSmallIcon(android.R.drawable.ic_menu_mylocation)
            .setOngoing(true)
            .setContentIntent(open)
            .build()
    }

    private fun releaseLine() {
        val released = line
        // После отсоединения запоздалый вызов завершения не удалит маркер перезапуска.
        line = null
        released?.scope?.cancel()
        listener?.let { runCatching { lm?.removeUpdates(it) } }
        listener = null
    }

    override fun onDestroy() {
        releaseLine()
        super.onDestroy()
    }

    companion object {
        const val EXTRA_LANG = "lang"
        private const val EXTRA_GENERATION = "line_generation"
        private const val EXTRA_PROCESS = "line_process"
        private const val EXTRA_SINCE = "line_since"
        private val processId = java.util.UUID.randomUUID().toString()
        private const val OWNER_KEY = "taxi_line_owner"
        private const val CHANNEL = "taxi_line"
        private const val NOTIF_ID = 4712
        // Отдельное уведомление «линию закрыли и вот почему»: постоянное гаснет вместе
        // с сервисом, а причина должна остаться на экране.
        private const val NOTIF_ID_CLOSED = 4713
        /** Сколько тиков подряд должно не пройти, чтобы честно сказать «сервер тебя не видит».
         *  Три тика ≈ 45с — предупреждаем до истечения TTL (60с). Меньше — паника на пустом
         *  месте (лифт, тоннель), больше — человек уже потерял заказы. */
        private const val PRESENCE_MISSES_TO_WARN = 3
        private const val OFFER_POLL_MS = 5_000L
        private const val MAX_LIFETIME_MS = 12 * 3600_000L   // страховка; реальный предел — 8ч смены на сервере

        internal fun startIntent(ctx: Context, lang: AppLanguage, generation: Long): Intent =
            Intent(ctx, TaxiLineService::class.java).putExtra(EXTRA_LANG, lang.name)
                .putExtra(EXTRA_GENERATION, generation).putExtra(EXTRA_PROCESS, processId)
                .putExtra(EXTRA_SINCE, SystemClock.elapsedRealtimeNanos())

        internal fun start(ctx: Context, lang: AppLanguage, generation: Long) {
            if (!ApiClient.isCurrentSession(generation) || !ctx.hasPreciseTaxiLocation()) return
            val i = startIntent(ctx, lang, generation)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) ctx.startForegroundService(i) else ctx.startService(i)
        }

        private fun clearRestart(generation: Long) {
            runCatching { ApiClient.encryptedAccountPreferences(generation) { it.edit().remove(OWNER_KEY).commit() } }
        }

        fun stop(ctx: Context) {
            clearRestart(ApiClient.queueSessionGeneration())
            ctx.stopService(Intent(ctx, TaxiLineService::class.java))
        }
    }
}


private const val PRESENCE_INTERVAL_MS = 15_000L

// Допускаем замер не старше одного тика сервиса. Серверный TTL (60 с)
// после потери GPS должен истечь, даже если пользователь не свернул карту.
internal fun freshTaxiPresence(measuredNanos: Long, nowNanos: Long): Boolean =
    measuredNanos > 0L && measuredNanos <= nowNanos && nowNanos - measuredNanos < PRESENCE_INTERVAL_MS * 1_000_000L

internal fun Context.canSendTaxiPresence(measuredNanos: Long): Boolean =
    hasPreciseTaxiLocation() && freshTaxiPresence(measuredNanos, SystemClock.elapsedRealtimeNanos())
