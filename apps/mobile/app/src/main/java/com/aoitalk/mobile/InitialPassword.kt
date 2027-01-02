package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.contentType
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp

@Composable
internal fun InitialPassword(state: Connection, target: Account, model: AppModel) {
    // Keep both values out of SavedStateHandle and rememberSaveable.
    var password by remember(target) { mutableStateOf("") }
    var repeat by remember(target) { mutableStateOf("") }
    val focus = LocalFocusManager.current
    val issue = passwordIssue(password, repeat)
    val showLength = password.isNotEmpty() && passwordIssue(password, password) != null
    val mismatch = repeat.isNotEmpty() && password != repeat
    val submit = {
        if (!state.busy && issue == null) {
            focus.clearFocus()
            model.changePassword(target, password, repeat)
            password = ""
            repeat = ""
        }
    }
    BackHandler(enabled = !state.busy) { model.cancelPasswordChange() }
    Column(Modifier.widthIn(max = 520.dp).fillMaxWidth().verticalScroll(rememberScrollState())
        .padding(horizontal = 24.dp, vertical = 28.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        if (state.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        Text("AoiTalk", color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Bold)
        Heading("初回パスワードの変更")
        Text(target.username, style = MaterialTheme.typography.titleMedium)
        Text(target.origin.originName(), color = MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.bodyMedium)
        OutlinedTextField(
            password, { password = it },
            Modifier.fillMaxWidth().semantics { contentType = ContentType.NewPassword },
            enabled = !state.busy, label = { Text("新しいパスワード") },
            isError = showLength, supportingText = if (showLength) { { Text(issue.orEmpty()) } } else null,
            singleLine = true, visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Next),
        )
        OutlinedTextField(
            repeat, { repeat = it },
            Modifier.fillMaxWidth().semantics { contentType = ContentType.NewPassword },
            enabled = !state.busy, label = { Text("新しいパスワードの確認") },
            isError = mismatch, supportingText = if (mismatch) { { Text("パスワードが一致しません。") } } else null,
            singleLine = true, visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { submit() }),
        )
        Notice(state.message)
        Button(submit, Modifier.fillMaxWidth().heightIn(min = 48.dp), enabled = !state.busy && issue == null) {
            Text(if (state.busy) "更新中…" else "パスワードを変更してログイン")
        }
        TextButton(model::cancelPasswordChange, Modifier.fillMaxWidth().heightIn(min = 48.dp), enabled = !state.busy) {
            Text("ログインへ戻る")
        }
    }
}
