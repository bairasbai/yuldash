package com.yuldash.app.data

import com.yuldash.app.kopToRub
import com.yuldash.app.rideshareRubToKop
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FixedDetourContributionTest {
    @Test
    fun independentAndJointSharesFollowTheirAgreedStops() {
        assertEquals(
            listOf(
                FixedDetourContribution(DetourContributionScope.Pickup, 32),
                FixedDetourContribution(DetourContributionScope.Dropoff, 0),
            ),
            parseDetourState(response(row("pickup", share = 32), row("dropoff", share = 0))).fixedContributions.shares,
        )
        assertEquals(
            listOf(FixedDetourContribution(DetourContributionScope.Both, Int.MAX_VALUE)),
            parseDetourState(response(row("dropoff", "pickup", share = Int.MAX_VALUE, maximum = Int.MAX_VALUE)))
                .fixedContributions.shares,
        )
    }

    @Test
    fun absentIncompleteOrUnverifiedSharesStayHidden() {
        assertTrue(parseDetourState(JSONObject()).fixedContributions.shares.isEmpty())
        val invalid = listOf(
            row("pickup").put("minimum_status", "shortfall"),
            row("pickup").put("minimum_status", "unknown"),
            row("pickup").put("split_available", false),
            row("pickup").put("split_available", "true"),
            row("pickup").put("share_rubles", JSONObject.NULL),
            row("pickup").put("share_rubles", "32"),
            row("pickup").put("share_rubles", 32.5),
            row("pickup", share = -1),
            row("pickup", maximum = -1),
            row("pickup", share = 41),
            row("pickup").put("maximum_rubles", JSONObject.NULL),
            row("pickup", "pickup"),
            row("dropoff", "unknown"),
            row(),
        )
        invalid.forEach { value ->
            assertTrue(value.toString(), parseDetourState(response(value)).fixedContributions.shares.isEmpty())
        }
        val unrelated = response(row("pickup", "dropoff"))
        unrelated.getJSONObject("agreements").remove("dropoff")
        assertTrue(parseDetourState(unrelated).fixedContributions.shares.isEmpty())
    }

    @Test
    fun contradictorySharesAreNotDisplayedTwice() {
        assertTrue(
            parseDetourState(response(row("pickup", share = 32), row("pickup", share = 40)))
                .fixedContributions.shares.isEmpty(),
        )
        assertTrue(
            parseDetourState(response(row("pickup", "dropoff"), row("dropoff")))
                .fixedContributions.shares.isEmpty(),
        )
    }

    @Test
    fun contributionFormattingKeepsZeroAndTheFullIntegerRange() {
        assertEquals("0 ₽", kopToRub(rideshareRubToKop(0L)))
        assertEquals("2 147 483 647 ₽", kopToRub(rideshareRubToKop(Int.MAX_VALUE.toLong())))
    }

    @Test
    fun emptyArrayEnablesReadingAndAbsentOrMalformedFieldDisablesIt() {
        assertFalse(parseDetourState(JSONObject()).fixedContributions.enabled)
        assertFalse(parseDetourState(response().put("contributions", JSONObject.NULL)).fixedContributions.enabled)
        assertFalse(parseDetourState(response().put("contributions", JSONObject())).fixedContributions.enabled)
        val waiting = parseDetourState(response()).fixedContributions
        assertTrue(waiting.enabled)
        assertTrue(waiting.shares.isEmpty())
    }

    @Test
    fun refreshKeepsKnownRightWithoutStaleMoneyUntilOffIsRead() {
        val off = parseDetourState(JSONObject()).fixedContributions
        val waiting = parseDetourState(response()).fixedContributions
        val ready = parseDetourState(response(row("pickup"))).fixedContributions
        assertFalse(off.afterRefresh(observed = null, failed = true).enabled)
        assertEquals(ready, waiting.afterRefresh(ready, failed = false))
        assertEquals(waiting, ready.afterRefresh(observed = null, failed = true))
        assertEquals(waiting, off.afterRefresh(ready, failed = true))
        assertEquals(off, ready.afterRefresh(off, failed = false))
    }

    @Test
    fun onlyCompleteAndCurrentAgreementsAuthorizeAContribution() {
        val invalid = listOf(
            agreement(" ").put("proposal_version", 1),
            agreement("x".repeat(41)),
            agreement("valid").put("proposal_version", "1"),
            agreement("valid").put("proposal_version", 1.5),
            agreement("valid").put("proposal_version", Int.MAX_VALUE.toLong() + 1),
            agreement("valid").put("fallback", ""),
            agreement("valid").put("confirmed_at", JSONObject.NULL),
        )
        invalid.forEach { term ->
            val response = response(row("pickup"))
            response.getJSONObject("agreements").put("pickup", term)
            assertTrue(term.toString(), parseDetourState(response).fixedContributions.shares.isEmpty())
        }
    }

    private fun response(vararg contributions: JSONObject): JSONObject =
        JSONObject()
            .put("agreements", JSONObject()
                .put("pickup", agreement("proposal-pickup"))
                .put("dropoff", agreement("proposal-dropoff")))
            .put("contributions", JSONArray(contributions.toList()))

    private fun agreement(id: String): JSONObject =
        JSONObject().put("proposal_id", id).put("proposal_version", 1).put("fallback", "Альфа")
            .put("confirmed_at", "2030-01-01T10:00:00Z")

    private fun row(vararg sides: String, share: Int = 32, maximum: Int = 40): JSONObject =
        JSONObject().put("sides", JSONArray(sides.toList())).put("minimum_status", "met")
            .put("split_available", true).put("share_rubles", share).put("maximum_rubles", maximum)
}
