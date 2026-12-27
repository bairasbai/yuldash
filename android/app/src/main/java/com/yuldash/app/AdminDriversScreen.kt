package com.yuldash.app

import android.widget.Toast
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Woman
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ApiException
import kotlinx.coroutines.launch

/**
 * Админ: модерация водителей — умная обёртка. Держит стейт, грузит список, ходит в ApiClient/Toast.
 * Весь рендер вынесен в чистый [AdminDriversContent] → его покрывают Robolectric-тесты на JVM.
 */
@Composable
internal fun AdminDriversScreen(onBack: () -> Unit) {
    // Права и фото машины водителя — чужие документы (волна 30).
    SecureWindow()
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    var list by remember { mutableStateOf<List<com.yuldash.app.data.PendingDriverDto>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var deciding by remember { mutableStateOf(false) }
    var reviewChanged by remember { mutableStateOf(false) }
    val token = remember { ApiClient.currentToken() ?: "" }
    val approvedMsg = appText("Водитель одобрен", "Йөрөтөүсе раҫланды")
    val rejectedMsg = appText("Отклонено", "Кире ҡағылды")
    val actionErrMsg = appText("Не получилось. Проверь сеть и повтори.", "Булманы. Сетте тикшереп ҡабатла.")
    val loadErr = appText("Не удалось загрузить. Проверь интернет.", "Йөкләп булманы. Интернетты тикшер.")
    // error отделяет «сеть упала» от «список пуст» — иначе админ решит, что заявок на проверку нет.
    fun reload() {
        loading = true; error = null
        screenTrace { "экран Водители: reload() позвали (поток ${Thread.currentThread().name})" }
        scope.launch {
            screenTrace { "экран Водители: корутина стартовала (поток ${Thread.currentThread().name})" }
            val r = ApiClient.getPendingDrivers()
            screenTrace { "экран Водители: результат вернулся, успех=${r.isSuccess} (поток ${Thread.currentThread().name})" }
            r.onSuccess { list = it }.onFailure { error = loadErr }
            loading = false
            screenTrace { "экран Водители: стейт записан, loading=false (поток ${Thread.currentThread().name})" }
        }
    }
    fun moderate(driver: com.yuldash.app.data.PendingDriverDto, approve: Boolean, genderVerified: Boolean?) {
        val reviewVersion = driver.reviewVersion ?: return
        if (deciding || loading || driver !in list) return
        deciding = true
        reviewChanged = false
        scope.launch {
            try {
                ApiClient.moderateDriver(driver.userId, approve, reviewVersion, genderVerified)
                    .onSuccess {
                        Toast.makeText(ctx, if (approve) approvedMsg else rejectedMsg, Toast.LENGTH_SHORT).show()
                        reload()
                    }
                    .onFailure {
                        if ((it as? ApiException)?.status == 409) {
                            reviewChanged = true
                            reload()
                        } else {
                            Toast.makeText(ctx, serverSaid(it, actionErrMsg), Toast.LENGTH_LONG).show()
                        }
                    }
            } finally {
                deciding = false
            }
        }
    }
    LaunchedEffect(Unit) { reload() }
    Scaffold(containerColor = CanonBg, topBar = { ScreenTopBar(appText("Модерация водителей", "Йөрөтөүселәрҙе модерациялау"), onBack) }) { padding ->
        AdminDriversContent(
            loading = loading,
            error = error,
            drivers = list,
            token = token,
            onRetry = { if (!loading && !deciding) reload() },
            onApprove = { driver, genderOk -> moderate(driver, true, genderOk) },
            onReject = { driver -> moderate(driver, false, null) },
            modifier = Modifier.padding(padding),
            deciding = deciding,
            reviewChanged = reviewChanged,
        )
    }
}

/**
 * Чистый рендер экрана модерации водителей: все состояния (загрузка / ошибка+повтор / пусто / список).
 * Данные и колбэки приходят параметрами → без сети/стейта/эффектов → тестируется на JVM (Robolectric).
 */
@Composable
internal fun AdminDriversContent(
    loading: Boolean,
    error: String?,
    drivers: List<com.yuldash.app.data.PendingDriverDto>,
    token: String,
    onRetry: () -> Unit,
    // Второй параметр — подтверждение пола: true/false, если водитель его заявил, иначе null
    // («не трогать»). Так одобрение документов и подтверждение пола едут одним запросом.
    onApprove: (com.yuldash.app.data.PendingDriverDto, Boolean?) -> Unit,
    onReject: (com.yuldash.app.data.PendingDriverDto) -> Unit,
    modifier: Modifier = Modifier,
    deciding: Boolean = false,
    reviewChanged: Boolean = false,
) {
    LazyColumn(modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(12.dp), contentPadding = PaddingValues(vertical = 16.dp)) {
        item { Text(appText("Проверь права и фото авто. Одобри или отклони.", "Права һәм авто фотоһын тикшер. Раҫла йәки кире ҡаҡ."), color = CanonMuted, fontSize = 14.sp, lineHeight = 20.sp) }
        if (reviewChanged) {
            item {
                Text(
                    appText(
                        "Заявка изменилась или её уже проверили. Сверь документы в обновлённой очереди.",
                        "Заявка үҙгәргән йәки уны тикшергәндәр инде. Яңыртылған сиратта документтарҙы сағыштыр.",
                    ),
                    color = CanonWarn,
                    style = CanonCaption,
                )
            }
        }
        if (loading) {
            item { Text(appText("Загрузка…", "Йөкләнә…"), color = CanonMuted) }
        } else if (error != null) {
            item { ListedError(error) { onRetry() } }
        } else if (drivers.isEmpty()) {
            item { ListedEmpty(appText("Нет заявок на проверку", "Тикшереүгә заявка юҡ"), appText("Здесь появятся водители, отправившие документы.", "Бында документ ебәргән йөрөтөүселәр күренер")) }
        } else {
            items(drivers.size, key = { drivers[it].userId }) { i ->
                val d = drivers[i]
                Surface(color = CanonSurface, shape = CanonItemShape, border = BorderStroke(1.dp, CanonBorder)) {
                    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(d.name, color = CanonText, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                        Text((d.car.ifBlank { "—" }) + " · " + d.phone, color = CanonMuted, fontSize = 14.sp)
                        AutoCheckRow(d.autocheckResult, d.autocheckData)
                        Text(appText("Водительское удостоверение", "Йөрөтөүсе таныҡлығы"), color = CanonMuted, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                        DocImage(d.licenseUrl, token)
                        Text(appText("Фото автомобиля", "Автомобиль фотоһы"), color = CanonMuted, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                        DocImage(d.carPhotoUrl, token)
                        // Пол подтверждает модератор по фото прав, которые уже перед глазами.
                        // Пока не подтверждён — бейдж «женщина за рулём» не показывается и женские
                        // заказы такси такому водителю не приходят. Самодекларации недостаточно:
                        // иначе фильтр, который женщина включает ради безопасности, ничего не значит.
                        val canDecide = d.reviewVersion != null && !deciding
                        var confirmGender by remember(d.userId, d.reviewVersion) { mutableStateOf(d.genderVerified) }
                        if (d.genderClaimed.isNotBlank()) {
                            SettingSwitchRow(
                                Icons.Default.Woman,
                                if (d.genderClaimed == "female") appText("Это женщина — подтверждаю", "Был ҡатын-ҡыҙ — раҫлайым")
                                else appText("Это мужчина — подтверждаю", "Был ир-ат — раҫлайым"),
                                appText("Сверь с фото прав. Без подтверждения бейдж и женские заказы не работают.",
                                    "Права фотоһы менән сағыштыр. Раҫлауһыҙ билдә лә, ҡатын-ҡыҙ заказы ла эшләмәй."),
                                confirmGender,
                                enabled = canDecide,
                            ) { confirmGender = it }
                        }
                        if (d.reviewVersion == null) {
                            Text(
                                appText(
                                    "Версия заявки недоступна. Обнови очередь перед решением.",
                                    "Заявка версияһы күренмәй. Ҡарар ҡабул итер алдынан сиратты яңырт.",
                                ),
                                color = CanonWarn,
                                style = CanonCaption,
                            )
                            TextButton(onClick = onRetry, enabled = !deciding) {
                                Text(appText("Обновить очередь", "Сиратты яңыртыу"))
                            }
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Button(onClick = { onApprove(d, if (d.genderClaimed.isNotBlank()) confirmGender else null) }, enabled = canDecide, modifier = Modifier.weight(1f), shape = RoundedCornerShape(14.dp), colors = ButtonDefaults.buttonColors(containerColor = CanonGreen2)) { Text(appText("Одобрить", "Раҫлау"), fontWeight = FontWeight.Bold) }
                            OutlinedButton(onClick = { onReject(d) }, enabled = canDecide, modifier = Modifier.weight(1f), shape = RoundedCornerShape(14.dp)) { Text(appText("Отклонить", "Кире ҡағыу"), color = if (canDecide) CanonRed else Color.Unspecified, fontWeight = FontWeight.Bold) }
                        }
                    }
                }
            }
        }
    }
}

/** Бейдж авто-проверки прав (OCR) в карточке модерации: вердикт + распознанные данные. */
@Composable
internal fun AutoCheckRow(result: String, dataJson: String) {
    if (result.isBlank()) return
    val parsed = remember(dataJson) {
        try { org.json.JSONObject(dataJson) } catch (e: Exception) { org.json.JSONObject() }
    }
    val num = parsed.optString("license_number")
    val expiry = parsed.optString("expiry")
    val (label, color) = when (result) {
        "pass" -> appText("🤖 Авто: похоже на действительные права", "🤖 Авто: ысын права кеүек") to CanonGreen2
        "reject" -> appText("🤖 Авто: фото не распознано", "🤖 Авто: фото танылманы") to CanonRed
        "error" -> appText("🤖 Авто: проверка недоступна", "🤖 Авто: тикшереп булманы") to CanonMuted
        else -> appText("🤖 Авто: нужна ручная проверка", "🤖 Авто: ҡул менән тикшерергә") to CanonMuted
    }
    val numLabel = appText("№ прав ", "права № ")
    val expLabel = appText("срок до ", "ваҡыты ")
    Surface(color = color.copy(alpha = 0.10f), shape = RoundedCornerShape(8.dp)) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(label, color = color, fontWeight = FontWeight.Bold, fontSize = 14.sp)
            if (num.isNotBlank() || expiry.isNotBlank()) {
                val recog = buildString {
                    if (num.isNotBlank()) append(numLabel).append(num)
                    if (num.isNotBlank() && expiry.isNotBlank()) append("  ·  ")
                    if (expiry.isNotBlank()) append(expLabel).append(expiry)
                }
                Text(recog, color = CanonMuted, fontSize = 12.sp)
            }
        }
    }
}

@Composable
private fun DocImage(url: String, token: String) {
    val ctx = LocalContext.current
    if (url.isBlank()) {
        Text(appText("нет файла", "файл юҡ"), color = CanonMuted, fontSize = 12.sp)
        return
    }
    coil.compose.AsyncImage(
        model = authedImageRequest(ctx, url, token),
        contentDescription = null,
        modifier = Modifier.fillMaxWidth().height(180.dp).clip(RoundedCornerShape(14.dp)),
        contentScale = ContentScale.Crop,
    )
}
