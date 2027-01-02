package com.aoitalk.mobile

import android.content.Context
import android.content.Intent
import android.content.pm.verify.domain.DomainVerificationManager
import android.content.pm.verify.domain.DomainVerificationUserState
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect

internal enum class ReturnLink { Verified, Selected, Unavailable, Unknown }

internal fun Context.gatewayReturnLink(): ReturnLink {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) return ReturnLink.Unknown
    return runCatching {
        val state = getSystemService(DomainVerificationManager::class.java)
            ?.getDomainVerificationUserState(packageName) ?: return ReturnLink.Unknown
        if (!state.isLinkHandlingAllowed) return ReturnLink.Unavailable
        when (state.hostToStateMap[PORTAL_HOST]) {
            DomainVerificationUserState.DOMAIN_STATE_VERIFIED -> ReturnLink.Verified
            DomainVerificationUserState.DOMAIN_STATE_SELECTED -> ReturnLink.Selected
            else -> ReturnLink.Unavailable
        }
    }.getOrDefault(ReturnLink.Unknown)
}

private fun Context.openLinkSettings(): Boolean {
    val target = Uri.fromParts("package", packageName, null)
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && runCatching {
            startActivity(Intent(Settings.ACTION_APP_OPEN_BY_DEFAULT_SETTINGS, target))
        }.isSuccess) return true
    return runCatching {
        startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, target))
    }.isSuccess
}

@Composable
internal fun GatewayLogin(
    state: Connection, model: AppModel, checkPc: () -> Unit, startPc: () -> Unit, unlink: () -> Unit,
) {
    val context = LocalContext.current
    val status = state.portal
    var link by remember { mutableStateOf(context.gatewayReturnLink()) }
    var missingSettings by remember { mutableStateOf(false) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
        link = context.gatewayReturnLink()
        model.refreshGatewayStatus()
    }
    val available = !state.busy
    Text("Gateway　" + status.label, style = MaterialTheme.typography.labelLarge)
    if (status.connected && !status.waiting) {
        FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(checkPc, enabled = available) { Text("PC の状態を確認") }
            TextButton(startPc, enabled = available) { Text("PC サーバーを起動") }
        }
    }
    val configure = link == ReturnLink.Unavailable || (link == ReturnLink.Unknown && status.waiting)
    if (configure && status.step != GatewayStep.Exchange && (!status.connected || status.waiting)) {
        if (missingSettings) Notice("Android のリンク設定を開けません。")
        TextButton({ missingSettings = !context.openLinkSettings() }, enabled = available) {
            Text("$PORTAL_HOST のリンク設定を開く")
        }
    }
    FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        if (status.step == GatewayStep.Exchange) {
            OutlinedButton(model::resumeExchange, enabled = available) { Text("認証を再試行") }
        } else {
            OutlinedButton({
                model.authorize { link -> context.startActivity(Intent(Intent.ACTION_VIEW, link)) }
            }, enabled = available) {
                Text(if (status.step == GatewayStep.Browser) "認証をやり直す" else "Gateway 認証")
            }
        }
        if (status.step == GatewayStep.Browser) {
            TextButton(model::cancelBrowser, enabled = available) { Text("キャンセル") }
        }
        if (status.revoking) {
            TextButton(model::revoke, enabled = available) { Text("以前の連携解除を再試行") }
        } else if ((status.connected || status.reauthorize) && !status.waiting) {
            TextButton(unlink, enabled = available) { Text("連携解除") }
        }
    }
}
