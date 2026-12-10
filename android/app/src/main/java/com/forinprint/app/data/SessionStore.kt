package com.forinprint.app.data

import android.content.Context
import com.forinprint.app.model.AccountSession

class SessionStore(context: Context) {
    private val prefs = context.getSharedPreferences("forinprint_session", Context.MODE_PRIVATE)

    fun load(): AccountSession {
        return AccountSession(
            username = prefs.getString("username", "") ?: "",
            password = prefs.getString("password", "") ?: "",
            cloudServerUrl = prefs.getString("cloud_url", "") ?: "",
            cloudToken = prefs.getString("cloud_token", "") ?: "",
            selectedDeviceId = prefs.getString("selected_device_id", "") ?: "",
            defaultMarginTop = prefs.getFloat("margin_top", 10f),
            defaultMarginBottom = prefs.getFloat("margin_bottom", 10f),
            defaultMarginLeft = prefs.getFloat("margin_left", 10f),
            defaultMarginRight = prefs.getFloat("margin_right", 10f),
        )
    }

    fun save(session: AccountSession) {
        prefs.edit()
            .putString("username", session.username)
            .putString("password", session.password)
            .putString("cloud_url", session.cloudServerUrl)
            .putString("cloud_token", session.cloudToken)
            .putString("selected_device_id", session.selectedDeviceId)
            .putFloat("margin_top", session.defaultMarginTop)
            .putFloat("margin_bottom", session.defaultMarginBottom)
            .putFloat("margin_left", session.defaultMarginLeft)
            .putFloat("margin_right", session.defaultMarginRight)
            .apply()
    }

    fun clearAuth() {
        val current = load()
        save(
            current.copy(
                username = "",
                password = "",
                cloudToken = "",
                selectedDeviceId = "",
            )
        )
    }
}
