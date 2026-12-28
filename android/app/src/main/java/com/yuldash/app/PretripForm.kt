package com.yuldash.app

import com.yuldash.app.data.ApiException
import com.yuldash.app.data.PretripDto
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

internal data class PretripDraft(
    val health: Boolean = false,
    val car: Boolean = false,
    val sober: Boolean = false,
    val note: String = "",
) {
    val allChecked get() = health && car && sober
}

internal data class PretripFormView(
    val status: PretripDto? = null,
    val draft: PretripDraft = PretripDraft(),
    val readFailed: Boolean = false,
    val unknown: Boolean = false,
    val checking: Boolean = false,
    val busy: Boolean = false,
    val actionError: Throwable? = null,
) {
    val loading get() = checking || (status == null && !readFailed)
    val editable get() = status?.confirmed == false && !readFailed && !unknown && !busy
    val canConfirm get() = editable && draft.allChecked
}

/** Owned by one visible form and one login. The UI calls it on the main dispatcher. */
internal class PretripForm(
    private val isCurrent: () -> Boolean,
    private val readStatus: suspend () -> Result<PretripDto>,
    private val sendConfirmation: suspend (String) -> Result<PretripDto>,
) {
    private val view = MutableStateFlow(PretripFormView())
    val state = view.asStateFlow()

    private var readRevision = 0L

    fun edit(change: (PretripDraft) -> PretripDraft) {
        val current = view.value
        if (isCurrent() && current.editable) view.value = current.copy(draft = change(current.draft))
    }

    suspend fun refresh(verify: Boolean = false) {
        val current = view.value
        if (!isCurrent() || current.busy || current.checking || current.unknown != verify) return
        val revision = ++readRevision
        if (verify) view.value = current.copy(checking = true)
        try {
            val result = readStatus()
            currentCoroutineContext().ensureActive()
            if (!isCurrent() || revision != readRevision) return
            val previous = view.value
            result.onSuccess { fresh ->
                val changed = previous.status?.confirmed?.let { it != fresh.confirmed } == true
                view.value = previous.copy(
                    status = fresh,
                    draft = if (changed) PretripDraft() else previous.draft,
                    actionError = if (changed) null else previous.actionError,
                    readFailed = false,
                    unknown = false,
                )
            }.onFailure {
                view.value = previous.copy(readFailed = true)
            }
        } finally {
            if (verify && isCurrent() && revision == readRevision) view.value = view.value.copy(checking = false)
        }
    }

    suspend fun confirm(): Boolean {
        val current = view.value
        if (!isCurrent() || !current.canConfirm) return false
        // A status read started before this command cannot replace its result.
        ++readRevision
        view.value = current.copy(busy = true, actionError = null)
        try {
            val result = sendConfirmation(current.draft.note)
            currentCoroutineContext().ensureActive()
            if (!isCurrent()) return false
            val receipt = result.getOrNull()
            if (receipt?.confirmed == true) {
                view.value = PretripFormView(status = receipt, busy = true)
                return true
            }
            val failure = result.exceptionOrNull()
            view.value = if (failure is ApiException && failure.status in setOf(400, 422)) {
                view.value.copy(actionError = failure)
            } else {
                view.value.copy(unknown = true)
            }
            return false
        } finally {
            if (isCurrent()) view.value = view.value.copy(busy = false)
        }
    }
}
