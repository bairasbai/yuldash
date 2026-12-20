package com.yuldash.app

import com.yuldash.app.data.SessionKeys
import com.yuldash.app.data.SNAPSHOT_AUTH_SCOPE
import com.yuldash.app.data.SNAPSHOT_BARRIERS_KEY
import com.yuldash.app.data.SNAPSHOT_META_PREFS
import com.yuldash.app.data.SNAPSHOT_SECURE_PREFS
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import kotlin.random.Random

/**
 * Сторож: у каждого ключа на диске записано, переживает ли он выход из аккаунта.
 *
 * Зачем (аудит 2026-08-12, волна 31). Телефон переходит из рук в руки — мужу, сыну, покупателю.
 * Выход из аккаунта должен уносить чужое и оставлять настройки самого устройства. Очистка была
 * написана списком «что вспомнили»: работала верно, но новый ключ мог тихо в неё не попасть,
 * и следующий владелец телефона получил бы кусок чужой жизни.
 *
 * Тест читает исходники и требует решения для КАЖДОГО ключа: либо он в `CLEARED_ON_LOGOUT`,
 * либо в `SURVIVES_LOGOUT` с человеческой причиной. Третьего (молчания) быть не должно.
 *
 * Это четвёртый прибор такого рода в проекте; три предыдущих (удаление аккаунта, уведомления,
 * сроки хранения) уже ловили забытое раньше человека.
 */
class SessionKeysGuardTest {

    /** Ключи-исключения: их пишет не приложение, а библиотека/системный слой. */
    private val notOurs = setOf<String>()

    private val root = File("src/main/java/com/yuldash/app")

    /**
     * Файлы исходников в ОДНОМ и том же порядке на любой машине.
     *
     * `walkTopDown` отдаёт файлы в порядке файловой системы, а он зависит от машины. 23.10.2026
     * GitHub сменил образ (ubuntu-26.04), порядок поменялся — и сторож, не тронутый ни на строчку,
     * покраснел: одноимённая константа `KEY` из одного файла затёрла `KEY` из другого. Сортировка —
     * страховка, но главное лекарство от этого — чтение констант внутри файла (см. `keysInSources`).
     */
    private fun sourceFiles(): List<File> {
        assertTrue("не нашёл исходники приложения: ${root.absolutePath}", root.isDirectory)
        return root.walkTopDown()
            .filter { it.isFile && it.extension == "kt" }
            .sortedBy { it.invariantSeparatorsPath }
            .toList()
    }

    private fun sources(): List<String> = sourceFiles().map { it.readText() }

    /**
     * Все ключи, которые приложение пишет на диск.
     *
     * Ищем несколько написаний, потому что до волны 109 сторож знал только первое и восемь
     * ключей прошли мимо него незамеченными:
     *  • `putString("mode_last", …)` — имя ключа прямо в строке;
     *  • `putString(KEY_PARCELS, …)` — имя спрятано в константе, её значение ищем отдельно;
     *  • `commitOfflineString(prefs, KEY, …)` — так пишется очередь исходящих (`queue`): обёртка
     *    над `putString`, поэтому самого `putString(KEY, …)` в её файле нет.
     * И `putStringSet` тоже: им сохраняются фильтры поиска, среди которых «только женщины».
     *
     * Константа читается из СВОЕГО файла. Раньше все `const val` из всех файлов сваливались в одну
     * таблицу по имени, и четыре разных `KEY` ("queue", "default_filters", "font_scale",
     * "trip_pass_deletions_v1") затирали друг друга: побеждал тот, кого прочли последним.
     * Теперь сперва смотрим в тот же файл; константу из другого файла берём, только если во всём
     * проекте у этого имени одно значение. Неоднозначность не угадываем — падаем и говорим об этом.
     *
     * [files] можно подать в любом порядке: результат от него не зависит (это проверяет тест ниже).
     */
    private fun keysInSources(files: List<File> = sourceFiles()): Set<String> {
        val literal = Regex("""put(?:String|Boolean|Int|Long|Float|StringSet)\("([a-z_0-9.]+)"""")
        val viaConst = Regex("""put(?:String|Boolean|Int|Long|Float|StringSet)\(\s*([A-Za-z_][A-Za-z_0-9]*)\s*,""")
        val viaCommit = Regex("""commitOfflineString\(\s*[^,]+,\s*([A-Za-z_][A-Za-z_0-9]*)\s*,""")
        val constDef = Regex("""val\s+([A-Z_][A-Z_0-9]*)\s*(?::\s*String\s*)?=\s*"([^"]+)"""")

        val texts = files.associateWith { it.readText() }
        // имя → значения, объявленные в этом файле
        val own: Map<File, Map<String, Set<String>>> = texts.mapValues { (_, text) ->
            constDef.findAll(text).groupBy({ it.groupValues[1] }, { it.groupValues[2] }).mapValues { it.value.toSet() }
        }
        // имя → значения по всему проекту (запасной путь для константы, объявленной в другом файле)
        val project: Map<String, Set<String>> = own.values.flatMap { it.entries }
            .groupBy({ it.key }, { it.value })
            .mapValues { (_, sets) -> sets.flatten().toSet() }

        val found = mutableSetOf<String>()
        val unclear = mutableListOf<String>()
        for ((file, text) in texts) {
            found += literal.findAll(text).map { it.groupValues[1] }
            val names = (viaConst.findAll(text) + viaCommit.findAll(text)).map { it.groupValues[1] }.toSet()
            for (name in names) {
                // Нет такой константы — это переменная (`key`, `k`), значение из исходников не узнать.
                val values = own.getValue(file)[name] ?: project[name] ?: continue
                if (values.size == 1) found += values.single()
                else unclear += "$name в ${file.relativeTo(root).invariantSeparatorsPath} — это ${values.sorted()}"
            }
        }
        assertTrue(
            "сторож не может однозначно понять, какой ключ пишется через константу: $unclear. " +
                "Назови константу по-разному в разных файлах или напиши ключ строкой прямо в вызове.",
            unclear.isEmpty(),
        )
        return found - notOurs
    }

    /**
     * Проверка зрения самого сторожа.
     *
     * Тест ниже устроен так, что ослепить его — значит сделать зелёным: чем меньше ключей он
     * находит, тем меньше «забытых». Ровно так он и жил до волны 109 — не видел ключи, спрятанные
     * в константах, и восемь штук молча проходили мимо. Поэтому здесь названы ключи,
     * заведомо записанные разными способами: пропал хоть один — сторож снова слепнет.
     *
     * Четыре ключа ниже живут в константах с одним и тем же именем `KEY`, по одному на файл.
     * Они здесь не случайно: 23.10.2026 именно на них сторож и споткнулся.
     */
    @Test
    fun `сторож видит ключи всех написаний, а не только строкой`() {
        val seen = keysInSources()
        val mustSee = mapOf(
            "user_name" to "прямо строкой: putString(\"user_name\", …)",
            "last_parcels" to "через константу: putString(KEY_PARCELS, …)",
            "default_filters" to "через putStringSet — им сохраняются фильтры поиска (KEY в SecondaryScreens.kt)",
            "font_scale" to "через KEY в CanonTokens.kt — одноимённая константа из другого файла её не перекрывает",
            "trip_pass_deletions_v1" to "через KEY в TripPassDeletion.kt — метки удалённых паспортов поездок",
            "queue" to "через commitOfflineString(…, KEY, …) в Outbox.kt — очередь неотправленных сообщений",
        )
        val blind = mustSee.filterKeys { it !in seen }
        assertTrue(
            "сторож перестал видеть такие ключи: ${blind.values}. Это делает его зелёным " +
                "и бесполезным: ненайденный ключ выглядит как «забытых нет».",
            blind.isEmpty(),
        )
    }

    /**
     * Сторож не должен зависеть от порядка, в котором система отдаёт файлы.
     *
     * Он уже один раз покраснел «сам по себе» — когда у GitHub сменился образ (23.10.2026). Здесь
     * тот же набор файлов читается в прямом, обратном и перемешанном порядке — ответ обязан быть
     * одинаковым. Если когда-нибудь снова кто-то начнёт складывать данные из файлов в общую
     * таблицу «последний победил», этот тест покраснеет на любой машине, а не только на новой.
     */
    @Test
    fun `сторож видит одно и то же, в каком бы порядке ни лежали файлы`() {
        val files = sourceFiles()
        val straight = keysInSources(files)
        assertEquals("обратный порядок файлов дал другой набор ключей", straight, keysInSources(files.reversed()))
        repeat(5) { round ->
            assertEquals(
                "перемешанный порядок файлов (раунд $round) дал другой набор ключей",
                straight,
                keysInSources(files.shuffled(Random(round))),
            )
        }
    }

    @Test
    fun `у каждого ключа на диске есть решение про выход из аккаунта`() {
        val decided = SessionKeys.CLEARED_BY_FILE.values.flatten().toSet() +
            SessionKeys.CLEARED_BY_STORE.values.flatten() + SessionKeys.SURVIVES_LOGOUT.keys
        val forgotten = (keysInSources() - decided).sorted()
        assertTrue(
            "эти ключи пишутся на диск, но никто не решил, переживают ли они выход из аккаунта: " +
                "$forgotten. Добавь их в SessionKeys.CLEARED_ON_LOGOUT (это данные аккаунта) " +
                "или в SURVIVES_LOGOUT с причиной (это настройка самого телефона).",
            forgotten.isEmpty(),
        )
    }

    @Test
    fun `выход из аккаунта действительно стирает то, что обещано`() {
        val src = File("src/main/java/com/yuldash/app/data/ApiClient.kt").readText()
        val logout = src.substringAfter("private fun clearLocalSession()").substringBefore("\n    }")
        assertTrue(
            "clearLocalSession перестал ходить по списку SessionKeys — список и код разъехались",
            logout.contains("SessionKeys.CLEARED_ON_LOGOUT"),
        )
        // Паспорта поездок (чужие имена и телефоны) и очередь исходящих — отдельные хранилища,
        // список ключей их не покрывает, поэтому проверяем отдельно.
        assertTrue("выход должен вызывать общую очистку снимков", Regex("""\bclearAssociatedPersonalData\(\s*snapshotReset\s*=\s*true\s*\)""").containsMatchIn(logout))
        val associated = associatedCleanup(src)
        assertTrue("паспорта поездок должны стираться при выходе", associated.contains("TripPassStore.clearAll"))
        assertTrue("очередь исходящих должна стираться при выходе", associated.contains("Outbox.clearAll"))
        assertTrue("явный выход должен вызывать очистку снимков", Regex("""if\s*\(\s*snapshotReset\s*\)\s*OfflineTripSnapshots\.logoutCleanup\(\s*\)""").containsMatchIn(associated))
    }

    @Test
    fun `причины «остаётся» написаны для человека, а не для галочки`() {
        for ((key, reason) in SessionKeys.SURVIVES_LOGOUT) {
            assertTrue("причина для $key слишком короткая: $reason", reason.length >= 20)
        }
    }

    @Test
    fun `ключ не может одновременно умирать и оставаться`() {
        val both = SessionKeys.CLEARED_BY_FILE.values.flatten().filter { it in SessionKeys.SURVIVES_LOGOUT.keys }
        assertTrue("ключи в обоих списках сразу: $both", both.isEmpty())
    }

    @Test
    fun `выход заходит в каждый ящик настроек, а не только в тот, где токен`() {
        val src = File("src/main/java/com/yuldash/app/data/ApiClient.kt").readText()
        val logout = src.substringAfter("private fun clearLocalSession()").substringBefore("\n    }")
        assertTrue("выход должен вызывать общую очистку снимков", Regex("""\bclearAssociatedPersonalData\(\s*snapshotReset\s*=\s*true\s*\)""").containsMatchIn(logout))
        val associated = associatedCleanup(src)
        assertTrue(
            "очистка перестала ходить по адресам из SessionKeys.CLEARED_BY_FILE — значит снова " +
                "чистит один ящик, хотя ключи лежат в нескольких",
            associated.contains("CLEARED_BY_FILE"),
        )
    }

    private fun associatedCleanup(src: String): String {
        val declaration = Regex("""private fun clearAssociatedPersonalData\(\s*snapshotReset:\s*Boolean\s*=\s*false\s*\)\s*\{""").find(src)
        assertTrue("общая очистка должна иметь явный snapshotReset=false для обычного запуска", declaration != null)
        return src.substring(requireNotNull(declaration).range.last + 1).substringBefore("\n    }")
    }

    @Test
    fun `у каждого ящика настроек есть решение про выход`() {
        val boxes = Regex("""getSharedPreferences\(\s*"([a-z_0-9]+)"""")
        val found = sources().flatMap { text -> boxes.findAll(text).map { it.groupValues[1] }.toList() }.toSet()
        val known = SessionKeys.CLEARED_BY_FILE.keys + setOf(
            "taxi_attempt_v1", // ключи динамические, при выходе весь ящик очищает TaxiOrderAttempt.clearOnLogout
            "yuldash_theme",     // тёмная тема — внешний вид устройства
            "yuldash_settings",  // звуки, уведомления, язык фоновых сервисов — настройки телефона
            "yuldash_secure",    // шифрованный ящик сессии: ключи те же, что у основного
            "login_methods",     // публичный список способов входа от сервера — не личные данные, переживает выход
            "yuldash_booking_commands", // только отпечатки и ключи; доступ подтверждается /me, удаление аккаунта чистит его раздел
            SNAPSHOT_META_PREFS,  // зарегистрированное хранилище запретов snapshot, очищается его владельцем
            SNAPSHOT_SECURE_PREFS, // зарегистрированные зашифрованные owner/scope payload snapshot
        )
        val unknown = (found - known).sorted()
        assertTrue(
            "появился новый ящик настроек, а про выход из аккаунта в нём никто не подумал: $unknown. " +
                "Либо внеси его в SessionKeys.CLEARED_BY_FILE, либо в список известных здесь — с причиной.",
            unknown.isEmpty(),
        )
    }

    @Test
    fun `живой GPS гасится весь, а не только у поездки`() {
        // Ищем по ПРИЗНАКУ, а не по имени. Первая версия сторожа искала классы, чьё имя
        // кончается на «LocationService», — и пропустила TaxiLineService, который назван
        // иначе, но льёт GPS так же (волна 115). Имя выбирает автор класса, признак — нет.
        val root = File("src/main/java/com/yuldash/app")
        val текут = root.walkTopDown()
            .filter { it.isFile && it.extension == "kt" }
            .filter { f ->
                val t = f.readText()
                t.contains("requestLocationUpdates") && t.contains(": Service()")
            }
            .map { it.nameWithoutExtension }
            .toList()
        assertTrue("не нашёл ни одного сервиса, который льёт GPS — сторож ослеп", текут.isNotEmpty())

        val stopper = File("src/main/java/com/yuldash/app/YuldashApp.kt").readText()
            .substringAfter("internal fun stopLiveTracking").substringBefore("\n}")
        val missed = текут.filterNot { stopper.contains("$it.stop(") }
        assertTrue(
            "эти сервисы льют GPS, но выход из аккаунта их не глушит: $missed. Телефон нового " +
                "владельца продолжит светить дорогу за прошлого — сервис умеет воскресать сам.",
            missed.isEmpty(),
        )
    }

    @Test
    fun `конец сессии убирает за собой, каким бы он ни был`() {
        // Дверей три: кнопка «Выйти», удаление аккаунта и «сессия истекла». Третья убирала
        // за собой хуже всех — не гасила GPS и не чистила память (волна 115).
        val app = File("src/main/java/com/yuldash/app/YuldashApp.kt").readText()
        val ветка = app.substringAfter("ApiClient.sessionExpired.collect").substringBefore("\n        }")
        assertTrue(
            "«сессия истекла» снова просто уводит на экран входа: живой GPS продолжает идти, " +
                "а в памяти остаются чужие доверенные контакты с телефонами",
            ветка.contains("endSession("),
        )
        val точка = app.substringAfter("internal fun endSession").substringBefore("\n}")
        assertTrue("конец сессии перестал гасить живой GPS", точка.contains("stopLiveTracking("))
        assertTrue("конец сессии перестал чистить чужое из памяти", точка.contains("clearUserData("))
    }

    @Test fun snapshotStoresAndScopeHaveExplicitOwnershipWithoutChangingPublicLoginMethods() {
        assertTrue(SNAPSHOT_AUTH_SCOPE in SessionKeys.CLEARED_ON_LOGOUT)
        assertEquals(listOf(SNAPSHOT_BARRIERS_KEY), SessionKeys.CLEARED_BY_STORE[SNAPSHOT_META_PREFS])
        assertEquals(emptyList<String>(), SessionKeys.CLEARED_BY_STORE[SNAPSHOT_SECURE_PREFS])
        assertTrue("public login methods must survive logout", "methods" in SessionKeys.SURVIVES_LOGOUT)
    }
}
