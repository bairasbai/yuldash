package com.yuldash.app

import android.Manifest
import android.app.Application
import androidx.test.core.app.ApplicationProvider
import com.yuldash.app.data.ApiClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.robolectric.Shadows
import java.util.concurrent.CopyOnWriteArrayList
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.LocalFireDepartment
import androidx.compose.material.icons.filled.LocalHospital
import androidx.compose.material.icons.filled.LocalPolice
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasScrollToNodeAction
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onLast
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * «В глубину»: продолжение выноса стейта из SosVerifyScreens.kt. Два умных экрана —
 * `SosScreen` (экстренный вызов + сигнал «своим») и `VerifyDriverScreen` (проверка водителя) —
 * разрезаны на умную обёртку (сеть/GPS/пикеры/эффекты) и чистый Content (`SosContent`,
 * `VerifyDriverContent`) на примитивах + колбэках. Здесь Content покрыт во всех «плохих»/крайних
 * состояниях: SOS активен/неактивен, есть/нет координат, статусы верификации (none/pending/
 * verified/rejected), клики → колбэки, disabled-кнопка. Раньше это было 0%.
 *
 * Бесконечных (пульсирующих) анимаций в этих Content нет → тестируем целиком, без autoAdvance=false.
 * Тексты сверены 1-в-1 с SosVerifyScreens.kt. Существующий SosVerifyContentTest покрывает мелкие
 * под-компоненты (StatusBanner / DocumentRow / SubmitErrorBanner / UploadTile / DriverReasonBanner) —
 * здесь их не дублируем.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], qualifiers = "w411dp-h2600dp")   // высокое окно: экран целиком, скролл-вызовы = no-op
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class SosVerifyDeepContentTest {

    @get:Rule
    val composeRule = createComposeRule()

    // Те же 3 службы, что зашиты в SosScreen (Россия): 102 · 101 · 103.
    private fun services() = listOf(
        SosService("police", "102", LocalizedText("Полиция", "Полиция"), Icons.Default.LocalPolice, "other"),
        SosService("fire", "101", LocalizedText("Пожарные", "Янғын"), Icons.Default.LocalFireDepartment, "breakdown"),
        SosService("ambulance", "103", LocalizedText("Скорая", "Тиҙ ярҙам"), Icons.Default.LocalHospital, "medical"),
    )

    // Хелпер: показать SosContent с настраиваемыми состояниями; по умолчанию — «спокойное» состояние.
    private fun setSos(
        lang: AppLanguage = AppLanguage.Ru,
        description: String = "",
        coordsText: String? = null,
        locating: Boolean = false,
        locFailed: Boolean = false,
        loggedIn: Boolean = true,
        sent: Boolean = false,
        failed: Boolean = false,
        rateLimited: Boolean = false,
        sessionChange: SosSessionChange = SosSessionChange.None,
        sending: Boolean = false,
        onDial: (String) -> Unit = {},
        onLocate: () -> Unit = {},
        onCopy: () -> Unit = {},
        onSendSignal: () -> Unit = {},
        onBack: () -> Unit = {},
    ) {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides lang) {
                SosContent(
                    services = services(),
                    description = description,
                    onDescriptionChange = {},
                    coordsText = coordsText,
                    locating = locating,
                    locFailed = locFailed,
                    loggedIn = loggedIn,
                    sent = sent,
                    failed = failed,
                    rateLimited = rateLimited,
                    sessionChange = sessionChange,
                    sending = sending,
                    onDial = onDial,
                    onLocate = onLocate,
                    onCopy = onCopy,
                    onSendSignal = onSendSignal,
                    onBack = onBack,
                )
            }
        }
    }

    // Скролл к тексту внутри единственного скроллера (LazyColumn) — для элементов ниже сгиба.
    private fun scrollTo(text: String) {
        composeRule.onNode(hasScrollToNodeAction()).performScrollToNode(hasText(text))
    }


    // ---------------- «Продиктуй оператору»: три честных состояния ----------------
    // Экран ЧП вечно висел на «Обновляю…»: координаты ждали без срока, и если фикса не
    // приходило (в помещении, холодный GPS), надпись не менялась никогда — а рядом при
    // этом стояло «геолокация выключена». Человек в беде ждал того, чего не будет.

    @Test
    fun sos_whileLocating_saysItIsLooking_notThatGeoIsOff() {
        setSos(coordsText = null, locating = true)
        scrollTo("Определяем место…")
        composeRule.onNodeWithText("Определяем место…").assertIsDisplayed()
    }

    @Test
    fun sos_whenLocateFailed_tellsToDictateAddress_andOffersRetry() {
        setSos(coordsText = null, locating = false, locFailed = true)
        scrollTo("Место определить не удалось. Продиктуй адрес словами — оператору этого хватит.")
        composeRule.onNodeWithText("Место определить не удалось. Продиктуй адрес словами — оператору этого хватит.").assertIsDisplayed()
        composeRule.onNodeWithText("Повторить").assertIsDisplayed()
    }

    @Test
    fun sos_whenLocateFailed_bashkir_tellsToDictateAddress() {
        setSos(lang = AppLanguage.Ba, coordsText = null, locating = false, locFailed = true)
        scrollTo("Урынды билдәләп булманы. Адресты һүҙ менән әйт — операторға шул етә.")
        composeRule.onNodeWithText("Урынды билдәләп булманы. Адресты һүҙ менән әйт — операторға шул етә.").assertIsDisplayed()
        composeRule.onNodeWithText("Ҡабатлау").assertIsDisplayed()
    }

    @Test
    fun sos_geoOffAndNoAttempt_keepsTheOldHint() {
        // Ничего не пробовали — старый текст «включи гео» остаётся верным.
        setSos(coordsText = null, locating = false, locFailed = false)
        scrollTo("Геолокация выключена — включи, чтобы продиктовать координаты.")
        composeRule.onNodeWithText("Геолокация выключена — включи, чтобы продиктовать координаты.").assertIsDisplayed()
        composeRule.onNodeWithText("Включить гео").assertIsDisplayed()
    }

    // ---------------- SosContent: заголовок и главная кнопка 112 ----------------

    @Test
    fun sos_russian_showsHeaderAndCall112() {
        setSos(lang = AppLanguage.Ru)
        composeRule.onNodeWithText("Срочный вызов").assertIsDisplayed()
        composeRule.onNodeWithText("Позвонить 112").assertIsDisplayed()
    }

    @Test
    fun sos_bashkir_showsHeaderAndCall112() {
        setSos(lang = AppLanguage.Ba)
        composeRule.onNodeWithText("Ашығыс саҡырыу").assertIsDisplayed()
        composeRule.onNodeWithText("112 — шылтыратыу").assertIsDisplayed()
    }

    @Test
    fun sos_call112Click_firesOnDialWith112() {
        var dialed: String? = null
        setSos(onDial = { dialed = it })
        composeRule.onNodeWithText("Позвонить 112").performClick()
        assertEquals("112", dialed)
    }

    // ---------------- SosContent: прямые вызовы служб (SosDirectCallChip внутри) ----------------

    @Test
    fun sos_showsAllThreeDirectServices() {
        setSos()
        composeRule.onNodeWithText("Полиция").assertIsDisplayed()
        composeRule.onNodeWithText("Пожарные").assertIsDisplayed()
        composeRule.onNodeWithText("Скорая").assertIsDisplayed()
    }

    @Test
    fun sos_directServiceClick_firesOnDialWithItsNumber() {
        var dialed: String? = null
        setSos(onDial = { dialed = it })
        // Тап по «Полиция» → её номер 102.
        composeRule.onNodeWithText("Полиция").performClick()
        assertEquals("102", dialed)
    }

    // ---------------- SosContent: блок координат (есть/нет гео, locating) ----------------

    @Test
    fun sos_noCoords_showsGeoOffHintAndEnableButton() {
        // coordsText == null → подсказка «геолокация выключена» + кнопка «Включить гео».
        setSos(coordsText = null)
        scrollTo("Включить гео")
        composeRule.onNodeWithText("Геолокация выключена — включи, чтобы продиктовать координаты.").assertIsDisplayed()
        composeRule.onNodeWithText("Включить гео").assertIsDisplayed()
    }

    @Test
    fun sos_withCoords_showsCoordsAndRefreshButton() {
        setSos(coordsText = "54.73510, 55.95840")
        scrollTo("Обновить")
        composeRule.onNodeWithText("Координаты: 54.73510, 55.95840").assertIsDisplayed()
        composeRule.onNodeWithText("Обновить").assertIsDisplayed()
    }

    @Test
    fun sos_locating_showsUpdatingLabel() {
        setSos(coordsText = "54.7, 55.9", locating = true)
        scrollTo("Обновляю…")
        composeRule.onNodeWithText("Обновляю…").assertIsDisplayed()
    }

    @Test
    fun sos_locateButtonClick_firesOnLocate() {
        var located = false
        setSos(coordsText = null, onLocate = { located = true })
        scrollTo("Включить гео")
        composeRule.onNodeWithText("Включить гео").performClick()
        assertTrue(located)
    }

    @Test
    fun sos_withDescription_showsCopyButtonAndFiresOnCopy() {
        // Кнопка «Скопировать» появляется только если есть описание или координаты.
        var copied = false
        setSos(description = "ДТП на трассе", onCopy = { copied = true })
        scrollTo("Скопировать")
        composeRule.onNodeWithText("Скопировать").performClick()
        assertTrue(copied)
    }

    @Test
    fun sos_noDescriptionNoCoords_hidesCopyButton() {
        setSos(description = "", coordsText = null)
        // Нет ни описания, ни координат → кнопки копирования нет.
        composeRule.onNodeWithText("Скопировать").assertDoesNotExist()
    }

    // ---------------- SosContent: залогинен / нет ----------------

    @Test
    fun sos_loggedIn_showsSignalDescription() {
        setSos(loggedIn = true)
        // Место, машина и доставка дежурному не гарантируются состоянием этого экрана.
        val expected = "Сигнал будет отправлен в Юлдаш. Близким позвони сам, если можешь."
        scrollTo(expected)
        composeRule.onNodeWithText(expected).assertIsDisplayed()
    }

    @Test
    fun sos_notLoggedIn_showsLoginRequiredHint() {
        setSos(loggedIn = false)
        scrollTo("Для сигнала поддержке нужно войти. Звонок 112 работает без входа.")
        composeRule.onNodeWithText("Для сигнала поддержке нужно войти. Звонок 112 работает без входа.").assertIsDisplayed()
    }

    // ---------------- SosContent: состояния отправки сигнала (sent / failed / rateLimited) ----------------

    @Test
    @Config(application = Application::class)
    fun sos_withoutCoordinates_realPostConfirmsOnlySavedSignalRussian() =
        realSosWithoutCoordinates(AppLanguage.Ru)

    @Test
    @Config(application = Application::class)
    fun sos_withoutCoordinates_realPostConfirmsOnlySavedSignalBashkir() =
        realSosWithoutCoordinates(AppLanguage.Ba)

    @Test
    @Config(application = Application::class)
    fun sos_oldMapCacheWithoutPermission_isNotShownCopiedOrSentRussian() =
        realSosWithoutCoordinates(AppLanguage.Ru, withOldMapCache = true)

    @Test
    @Config(application = Application::class)
    fun sos_oldMapCacheWithoutPermission_isNotShownCopiedOrSentBashkir() =
        realSosWithoutCoordinates(AppLanguage.Ba, withOldMapCache = true)

    private fun realSosWithoutCoordinates(language: AppLanguage, withOldMapCache: Boolean = false) {
        val app = ApplicationProvider.getApplicationContext<Application>()
        val originalLat = LocationPrefs.lastLat
        val originalLng = LocationPrefs.lastLng
        val mounted = mutableStateOf(true)
        val sent = CopyOnWriteArrayList<String>()
        val server = MockWebServer()
        try {
            Shadows.shadowOf(app).denyPermissions(
                Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
            // Карта сохранила другое место раньше. В этом кэше нет времени и разрешения
            // больше нет: SOS не может представлять его как текущее место человека.
            LocationPrefs.lastLat = if (withOldMapCache) 54.7351 else null
            LocationPrefs.lastLng = if (withOldMapCache) 55.9584 else null
            ApiClient.resetForTest()
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (request.method == "POST" && request.path == "/sos") {
                        sent.add(request.body.readUtf8())
                        return MockResponse().setResponseCode(200).setBody("{}")
                    }
                    return MockResponse().setResponseCode(503).setBody("{}")
                }
            }
            server.start()
            ApiClient.testBaseUrl = server.url("/").toString().trimEnd('/')
            ApiClient.testTimeoutMs = 1_000
            ApiClient.init(app)
            ApiClient.saveToken("local-sos-no-coordinates")
            composeRule.setContent {
                if (mounted.value) CompositionLocalProvider(LocalAppLanguage provides language) {
                    SosScreen(onBack = {}, onLoginRequired = {}, bookingId = 42)
                }
            }
            val isBa = language == AppLanguage.Ba
            if (withOldMapCache) {
                scrollTo(if (isBa) "Операторға әйт" else "Продиктуй оператору")
                composeRule.onNodeWithText(
                    (if (isBa) "Координаталар: " else "Координаты: ") + "54.73510, 55.95840",
                ).assertDoesNotExist()
                composeRule.onNodeWithText(if (isBa) "Күсереү" else "Скопировать").assertDoesNotExist()
                composeRule.onNodeWithText(if (isBa) "112 — шылтыратыу" else "Позвонить 112").assertIsEnabled()
            }
            val before = if (isBa)
                "Сигнал Юлдашҡа ебәреләсәк. Мөмкин булһа, яҡындарыңа үҙең шылтырат."
            else "Сигнал будет отправлен в Юлдаш. Близким позвони сам, если можешь."
            scrollTo(before)
            composeRule.onNodeWithText(before).assertIsDisplayed()
            val sendLabel = if (isBa) "Ярҙамға хәбәр итеү" else "Сообщить поддержке"
            val sendAction = hasText(sendLabel) and hasClickAction()
            composeRule.onNode(hasScrollToNodeAction()).performScrollToNode(sendAction)
            composeRule.onNode(sendAction).performClick()
            val success = if (isBa)
                "Сигнал Юлдашта һаҡланды. Яуап көтмә — мөмкин булһа, 112-гә һәм яҡындарыңа үҙең шылтырат."
            else "Сигнал сохранён в Юлдаш. Не жди ответа — если можешь, позвони 112 и близким сам."
            composeRule.waitUntil(10_000) {
                runCatching {
                    scrollTo(success)
                    composeRule.onNodeWithText(success).assertIsDisplayed()
                }.isSuccess
            }
            assertEquals(1, sent.size)
            val body = JSONObject(sent.single())
            assertEquals(42, body.getInt("booking_id"))
            assertFalse(body.has("order_id"))
            assertFalse(body.has("lat"))
            assertFalse(body.has("lng"))
            assertFalse(body.getString("note").contains("Координаты:"))
        } finally {
            composeRule.runOnIdle { mounted.value = false }
            composeRule.waitForIdle()
            ApiClient.logout()
            ApiClient.resetForTest()
            ApiClient.testTimeoutMs = null
            LocationPrefs.lastLat = originalLat
            LocationPrefs.lastLng = originalLng
            server.shutdown()
        }
    }

    @Test
    fun sos_sent_showsSentInfoCard() {
        setSos(sent = true)
        // Текст карточки переписан: было «Уведомление отправлено», стало «Сигнал отправлен»
        // (SosVerifyScreens.kt). Тест ждал старую формулировку — отсюда и провал прокрутки:
        // performScrollToNode искал узел, которого в дереве нет вообще.
        scrollTo("Сигнал отправлен")
        composeRule.onNodeWithText("Сигнал отправлен").assertIsDisplayed()
    }

    @Test
    fun sos_failedNetwork_showsNotSentCard() {
        setSos(failed = true, rateLimited = false)
        scrollTo("Не удалось подтвердить отправку")
        composeRule.onNodeWithText("Не удалось подтвердить отправку").assertIsDisplayed()
        composeRule.onNodeWithText("Проверь связь, повтори сигнал или позвони 112 и близким, если можешь.").assertIsDisplayed()
    }

    @Test
    fun sos_failedRateLimited_showsTooOftenCard() {
        // failed + rateLimited (429) → честный текст «слишком часто», не «нет сети».
        setSos(failed = true, rateLimited = true)
        scrollTo("Слишком часто")
        composeRule.onNodeWithText("Слишком часто").assertIsDisplayed()
        composeRule.onNodeWithText("Сигнал уже отправлялся недавно. Подожди немного и нажми ещё раз.").assertIsDisplayed()
    }

    // Вход сменился ДО запроса: сигнал точно не ушёл — так и говорим (приёмка 23.10.2026, P3).
    private fun sessionChangedBeforeSend(lang: AppLanguage) {
        setSos(lang = lang, failed = true, sessionChange = SosSessionChange.BeforeSend)
        val ba = lang == AppLanguage.Ba
        val title = if (ba) "Аккаунтҡа инеү алмашынды" else "Вход в аккаунт сменился"
        scrollTo(title)
        composeRule.onNodeWithText(title).assertIsDisplayed()
        composeRule.onNodeWithText(if (ba) "Сигнал ебәрелмәне. Экранды яп та SOS-ты яңынан ас. 112-гә инеүһеҙ ҙә шылтыратырға була."
            else "Сигнал не отправлен. Закрой экран и открой SOS снова. Позвонить 112 можно и без входа.").assertIsDisplayed()
    }
    @Test fun sos_sessionChangedBeforeSend_saysNotSentRu() = sessionChangedBeforeSend(AppLanguage.Ru)
    @Test fun sos_sessionChangedBeforeSend_saysNotSentBa() = sessionChangedBeforeSend(AppLanguage.Ba)

    // Вход сменился, пока запрос шёл: сервер мог сигнал уже сохранить — «не отправлен» было бы неправдой.
    private fun sessionChangedAfterSend(lang: AppLanguage) {
        setSos(lang = lang, failed = true, sessionChange = SosSessionChange.AfterSend)
        val ba = lang == AppLanguage.Ba
        val title = if (ba) "Ебәрелеүҙе раҫлап булманы" else "Не удалось подтвердить отправку"
        scrollTo(title)
        composeRule.onNodeWithText(title).assertIsDisplayed()
        composeRule.onNodeWithText(if (ba)
            "Сигнал ебәрелеп ятҡанда аккаунтҡа инеү алмашынды — ул барып етеүе мөмкин. Мөмкин булһа, 112-гә шылтырат һәм SOS-ты яңынан ас."
            else "Вход в аккаунт сменился, пока сигнал отправлялся, — он мог дойти. Если можешь, позвони 112 и открой SOS снова.").assertIsDisplayed()
        composeRule.onAllNodesWithText(if (ba) "Сигнал ебәрелмәне" else "Сигнал не отправлен", substring = true).assertCountEquals(0)
    }
    @Test fun sos_sessionChangedAfterSend_doesNotClaimNotSentRu() = sessionChangedAfterSend(AppLanguage.Ru)
    @Test fun sos_sessionChangedAfterSend_doesNotClaimNotSentBa() = sessionChangedAfterSend(AppLanguage.Ba)

    // Прим.: при sending=true AppButton рисует ТОЛЬКО спиннер (бесконечная анимация) без текста —
    // проверять надпись бессмысленно и опасно (зависание waitForIdle). Состояние «отправляем»
    // покрыто на стороне UiKit-тестов AppButton, здесь не дублируем.

    @Test
    fun sos_signalButtonClick_firesOnSendSignal() {
        var sent = false
        setSos(onSendSignal = { sent = true })
        scrollTo("Сообщить поддержке")
        // Кнопка сигнала (внизу) — жмём именно action-кнопку AppButton.
        composeRule.onAllNodesWithText("Сообщить поддержке").onLast().performClick()
        assertTrue(sent)
    }

    @Test
    fun sos_backClick_firesOnBack() {
        var backed = false
        setSos(onBack = { backed = true })
        scrollTo("Назад")
        composeRule.onNodeWithText("Назад").performClick()
        assertTrue(backed)
    }

    // ================= VerifyDriverContent =================

    // Хелпер для VerifyDriverContent; по умолчанию — новый водитель, ничего не заполнено.
    private fun setVerify(
        lang: AppLanguage = AppLanguage.Ru,
        make: String = "",
        model: String = "",
        carColor: String = "",
        plate: String = "",
        seats: String = "4",
        licenseUrl: String? = null,
        carPhotoUrl: String? = null,
        uploadingLicense: Boolean = false,
        uploadingCar: Boolean = false,
        docsStatus: String = "none",
        verified: Boolean = false,
        submitting: Boolean = false,
        submitError: Boolean = false,
        statusKnown: Boolean = true,
        autocheckResult: String = "",
        autocheckData: String = "",
        canSubmit: Boolean = false,
        onMakeChange: (String) -> Unit = {},
        onPickLicense: () -> Unit = {},
        onPickCar: () -> Unit = {},
        onSubmit: () -> Unit = {},
        onSelectTab: (HomeTab) -> Unit = {},
    ) {
        composeRule.setContent {
            CompositionLocalProvider(LocalAppLanguage provides lang) {
                VerifyDriverContent(
                    make = make, onMakeChange = onMakeChange,
                    model = model, onModelChange = {},
                    carColor = carColor, onColorChange = {},
                    plate = plate, onPlateChange = {},
                    seats = seats, onSeatsChange = {},
                    licenseUrl = licenseUrl,
                    carPhotoUrl = carPhotoUrl,
                    uploadingLicense = uploadingLicense,
                    uploadingCar = uploadingCar,
                    docsStatus = docsStatus,
                    verified = verified,
                    submitting = submitting,
                    submitError = submitError,
                    statusKnown = statusKnown,
                    autocheckResult = autocheckResult,
                    autocheckData = autocheckData,
                    canSubmit = canSubmit,
                    onPickLicense = onPickLicense,
                    onPickCar = onPickCar,
                    onSubmit = onSubmit,
                    onSelectTab = onSelectTab,
                )
            }
        }
    }

    @Test
    fun verifyDriver_initialLoadingDoesNotExposeForm() {
        setVerify(statusKnown = false)
        composeRule.onNodeWithText("Проверка не пройдена").assertDoesNotExist()
        composeRule.onNodeWithText("Данные автомобиля").assertDoesNotExist()
    }

    // ---------------- VerifyDriverContent: заголовок + статус-баннеры (4 ветки) ----------------

    @Test
    fun verify_russian_showsTitle() {
        setVerify(lang = AppLanguage.Ru)
        composeRule.onNodeWithText("Проверка водителя").assertIsDisplayed()
    }

    @Test
    fun verify_bashkir_showsTitle() {
        setVerify(lang = AppLanguage.Ba)
        composeRule.onNodeWithText("Йөрөтөүсене тикшереү").assertIsDisplayed()
    }

    @Test
    fun verify_none_showsNotVerifiedBanner() {
        setVerify(docsStatus = "none", verified = false)
        composeRule.onNodeWithText("Проверка не пройдена").assertIsDisplayed()
    }

    @Test
    fun verify_pending_showsUnderReviewBanner() {
        setVerify(docsStatus = "pending")
        composeRule.onNodeWithText("На проверке").assertIsDisplayed()
    }

    @Test
    fun verify_rejected_showsRejectedBanner() {
        setVerify(docsStatus = "rejected")
        composeRule.onNodeWithText("Отклонено").assertIsDisplayed()
    }

    @Test
    fun verify_verified_showsApprovedBanner() {
        setVerify(verified = true, docsStatus = "verified")
        composeRule.onNodeWithText("Профиль подтверждён").assertIsDisplayed()
    }

    @Test
    fun verify_russianShowsPendingDocumentsWhileProfileBadgeRemains() {
        setVerify(verified = true, docsStatus = "pending")
        composeRule.onNodeWithText("На проверке").assertIsDisplayed()
        composeRule.onNodeWithText("Профиль подтверждён").assertDoesNotExist()
    }

    @Test
    fun verify_bashkirShowsPendingDocumentsWhileProfileBadgeRemains() {
        setVerify(lang = AppLanguage.Ba, verified = true, docsStatus = "pending")
        composeRule.onNodeWithText("Тикшереүҙә").assertIsDisplayed()
        composeRule.onNodeWithText("Профиль раҫланды").assertDoesNotExist()
    }

    // ---------------- VerifyDriverContent: форма и её колбэки ----------------

    @Test
    fun verify_showsCarDataFields() {
        setVerify()
        composeRule.onNodeWithText("Данные автомобиля").assertIsDisplayed()
        composeRule.onNodeWithText("Марка").assertIsDisplayed()
        composeRule.onNodeWithText("Модель").assertIsDisplayed()
    }

    @Test
    fun verify_makeField_showsPrefilledValue() {
        // Значение приходит примитивом (обёртка заполнила из getDriverStatus) — Content его рисует.
        setVerify(make = "Lada")
        composeRule.onNodeWithText("Lada").assertIsDisplayed()
    }

    // ---------------- VerifyDriverContent: загрузка фото → колбэки пикеров ----------------

    @Test
    fun verify_uploadTilesVisibleAndPickLicenseFires() {
        var pickedLicense = false
        setVerify(onPickLicense = { pickedLicense = true })
        scrollTo("Фото водительских прав")
        composeRule.onNodeWithText("Фото водительских прав").performClick()
        assertTrue(pickedLicense)
    }

    @Test
    fun verify_pickCarFires() {
        var pickedCar = false
        setVerify(onPickCar = { pickedCar = true })
        scrollTo("Фото автомобиля")
        composeRule.onNodeWithText("Фото автомобиля").performClick()
        assertTrue(pickedCar)
    }

    // ---------------- VerifyDriverContent: кнопка отправки (disabled / enabled / submitting) ----------------

    @Test
    fun verify_cannotSubmit_buttonDisabledAndNoCallback() {
        // canSubmit=false (нет фото) → кнопка неактивна, клик не вызывает onSubmit.
        var submitted = false
        setVerify(canSubmit = false, onSubmit = { submitted = true })
        scrollTo("Отправить на проверку")
        composeRule.onNodeWithText("Отправить на проверку").assertIsNotEnabled()
        composeRule.onNodeWithText("Отправить на проверку").performClick()
        assertFalse(submitted)
    }

    @Test
    fun verify_canSubmit_buttonEnabledAndFiresOnSubmit() {
        var submitted = false
        setVerify(
            licenseUrl = "https://x/l.jpg",
            carPhotoUrl = "https://x/c.jpg",
            canSubmit = true,
            onSubmit = { submitted = true },
        )
        scrollTo("Отправить на проверку")
        composeRule.onNodeWithText("Отправить на проверку").assertIsEnabled()
        composeRule.onNodeWithText("Отправить на проверку").performClick()
        assertTrue(submitted)
    }

    @Test
    fun verify_submitting_showsSendingLabel() {
        setVerify(submitting = true, canSubmit = false)
        scrollTo("Отправка…")
        composeRule.onNodeWithText("Отправка…").assertIsDisplayed()
    }

    // ---------------- VerifyDriverContent: инлайн-ошибка отправки ----------------

    @Test
    fun verify_submitError_showsErrorBanner() {
        setVerify(submitError = true)
        composeRule.onNodeWithText("Не отправилось").assertIsDisplayed()
    }

    /**
     * Статус водителя не загрузился → на экране остаётся строка с объяснением и кнопкой
     * «Повторить». Раньше единственным сигналом был Toast: он исчезал через пару секунд,
     * а повторить предлагалось «переоткрытием экрана».
     */
    @Test
    fun verifyDriver_showsRetryWhenStatusFailed() {
        var retried = false
        composeRule.setContent {
            VerifyDriverContent(
                make = "", onMakeChange = {},
                model = "", onModelChange = {},
                carColor = "", onColorChange = {},
                plate = "", onPlateChange = {},
                seats = "", onSeatsChange = {},
                licenseUrl = null,
                carPhotoUrl = null,
                uploadingLicense = false,
                uploadingCar = false,
                docsStatus = "none",
                verified = false,
                submitting = false,
                submitError = false,
                statusFailed = true,
                onRetryStatus = { retried = true },
                autocheckResult = "",
                autocheckData = "",
                canSubmit = false,
                onPickLicense = {},
                onPickCar = {},
                onSubmit = {},
                onSelectTab = {},
            )
        }
        composeRule.onNodeWithText("Данные автомобиля").assertDoesNotExist()
        composeRule.onNodeWithText("Не удалось загрузить твой статус. Проверь связь.").assertExists()
        composeRule.onNodeWithText("Повторить").performClick()
        assertTrue(retried)
    }
}
