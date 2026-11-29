package com.yuldash.app.data

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class OwnerSwitchDtoTest {
    @Test
    fun storedChoiceAndAvailabilityAreIndependent() {
        val switches = JSONObject(
            """{"switches":{
                "external.paid":{"stored":false,"effective":false,"blockers":[],"history":[],"revision":0},
                "external.sms_notices":{"stored":true,"effective":false,"blockers":["external_paid_paused"],"history":[]},
                "login.sms":{"stored":true,"effective":false,"blockers":["smsru_confirmation_pending"],
                    "updated_at":null,"updated_by_name":null,"history":[],"in_flight":3,"editable":false},
                "login.telegram":{"stored":null,"effective":true,"blockers":[],
                    "updated_at":null,"updated_by_name":null,"history":[]}
            }}""",
        ).toOwnerSwitches()
        val sms = switches.getValue(OwnerSwitchKey.Sms)
        assertEquals(true, sms.stored)
        assertFalse(sms.effective)
        assertEquals(listOf("smsru_confirmation_pending"), sms.blockers)
        assertEquals(3L, sms.inFlight)
        assertFalse(sms.editable)
        assertFalse(switches.getValue(OwnerSwitchKey.PaidIntegrations).effective)
        assertEquals(0L, switches.getValue(OwnerSwitchKey.PaidIntegrations).revision)
        assertTrue(switches.getValue(OwnerSwitchKey.SmsNotices).editable)
        assertNull(switches.getValue(OwnerSwitchKey.Telegram).stored)
        assertNull(switches.getValue(OwnerSwitchKey.Telegram).inFlight)
    }

    @Test
    fun cardBlockerKeepsBothLanguagesAndTheStoredRevision() {
        val card = JSONObject(
            """{"switches":{"rideshare_card_payments":{"stored":true,"effective":false,"revision":5,
                "blockers":[{"code":"bank_project_unaccepted","ru":"Банк на проверке","ba":"Банк тикшерелә"}],
                "history":[]}}}""",
        ).toOwnerSwitches().getValue(OwnerSwitchKey.RideshareCard)

        assertEquals(true, card.stored)
        assertFalse(card.effective)
        assertFalse(card.cardTestMode)
        assertEquals(5L, card.revision)
        assertEquals(listOf("bank_project_unaccepted"), card.blockers)
        assertEquals(
            LocalizedSwitchBlocker("bank_project_unaccepted", "Банк на проверке", "Банк тикшерелә"),
            card.localizedBlockers["bank_project_unaccepted"],
        )
    }

    @Test
    fun onlyExplicitBooleanEnablesTestShopMode() {
        val row = JSONObject("""{"stored":true,"effective":false,"blockers":["external_paid_paused"],"history":[]}""")
        assertFalse(row.put("card_test_mode", "true").toOwnerSwitch().cardTestMode)
        val test = row.put("card_test_mode", true).toOwnerSwitch()
        assertTrue(test.cardTestMode)
        assertFalse(test.effective)
        assertEquals(listOf(PAID_INTEGRATIONS_PAUSED), test.blockers)
    }

    @Test
    fun inFlightAcceptsOnlyNonnegativeSafeIntegers() {
        val row = JSONObject("""{"stored":false,"effective":false,"blockers":[],"history":[]}""")
        assertEquals(0L, row.put("in_flight", 0).toOwnerSwitch().inFlight)
        for (invalid in listOf(-1, 1.5, "3", JSONObject.NULL, 9_007_199_254_740_992L)) {
            assertNull(row.put("in_flight", invalid).toOwnerSwitch().inFlight)
        }
    }

    @Test
    fun confirmationRequiresExactServerRefusalAndPositiveIntegerCount() {
        fun refusal(status: Int, code: String, affected: Any) =
            ApiException(status, "fixture", code, JSONObject().put("affected", affected))
        val code = "switch_needs_confirm"
        assertEquals(17L, ownerSwitchAffected(refusal(409, code, 17)))
        assertNull(ownerSwitchAffected(refusal(409, code, "17")))
        assertNull(ownerSwitchAffected(refusal(409, code, 17.5)))
        assertNull(ownerSwitchAffected(refusal(409, code, 0)))
        assertNull(ownerSwitchAffected(refusal(403, code, 17)))
        assertNull(ownerSwitchAffected(refusal(409, "switch_blocked", 17)))
    }
}
