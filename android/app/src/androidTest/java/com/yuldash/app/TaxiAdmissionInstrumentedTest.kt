package com.yuldash.app

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Bundle
import android.os.SystemClock
import androidx.activity.ComponentActivity
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yuldash.app.ui.theme.YuldashTheme
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class TaxiAdmissionInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    @Test fun russianLight() = verify(AppLanguage.Ru, false)
    @Test fun russianDark() = verify(AppLanguage.Ru, true)
    @Test fun bashkirLight() = verify(AppLanguage.Ba, false)
    @Test fun bashkirDark() = verify(AppLanguage.Ba, true)

    private fun verify(language: AppLanguage, dark: Boolean) {
        val stage = mutableStateOf("error")
        val verified = mutableStateOf(false)
        val russian = language == AppLanguage.Ru
        compose.setContent {
            YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) {
                    VerifyDriverContent(
                        make = "", onMakeChange = {}, model = "", onModelChange = {},
                        carColor = "", onColorChange = {}, plate = "", onPlateChange = {},
                        seats = "4", onSeatsChange = {}, licenseUrl = null, carPhotoUrl = null,
                        uploadingLicense = false, uploadingCar = false, submitting = false,
                        docsStatus = stage.value, verified = verified.value,
                        submitError = false, statusFailed = stage.value == "error",
                        statusKnown = stage.value != "error", onRetryStatus = { stage.value = "pending" },
                        autocheckResult = "", autocheckData = "", canSubmit = false,
                        onPickLicense = {}, onPickCar = {}, onSubmit = {}, onSelectTab = {},
                    )
                }
            }
        }
        compose.onNodeWithText("Марка").assertDoesNotExist()
        compose.onNodeWithText(if (russian) "Повторить" else "Ҡабатлау").performClick()
        compose.onNodeWithText(if (russian) "На проверке" else "Тикшереүҙә").assertIsDisplayed()
        compose.runOnIdle { stage.value = "rejected" }
        compose.onNodeWithText(if (russian) "Отклонено" else "Кире ҡағылды").assertIsDisplayed()
        val badgeText = if (russian) "Профиль подтверждён" else "Профиль раҫланды"
        compose.runOnIdle {
            verified.value = true
            stage.value = "verified"
        }
        compose.onNodeWithText(badgeText).assertIsDisplayed()
        compose.runOnIdle { stage.value = "pending" }
        compose.onNodeWithText(if (russian) "На проверке" else "Тикшереүҙә").assertIsDisplayed()
        compose.onNodeWithText(badgeText).assertDoesNotExist()
    }

    @Test fun largePhotoEncodingFromMain() {
        val inst = InstrumentationRegistry.getInstrumentation()
        val context = inst.targetContext
        val file = File.createTempFile("taxi-doc", ".jpg", context.cacheDir)
        try {
            val image = Bitmap.createBitmap(4000, 3000, Bitmap.Config.RGB_565)
            try {
                file.outputStream().use { check(image.compress(Bitmap.CompressFormat.JPEG, 94, it)) }
            } finally {
                image.recycle()
            }
            for ((size, quality) in listOf(1024 to 88, 1600 to 92)) {
                val started = SystemClock.elapsedRealtime()
                val bytes = runBlocking {
                    withContext(Dispatchers.Main) {
                        checkNotNull(encodeDriverDocument(context, Uri.fromFile(file), size, quality))
                    }
                }
                val time = SystemClock.elapsedRealtime() - started
                val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
                assertTrue(bounds.outWidth in 1..size && bounds.outHeight in 1..size)
                inst.sendStatus(0, Bundle().apply {
                    putString("document_jpeg", "4000x3000 -> ${bounds.outWidth}x${bounds.outHeight}, ${bytes.size} bytes, ${time} ms")
                })
            }
        } finally {
            check(file.delete())
        }
    }
}
