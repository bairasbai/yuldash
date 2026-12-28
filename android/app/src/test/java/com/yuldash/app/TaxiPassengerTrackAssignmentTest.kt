package com.yuldash.app

import android.app.Application
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.junit4.createComposeRule
import com.yuldash.app.data.LocationSocket
import com.yuldash.app.data.toInstantOrderDto
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], application = Application::class)
class TaxiPassengerTrackAssignmentTest {
    @get:Rule val compose = createComposeRule()

    private val order = mutableStateOf(JSONObject(
        """{"id":91,"role":"passenger","passenger_id":11,"driver_id":12,"status":"accepted","reassigns":0}"""
    ).toInstantOrderDto())
    private val enabled = mutableStateOf(true)
    private val subscriptions = mutableListOf<(LocationSocket.Peer?) -> Unit>()
    private val first = LocationSocket.Peer("driver", 1.0, 2.0, 20.0, 1L)
    private val second = LocationSocket.Peer("driver", 3.0, 4.0, 40.0, 2L)
    private var closed = 0
    private var displayed: LocationSocket.Peer? = null

    private fun mount() {
        compose.setContent {
            val shown = order.value
            val sample = rememberPassengerTrack(shown, 7L, enabled.value, { order.value == shown }) { receive ->
                subscriptions.add(receive)
                val close: () -> Unit = { closed++ }
                close
            }
            SideEffect { displayed = sample }
        }
        compose.runOnIdle { subscriptions.single()(first) }
        compose.runOnIdle { assertEquals(first, displayed) }
    }

    private fun changeAssignment(driver: Int, reassigns: Int) {
        mount()
        val old = subscriptions.single()
        compose.runOnIdle {
            order.value = order.value.copy(driverId = driver, reassigns = reassigns)
            old(first.copy(ts = 3L)) // Родитель уже сменил DTO, прежний эффект ещё жив.
        }
        compose.runOnIdle {
            assertEquals(1, closed)
            assertEquals(2, subscriptions.size)
            assertNull(displayed)
            old(first.copy(ts = 4L))
        }
        compose.runOnIdle {
            assertNull(displayed)
            subscriptions.last()(second)
        }
        compose.runOnIdle {
            assertEquals(second, displayed)
            old(first.copy(ts = 5L))
            old(null)
        }
        compose.runOnIdle { assertEquals(second, displayed) }
    }

    @Test fun changedDriverClearsLocationEvenAtSameCounter() = changeAssignment(13, 0)

    @Test fun sameDriverAssignedAgainNeedsANewFrame() = changeAssignment(12, 1)

    @Test fun callbackCannotPublishWhileParentHasMovedBeforeComposition() {
        mount()
        compose.runOnIdle {
            val previous = order.value
            order.value = previous.copy(reassigns = 1)
            subscriptions.single()(second)
            order.value = previous
        }
        compose.runOnIdle {
            assertEquals(1, subscriptions.size)
            assertEquals(first, displayed)
        }
    }

    @Test fun statusRefreshPreservesTrackButDisconnectAndDisablingClearIt() {
        mount()
        compose.runOnIdle { order.value = order.value.copy(status = "arriving") }
        compose.runOnIdle {
            assertEquals(first, displayed)
            assertEquals(0, closed)
            subscriptions.single()(null)
        }
        compose.runOnIdle {
            assertNull(displayed)
            subscriptions.single()(second)
        }
        compose.runOnIdle {
            assertEquals(second, displayed)
            enabled.value = false
        }
        compose.runOnIdle {
            assertEquals(1, closed)
            assertNull(displayed)
            subscriptions.single()(first)
        }
        compose.runOnIdle { assertNull(displayed) }
    }
}
