package com.yuldash.app

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.ChildRestraintCount
import com.yuldash.app.data.RequestChildRestraintEdit
import kotlinx.coroutines.launch

@Composable
internal fun EditRequestDialog(
    request: LocalRequest,
    onDismiss: () -> Unit,
    onSave: suspend (String, String, Int, String, RequestChildRestraintEdit?) -> Result<Unit>,
) {
    var from by remember { mutableStateOf(request.route.substringBefore(" → ").trim()) }
    var to by remember { mutableStateOf(request.route.substringAfter(" → ").trim()) }
    var price by remember { mutableStateOf(if (request.price > 0) request.price.toString() else "") }
    var comment by remember { mutableStateOf(request.trustedContact ?: "") }
    val owner = remember { ApiClient.queueSessionGeneration() }
    val scope = rememberCoroutineScope()
    val restraintCapability = if (request.canRequestChildRestraint) rememberRequestRestraintCapability(owner) else null
    val childRestraintAvailable = restraintCapability?.state == RequestRestraintState.Enabled
    var childSeat by remember(request.serverId) { mutableStateOf(request.childSeat) }
    var count by remember(request.serverId) {
        mutableStateOf(request.childRestraintRequest ?: ChildRestraintCount.Empty)
    }
    var saving by remember { mutableStateOf(false) }
    var failure by remember { mutableStateOf<Throwable?>(null) }
    val valid = from.isNotBlank() && to.isNotBlank() &&
        (!childRestraintAvailable || !childSeat || count.validForRequest(request.seats))
    AlertDialog(
        onDismissRequest = { if (!saving) onDismiss() },
        containerColor = CanonSurface,
        title = { Text(appText("Редактировать заявку", "Заявканы үҙгәртеү"), color = CanonText, fontWeight = FontWeight.Bold) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(CanonSpace.sm)) {
                OutlinedTextField(
                    value = from, onValueChange = { from = it }, singleLine = true, enabled = !saving,
                    label = { Text(appText("Откуда", "Ҡайҙан")) }, modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = to, onValueChange = { to = it }, singleLine = true, enabled = !saving,
                    label = { Text(appText("Куда", "Ҡайҙа")) }, modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = price, onValueChange = { s -> price = s.filter { it.isDigit() }.take(6) }, singleLine = true, enabled = !saving,
                    label = { Text(appText("Цена, ₽ (необязательно)", "Хаҡ, ₽ (мотлаҡ түгел)")) },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = comment, onValueChange = { comment = it.take(300) }, enabled = !saving,
                    label = { Text(appText("Комментарий", "Аңлатма")) }, modifier = Modifier.fillMaxWidth(),
                )
                restraintCapability?.let { capability ->
                    if (request.childSeat && request.childRestraintRequest == null) {
                        Text(legacyRequestChildRestraintText(), style = CanonCaption, color = CanonMuted)
                    }
                    if (childRestraintAvailable) RequestChildRestraintFields(
                        childSeat, count, request.seats, !saving, { childSeat = it }, { count = it },
                    ) else RequestRestraintStatus(capability)
                }
                failure?.let {
                    Text(serverSaid(it, appText("Не удалось сохранить заявку. Попробуй ещё раз.",
                        "Заявканы һаҡлап булманы. Тағы бер тапҡыр ҡара.")), style = CanonCaption, color = CanonRed)
                }
            }
        },
        confirmButton = {
            TextButton(
                onClick = {
                    if (!valid || saving || !ApiClient.isCurrentSession(owner)) return@TextButton
                    val requested = count.takeIf { childSeat }
                    val restraint = if (childRestraintAvailable && (childSeat != request.childSeat || requested != request.childRestraintRequest))
                        RequestChildRestraintEdit(requested) else null
                    saving = true
                    failure = null
                    scope.launch {
                        val result = onSave(from.trim(), to.trim(), price.toIntOrNull() ?: 0, comment.trim(), restraint)
                        if (!ApiClient.isCurrentSession(owner)) return@launch
                        saving = false
                        result.onSuccess { onDismiss() }.onFailure { failure = it }
                    }
                },
                enabled = !saving && valid,
            ) { Text(appText("Сохранить", "Һаҡлау"), color = CanonGreen2, fontWeight = FontWeight.Bold) }
        },
        dismissButton = { TextButton(enabled = !saving, onClick = onDismiss) { Text(appText("Отмена", "Кире алыу"), color = CanonMuted) } },
    )
}
