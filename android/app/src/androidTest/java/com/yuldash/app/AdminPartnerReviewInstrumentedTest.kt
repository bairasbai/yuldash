package com.yuldash.app

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.yuldash.app.data.ApiClient
import com.yuldash.app.ui.theme.YuldashTheme
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CopyOnWriteArrayList

@RunWith(AndroidJUnit4::class)
class AdminPartnerReviewInstrumentedTest : RequestFeedHttpDeviceTest() {
    @Volatile private var revision = 0
    private val changes = CopyOnWriteArrayList<Pair<String, Int>>()

    override fun reply(request: RecordedRequest): MockResponse {
        val response = MockResponse().setHeader("Content-Type", "application/json")
        return when (request.path) {
            "/admin/partners" -> {
                val address = if (revision == 0) "Ленина 10" else "Ленина 12"
                val status = if (revision == 2) "rejected" else "pending"
                val reason = if (revision == 2) "Нужны уточнения" else ""
                response.setBody(
                    """[{"id":12,"name":"Кафе","address":"$address","status":"$status","reject_reason":"$reason","review_version":$revision}]"""
                )
            }
            "/admin/partners/12/approve" -> {
                changes += "approve" to JSONObject(request.body.readUtf8()).getInt("review_version")
                revision = 1
                response.setResponseCode(409).setBody(
                    """{"detail":{"ru":"Заявка изменилась. Обнови список.","ba":"Ғариза үҙгәрҙе. Исемлекте яңырт."}}"""
                )
            }
            "/admin/partners/12/reject" -> {
                val body = JSONObject(request.body.readUtf8())
                changes += "reject" to body.getInt("review_version")
                check(body.getString("reason") == "Нужны уточнения")
                revision = 2
                response.setBody("{}")
            }
            else -> response.setResponseCode(404).setBody("{}")
        }
    }

    @Test fun russianLight() = exercise(AppLanguage.Ru, false)
    @Test fun russianDark() = exercise(AppLanguage.Ru, true)
    @Test fun bashkirLight() = exercise(AppLanguage.Ba, false)
    @Test fun bashkirDark() = exercise(AppLanguage.Ba, true)

    @Test fun oldDecisionHandlersDoNotSendAsNewAdmin() {
        showQueue(AppLanguage.Ru, false)
        compose.waitUntil(15_000) { compose.onAllNodes(hasText("Ленина 10")).fetchSemanticsNodes().isNotEmpty() }
        val oldApprove = compose.onNodeWithText("Одобрить").fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
        compose.onNodeWithText("Отклонить").performClick()
        val oldReject = compose.onNode(hasText("Отклонить") and hasAnyAncestor(isDialog()))
            .fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
        compose.runOnIdle {
            ApiClient.saveToken("synthetic-new-partner-admin")
            oldApprove()
            oldReject()
        }
        compose.waitUntil(15_000) {
            requests.count { it == "GET /admin/partners" } == 2 &&
                compose.onAllNodes(hasText("Ленина 10")).fetchSemanticsNodes().isNotEmpty()
        }
        compose.waitForIdle()
        assertEquals(emptyList<Pair<String, Int>>(), changes.toList())
    }

    private fun showQueue(language: AppLanguage, dark: Boolean) {
        compose.setContent {
            if (mounted.value) YuldashTheme(darkTheme = dark) {
                CompositionLocalProvider(LocalAppLanguage provides language) { AdminPartnersScreen(onBack = {}) }
            }
        }
    }

    private fun exercise(language: AppLanguage, dark: Boolean) {
        fun tr(ru: String, ba: String) = if (language == AppLanguage.Ru) ru else ba
        fun waitFor(text: String) {
            compose.waitUntil(15_000) {
                compose.onAllNodes(hasText(text, substring = true)).fetchSemanticsNodes().isNotEmpty()
            }
        }
        fun dialogText(text: String) = hasText(text) and hasAnyAncestor(isDialog())
        showQueue(language, dark)
        waitFor("Ленина 10")
        compose.onNodeWithText(tr("Одобрить", "Раҫлау")).performClick()
        waitFor("Ленина 12")
        assertEquals(listOf("approve" to 0), changes.toList())

        val reject = tr("Отклонить", "Кире ҡағыу")
        compose.onNodeWithText(reject).performClick()
        compose.onNode(dialogText(tr("Отклонить бизнес", "Бизнесты кире ҡағыу"))).assertIsDisplayed()
        compose.onNode(hasSetTextAction() and hasAnyAncestor(isDialog())).performTextReplacement("Нужны уточнения")
        compose.onNode(dialogText(reject)).performClick()
        waitFor("Нужны уточнения")
        assertEquals(listOf("approve" to 0, "reject" to 1), changes.toList())
    }
}
