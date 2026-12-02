package com.yuldash.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class RequestPassengerAvatarTest {
    private val api = "http://127.0.0.1:8021/version/"
    private val web = "http://127.0.0.1:8022"

    @Test fun relativeMediaUsesApiOriginEvenWhenWebsiteHasAnotherPort() {
        assertEquals("http://127.0.0.1:8021/media/pax.png", requestPassengerAvatar("/media/pax.png", api, web))
        assertEquals("$web/media/pax.png", requestPassengerAvatar("$web/media/pax.png", api, web))
        assertEquals("https://api.example/media/pax.png",
            requestPassengerAvatar("https://api.example:443/media/pax.png", "https://api.example", web))
    }

    @Test fun foreignOriginsAndCredentialsKeepInitial() {
        for (value in listOf("", "//127.0.0.1:8021/media/pax.png", "http://other.invalid/media/pax.png",
            "http://127.0.0.1:8023/media/pax.png", "https://127.0.0.1:8021/media/pax.png",
            "http://user:pass@127.0.0.1:8021/media/pax.png", "/\\other.invalid/media/pax.png",
            "/media/\npax.png", "file:///media/pax.png", "pax.png")) {
            assertNull(value, requestPassengerAvatar(value, api, web))
        }
    }
}
