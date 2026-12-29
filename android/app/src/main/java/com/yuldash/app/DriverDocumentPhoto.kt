package com.yuldash.app

import android.content.Context
import android.net.Uri
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import com.yuldash.app.data.ApiClient
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

internal class DriverDocumentPhoto(initialUrl: String?, interrupted: Boolean = false) {
    var url by mutableStateOf(initialUrl?.takeIf(String::isNotBlank))
        private set
    var loading by mutableStateOf(false)
        private set
    var failed by mutableStateOf(interrupted)
        private set
    val ready get() = !loading && !failed

    fun seed(savedUrl: String) {
        url = savedUrl.takeIf(String::isNotBlank)
    }

    fun refreshSaved(previousUrl: String?, savedUrl: String) {
        if (ready && url == previousUrl?.takeIf(String::isNotBlank)) seed(savedUrl)
    }

    fun replace(): Boolean {
        if (loading) return false
        url = null
        failed = false
        loading = true
        return true
    }

    fun discardFailedReplacement() {
        if (failed) failed = false
    }

    fun finish(uploadedUrl: String?) {
        url = uploadedUrl?.takeIf(String::isNotBlank)
        failed = url == null
        loading = false
    }

    companion object {
        val Saver = listSaver<DriverDocumentPhoto, String>(
            save = { listOf(it.url.orEmpty(), (!it.ready).toString()) },
            restore = { DriverDocumentPhoto(it[0], it[1].toBoolean()) },
        )
    }
}

internal fun driverVerificationPhoto(current: String?, saved: String?, carChanged: Boolean) =
    current?.takeUnless { carChanged && it == saved }

@Composable
internal fun rememberDriverDocumentPhoto(initialUrl: String?) =
    rememberSaveable(saver = DriverDocumentPhoto.Saver) { DriverDocumentPhoto(initialUrl) }

@Composable
internal fun rememberDriverDocumentPicker(
    photo: DriverDocumentPhoto,
    owner: Long,
    maxSize: Int = 1024,
    quality: Int = 88,
): () -> Unit {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var pickerOwner by rememberSaveable { mutableStateOf<Long?>(null) }
    val error = appText("Не удалось загрузить фото, попробуй ещё раз", "Фотоны йөкләп булманы, тағы ҡабатла")
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        val pickedFor = pickerOwner
        pickerOwner = null
        if (uri != null && pickedFor == owner && ApiClient.isCurrentSession(owner) && photo.replace()) {
            scope.launch {
                val bytes = encodeDriverDocument(context, uri, maxSize, quality)
                if (!ApiClient.isCurrentSession(owner)) return@launch
                val uploaded = bytes?.let { ApiClient.uploadPhoto(it, owner = owner).getOrNull() }
                if (ApiClient.isCurrentSession(owner)) {
                    photo.finish(uploaded)
                    if (photo.failed) Toast.makeText(context, error, Toast.LENGTH_SHORT).show()
                }
            }
        }
    }
    return {
        if (!photo.loading && ApiClient.isCurrentSession(owner)) {
            pickerOwner = owner
            picker.launch("image/*")
        }
    }
}

internal suspend fun encodeDriverDocument(context: Context, uri: Uri, maxSize: Int, quality: Int) =
    withContext(Dispatchers.IO) {
        check(android.os.Looper.myLooper() != android.os.Looper.getMainLooper())
        decodeToJpeg(context, uri, maxSize, quality)
    }
