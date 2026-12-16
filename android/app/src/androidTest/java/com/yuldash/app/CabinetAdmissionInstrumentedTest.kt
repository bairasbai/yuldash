package com.yuldash.app

import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasScrollToNodeAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.ApiException
import com.yuldash.app.ui.theme.YuldashTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class CabinetAdmissionInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()
    private fun approvedApplication() = com.yuldash.app.data.TaxiApplicationDto(
        id = 1, status = "approved", inn = "", permitNumber = "", permitPhotoUrl = "", osagoUrl = "",
        selfieUrl = "", criminalRecordUrl = "", birthDate = "", licenseSinceYear = 2010,
        comment = "", createdAt = "", reviewedAt = null,
    )

    @Test fun russianLight() = verify(AppLanguage.Ru, false)
    @Test fun russianDark() = verify(AppLanguage.Ru, true)
    @Test fun bashkirLight() = verify(AppLanguage.Ba, false)
    @Test fun bashkirDark() = verify(AppLanguage.Ba, true)

    private fun visible(text: String) {
        compose.onAllNodes(hasScrollToNodeAction()).onFirst().performScrollToNode(hasText(text))
        compose.onNodeWithText(text).assertIsDisplayed()
    }

    private fun verify(language: AppLanguage, dark: Boolean) {
        val admission = CabinetAdmission()
        val online = mutableStateOf(true)
        val ru = language == AppLanguage.Ru
        val line = if (ru) "Я на линии" else "Мин эштә"
        val retry = if (ru) "Повторить" else "Ҡабатлау"
        val leave = if (ru) "Уйти с линии" else "Линиянан төшөү"
        val ticket = admission.begin()
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    DriverCabinetContent(
                        online = online.value, driverRides = emptyList(), driverBookings = emptyList(),
                        ratingText = "—", onToggleOnline = { online.value = it },
                        onRate = { _, _, done -> done(true) },
                        onCreateRide = {}, onVerifyDriver = {}, onBoost = {}, onRequestsFeed = {},
                        taxiApplication = admission.application, taxiAppLoaded = admission.loaded,
                        taxiDriverVerified = admission.driverVerified,
                        taxiLoadFailed = admission.failed, taxiOn = true,
                        onRetryAdmission = {
                            admission.finish(admission.begin(), Result.success(approvedApplication()), true, true)
                        },
                    )
                }
            }
        }
        visible(if (ru) "Проверяем допуск к линии" else "Линияға сығыу рөхсәтен тикшерәбеҙ")
        compose.onNodeWithText(line).assertDoesNotExist()
        compose.runOnIdle { admission.finish(ticket, Result.failure(ApiException(503, "offline")), true, true) }
        visible(if (ru) "Не получилось проверить допуск" else "Рөхсәтте тикшереп булманы")
        compose.onNodeWithText(line).assertDoesNotExist()
        visible(leave)
        compose.onNodeWithText(leave).performClick()
        compose.runOnIdle { check(!online.value) }
        visible(retry)
        compose.onNodeWithText(retry).performClick()
        visible(line)
        compose.onNodeWithText(retry).assertDoesNotExist()
    }
}
