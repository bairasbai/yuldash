package com.yuldash.app

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Phone
import androidx.compose.material.icons.filled.PhoneLocked
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * SMS-форма входа видна, когда этот способ разрешён сервером. Чистый рендер на
 * колбэках — вынесен из [LoginFormContent] в `ColumnScope`-extension, чтобы элементы раскладывались
 * в тот же родительский Column (тот же `spacedBy(16.dp)`, вёрстка 1:1). `internal` → тестируется на
 * JVM (Robolectric) НАПРЯМУЮ, минуя build-флаг, который в unit-сборке всегда false. Логика 1:1 с прежним
 * инлайн-блоком: разделитель, тумблер SMS-формы, поля телефона/имени/кода по [step], ошибка, primary-кнопка
 * (disabled при [loading] — гард двойного тапа; пустое поле ловит колбэк [onSmsPrimary]).
 */
@Composable
internal fun ColumnScope.LoginSmsSection(
    currentLanguage: AppLanguage,
    step: Int,
    phone: String,
    code: String,
    name: String,
    loading: Boolean,
    error: String?,
    showPhone: Boolean,
    onPhoneChange: (String) -> Unit,
    onCodeChange: (String) -> Unit,
    onNameChange: (String) -> Unit,
    onToggleSmsForm: () -> Unit,
    onChangePhone: () -> Unit,
    onSmsPrimary: () -> Unit,
    showDivider: Boolean = true,
) {
    if (showDivider) LoginDivider(currentLanguage)
    OutlinedButton(
        onClick = onToggleSmsForm,
        enabled = !loading,
        modifier = Modifier.fillMaxWidth().heightIn(min = 64.dp),
        shape = CanonItemShape,
        border = BorderStroke(1.dp, CanonGreen2),
        colors = ButtonDefaults.outlinedButtonColors(contentColor = CanonGreen2)
    ) {
        Icon(Icons.Default.Phone, contentDescription = null, tint = CanonGreen2, modifier = Modifier.size(24.dp))
        Spacer(Modifier.width(16.dp))
        Text(appTextFor(currentLanguage, "Войти по номеру телефона", "Телефон номеры аша инеү"), color = CanonGreen2, fontSize = LoginBody, lineHeight = 23.sp, fontWeight = FontWeight.Bold)
    }
    if (showPhone) {
        Text(
            text = if (step == 0) appTextFor(currentLanguage, "Номер будет скрыт до подтверждения брони.", "Телефон номеры бронь раҫланғанға тиклем йәшерелә.")
            else appTextFor(currentLanguage, "Код отправлен на $phone", "Код $phone номерыңа ебәрелде"),
            color = CanonMuted,
            fontSize = LoginBody,
            lineHeight = 23.sp
        )
        if (step == 0) {
            OutlinedTextField(
                value = phone,
                onValueChange = onPhoneChange,
                enabled = !loading,
                placeholder = { Text(appTextFor(currentLanguage, "Номер телефона", "Телефон номеры"), fontSize = LoginBody) },
                leadingIcon = {
                    Icon(Icons.Default.PhoneLocked, contentDescription = null, tint = CanonMuted)
                },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                textStyle = TextStyle(fontSize = LoginBody, color = CanonText),
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(min = 64.dp),
                singleLine = true,
                shape = CanonItemShape
            )
        } else {
            OutlinedTextField(
                value = name,
                onValueChange = onNameChange,
                placeholder = { Text(appTextFor(currentLanguage, "Твоё имя (необязательно)", "Исемең (мотлаҡ түгел)"), fontSize = LoginBody) },
                leadingIcon = { Icon(Icons.Default.Person, contentDescription = null, tint = CanonMuted) },
                textStyle = TextStyle(fontSize = LoginBody, color = CanonText),
                modifier = Modifier.fillMaxWidth().heightIn(min = 64.dp),
                singleLine = true,
                shape = CanonItemShape
            )
            OutlinedTextField(
                value = code,
                onValueChange = onCodeChange,
                placeholder = { Text(appTextFor(currentLanguage, "Код из SMS", "SMS коды"), fontSize = LoginBody) },
                leadingIcon = {
                    Icon(Icons.Default.Lock, contentDescription = null, tint = CanonMuted)
                },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
                textStyle = TextStyle(fontSize = LoginTitle, fontWeight = FontWeight.Bold, letterSpacing = 6.sp, color = CanonText),
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(min = 72.dp),
                singleLine = true,
                shape = CanonItemShape
            )
            TextButton(
                onClick = onChangePhone,
                enabled = !loading,
                modifier = Modifier.heightIn(min = 48.dp),
            ) {
                Text(appTextFor(currentLanguage, "Изменить номер", "Номерҙы үҙгәртеү"), color = CanonGreen2, fontSize = LoginBody)
            }
        }
        // Та же карточка ошибки, что и в Telegram-потоке: текст + «что делать» + «Повторить».
        LoginErrorBanner(
            currentLanguage = currentLanguage,
            text = error,
            onRetry = onSmsPrimary,
        )
        Button(
            onClick = onSmsPrimary,
            enabled = !loading,   // гард двойного тапа; пустое поле ловит колбэк (показывает ошибку) — поведение 1:1
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 64.dp)
                .testTag(TAG_LOGIN_SMS_PRIMARY_BTN),
            shape = CanonItemShape,
            colors = ButtonDefaults.buttonColors(containerColor = CanonGreen2)
        ) {
            if (loading) {
                CircularProgressIndicator(modifier = Modifier.size(24.dp), color = Color.White, strokeWidth = 2.dp)
            } else {
                Text(
                    text = if (step == 0) appTextFor(currentLanguage, "Получить код", "Код алыу") else appTextFor(currentLanguage, "Войти", "Инеү"),
                    fontWeight = FontWeight.Bold,
                    fontSize = LoginBody
                )
            }
        }
        LoginLoadingHint(
            visible = loading,
            text = if (step == 0) appTextFor(currentLanguage, "Отправляем код…", "Код ебәрәбеҙ…")
            else appTextFor(currentLanguage, "Проверяем код…", "Кодты тикшерәбеҙ…"),
        )
    }   // конец if (showPhone)
}
