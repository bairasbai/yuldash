package com.yuldash.app

import android.content.Context
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import com.yuldash.app.data.ApiClient
import com.yuldash.app.data.TaxiApplicationDto

@Composable
internal fun TaxiOsagoPhotoAction(busy: Boolean, uploading: Boolean, owner: Long, onPicked: (Uri) -> Unit) {
    var pickerOwner by rememberSaveable { mutableStateOf<Long?>(null) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        val pickedFor = pickerOwner
        pickerOwner = null
        if (uri != null && pickedFor == owner && ApiClient.isCurrentSession(owner)) onPicked(uri)
    }
    AppButton(
        text = appText("Прикрепить фото нового ОСАГО", "Яңы ОСАГО фотоһын беркетеү"),
        onClick = {
            if (ApiClient.isCurrentSession(owner)) {
                pickerOwner = owner
                picker.launch("image/*")
            }
        },
        enabled = !busy,
        loading = uploading,
    )
}

internal suspend fun uploadTaxiOsagoPhoto(
    context: Context, uri: Uri, owner: Long, applicationId: Int,
): Result<TaxiApplicationDto> =
    saveNewOsagoPhoto(
        upload = {
            val bytes = encodeDriverDocument(context, uri, maxSize = 1600, quality = 92)
            if (bytes == null) Result.failure(IllegalArgumentException())
            else if (!ApiClient.isCurrentSession(owner)) ApiClient.staleSession()
            else ApiClient.uploadPhoto(bytes, owner = owner)
        },
        update = { newUrl ->
            ApiClient.updateTaxiDocuments(osagoUrl = newUrl, owner = owner, applicationId = applicationId)
        },
    )

internal suspend fun <T> saveNewOsagoPhoto(
    upload: suspend () -> Result<String>,
    update: suspend (String) -> Result<T>,
): Result<T> {
    val result = upload().mapCatching { url -> require(url.isNotBlank()); url }
    return result.fold(onSuccess = { update(it) }, onFailure = { Result.failure(it) })
}
