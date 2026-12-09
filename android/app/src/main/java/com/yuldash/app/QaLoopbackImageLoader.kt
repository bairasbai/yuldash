package com.yuldash.app

import android.content.Context
import coil.Coil
import coil.ImageLoader
import com.yuldash.app.data.ApiClient
import java.io.IOException
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient

/** The isolated Android stand reaches its API over ADB even with airplane mode enabled. */
internal fun installQaLoopbackImageLoader(context: Context) {
    val origin = ApiClient.apiBase().toHttpUrl()
    require(origin.scheme == "http" && origin.host == "127.0.0.1")
    val client = OkHttpClient.Builder()
        .followRedirects(false)
        .followSslRedirects(false)
        .addInterceptor { chain ->
            val request = chain.request()
            val url = request.url
            if (url.scheme != origin.scheme || url.host != origin.host || url.port != origin.port) {
                throw IOException("Image is outside the isolated QA API origin")
            }
            chain.proceed(request)
        }
        .build()
    Coil.setImageLoader(
        ImageLoader.Builder(context)
            .networkObserverEnabled(false)
            .okHttpClient(client)
            .build()
    )
}
