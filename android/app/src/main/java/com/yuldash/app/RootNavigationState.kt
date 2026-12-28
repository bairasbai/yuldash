package com.yuldash.app

import androidx.compose.runtime.MutableState
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.Saver

/** Field identity prevents same-type legacy ID collisions as well as invalid casts.
 * Anonymous pre-schema root state is intentionally discarded; owner-scoped screen drafts are separate. */
internal inline fun <reified T> rootNavigationStateSaver(field: String, ownerId: Int? = null): Saver<MutableState<T>, Any> = Saver(
    save = { arrayListOf("yuldash-root-navigation-v1", field, ownerId, it.value) },
    restore = { stored ->
        val record = stored as? List<*>
        if (record?.size == 4 && record[0] == "yuldash-root-navigation-v1" && record[1] == field &&
            record[2] == ownerId && record[3] is T)
            mutableStateOf(record[3] as T)
        else null
    },
)
