package com.aoitalk.mobile.chat

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.aoiColors
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import org.json.JSONObject

internal data class WorkRuleProposal(
    val proposalId: String,
    val operation: String,
    val status: String,
    val ruleText: String,
    val previousRuleText: String? = null,
    val targetRuleId: String? = null,
    val scopeKind: String = "global",
    val scopeLabel: String = "",
    val projectId: String? = null,
    val projectName: String? = null,
    val fileType: String? = null,
    val workType: String? = null,
    val storagePath: String? = null,
    val ambiguityNote: String? = null,
    val conflictSummary: String? = null,
    val confirmationText: String? = null,
    val canUndo: Boolean = false,
    val appliedRuleId: String? = null,
    val updatedAt: String? = null,
) {
    val operationLabel: String
        get() = when (operation) {
            "update" -> "ルール変更・統合"
            "delete" -> "ルール削除"
            else -> "ルール追加"
        }

    val resolvedScopeLabel: String
        get() = scopeLabel.ifBlank { workRuleScopeLabel(scopeKind, projectName, fileType, workType) }

    val statusLabel: String?
        get() = when (status) {
            "confirmed" -> "確定済み"
            "rejected" -> "見送り"
            "reverted" -> "元に戻しました"
            else -> null
        }

    fun json(): JSONObject = JSONObject()
        .put("proposal_id", proposalId)
        .put("operation", operation)
        .put("status", status)
        .put("rule_text", ruleText)
        .put("previous_rule_text", previousRuleText ?: JSONObject.NULL)
        .put("target_rule_id", targetRuleId ?: JSONObject.NULL)
        .put("scope_kind", scopeKind)
        .put("scope_label", scopeLabel)
        .put("project_id", projectId ?: JSONObject.NULL)
        .put("project_name", projectName ?: JSONObject.NULL)
        .put("file_type", fileType ?: JSONObject.NULL)
        .put("work_type", workType ?: JSONObject.NULL)
        .put("storage_path", storagePath ?: JSONObject.NULL)
        .put("ambiguity_note", ambiguityNote ?: JSONObject.NULL)
        .put("conflict_summary", conflictSummary ?: JSONObject.NULL)
        .put("confirmation_text", confirmationText ?: JSONObject.NULL)
        .put("can_undo", canUndo)
        .put("applied_rule_id", appliedRuleId ?: JSONObject.NULL)
        .put("updated_at", updatedAt ?: JSONObject.NULL)

    companion object {
        private val validOperations = setOf("add", "update", "delete")
        private val validStatuses = setOf("pending", "confirmed", "rejected", "reverted")
        private val validScopeKinds = setOf("global", "project", "file_type", "work_type")

        fun decode(value: JSONObject): WorkRuleProposal? {
            val proposalId = value.stringOrNull("proposal_id") ?: return null
            val operation = value.stringOrNull("operation")?.takeIf { it in validOperations } ?: "add"
            val status = value.stringOrNull("status")?.takeIf { it in validStatuses } ?: "pending"
            val scopeKind = value.stringOrNull("scope_kind")?.takeIf { it in validScopeKinds } ?: "global"
            return WorkRuleProposal(
                proposalId = proposalId,
                operation = operation,
                status = status,
                ruleText = value.textValue("rule_text"),
                previousRuleText = value.stringOrNull("previous_rule_text"),
                targetRuleId = value.stringOrNull("target_rule_id"),
                scopeKind = scopeKind,
                scopeLabel = value.stringOrNull("scope_label") ?: "",
                projectId = value.stringOrNull("project_id"),
                projectName = value.stringOrNull("project_name"),
                fileType = value.stringOrNull("file_type"),
                workType = value.stringOrNull("work_type"),
                storagePath = value.stringOrNull("storage_path"),
                ambiguityNote = value.stringOrNull("ambiguity_note"),
                conflictSummary = value.stringOrNull("conflict_summary"),
                confirmationText = value.stringOrNull("confirmation_text"),
                canUndo = value.opt("can_undo") == true,
                appliedRuleId = value.stringOrNull("applied_rule_id"),
                updatedAt = value.stringOrNull("updated_at"),
            )
        }
    }
}

internal fun workRuleScopeLabel(
    scopeKind: String,
    projectName: String? = null,
    fileType: String? = null,
    workType: String? = null,
): String = when (scopeKind) {
    "project" -> projectName?.takeIf { it.isNotBlank() }?.let { "プロジェクト: $it" } ?: "プロジェクト"
    "file_type" -> fileType?.takeIf { it.isNotBlank() }?.let { "ファイル種別: $it" } ?: "ファイル種別"
    "work_type" -> workType?.takeIf { it.isNotBlank() }?.let { "作業種別: $it" } ?: "作業種別"
    else -> "全体"
}

internal data class WorkRuleConfirmRequest(
    val ruleText: String? = null,
    val scopeKind: String? = null,
    val projectId: String? = null,
    val fileType: String? = null,
    val workType: String? = null,
    val storagePath: String? = null,
) {
    fun json(): JSONObject = JSONObject().apply {
        ifPresent("rule_text", ruleText)
        ifPresent("scope_kind", scopeKind)
        ifPresent("project_id", projectId)
        ifPresent("file_type", fileType)
        ifPresent("work_type", workType)
        ifPresent("storage_path", storagePath)
    }
}

internal data class WorkRuleActionResult(
    val proposal: WorkRuleProposal,
    val message: String? = null,
)

internal fun parseWorkRuleActionResponse(
    response: JSONObject,
    fallback: WorkRuleProposal,
    fallbackStatus: String,
): WorkRuleActionResult {
    val confirmation = response.stringOrNull("confirmation_text")
    val message = confirmation ?: response.stringOrNull("message")
    val decoded = response.optJSONObject("proposal")?.let(WorkRuleProposal::decode)
    val proposal = if (decoded != null) {
        if (decoded.confirmationText.isNullOrBlank() && !confirmation.isNullOrBlank()) {
            decoded.copy(confirmationText = confirmation)
        } else {
            decoded
        }
    } else {
        fallback.copy(
            status = fallbackStatus,
            confirmationText = confirmation ?: fallback.confirmationText,
            canUndo = fallbackStatus == "confirmed",
        )
    }
    return WorkRuleActionResult(proposal = proposal, message = message)
}

internal fun Line.withUpdatedWorkRule(updated: WorkRuleProposal): Line {
    var changed = false
    val nextProposals = workRuleProposals.map { item ->
        if (item.proposalId == updated.proposalId) {
            changed = true
            updated
        } else {
            item
        }
    }
    val nextCards = cards.map { card ->
        if (card.type == "work_rule" && card.workRule?.proposalId == updated.proposalId) {
            changed = true
            card.copy(
                status = updated.status,
                headline = updated.ruleText,
                workRule = updated,
            )
        } else {
            card
        }
    }
    return if (changed) copy(workRuleProposals = nextProposals, cards = nextCards) else this
}

internal fun List<Line>.updateWorkRule(updated: WorkRuleProposal): List<Line> {
    var changed = false
    val next = map { line ->
        val updatedLine = line.withUpdatedWorkRule(updated)
        if (updatedLine !== line) changed = true
        updatedLine
    }
    return if (changed) next else this
}

internal object WorkRuleApi {
    private fun proposalPath(proposalId: String, action: String): String =
        "/api/work-rules/proposals/" + segment(proposalId) + "/" + action

    suspend fun confirm(
        client: MobileClient,
        proposal: WorkRuleProposal,
        request: WorkRuleConfirmRequest? = null,
    ): WorkRuleActionResult {
        val response = client.send(
            "POST",
            proposalPath(proposal.proposalId, "confirm"),
            request?.json() ?: JSONObject(),
        ).obj().checked()
        return parseWorkRuleActionResponse(response, proposal, "confirmed")
    }

    suspend fun reject(client: MobileClient, proposal: WorkRuleProposal): WorkRuleActionResult {
        val response = client.send(
            "POST",
            proposalPath(proposal.proposalId, "reject"),
            JSONObject(),
        ).obj().checked()
        return parseWorkRuleActionResponse(response, proposal, "rejected")
    }

    suspend fun undo(client: MobileClient, proposal: WorkRuleProposal): WorkRuleActionResult {
        val response = client.send(
            "POST",
            proposalPath(proposal.proposalId, "undo"),
            JSONObject(),
        ).obj().checked()
        return parseWorkRuleActionResponse(response, proposal, "reverted")
    }
}

private val workRuleScopeOptions = listOf(
    "global" to "全体",
    "project" to "プロジェクト",
    "file_type" to "ファイル種別",
    "work_type" to "作業種別",
)

@Composable
internal fun WorkRuleCard(
    proposal: WorkRuleProposal,
    client: MobileClient?,
    online: Boolean = true,
    onUpdated: (WorkRuleProposal) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val colors = MaterialTheme.colorScheme
    val tokens = MaterialTheme.aoiColors
    val scope = rememberCoroutineScope()

    var current by remember(proposal.proposalId, proposal.status, proposal.updatedAt, proposal.ruleText, proposal.scopeKind, proposal.canUndo) {
        mutableStateOf(proposal)
    }
    var editing by remember(proposal.proposalId) { mutableStateOf(false) }
    var draftText by remember(proposal.proposalId) { mutableStateOf(proposal.ruleText) }
    var draftScopeKind by remember(proposal.proposalId) { mutableStateOf(proposal.scopeKind) }
    var draftFileType by remember(proposal.proposalId) { mutableStateOf(proposal.fileType.orEmpty()) }
    var draftWorkType by remember(proposal.proposalId) { mutableStateOf(proposal.workType.orEmpty()) }
    var draftStoragePath by remember(proposal.proposalId) { mutableStateOf(proposal.storagePath.orEmpty()) }
    var busy by remember(proposal.proposalId) { mutableStateOf(false) }
    var error by remember(proposal.proposalId) { mutableStateOf<String?>(null) }
    var statusMessage by remember(proposal.proposalId) { mutableStateOf<String?>(null) }

    val (opTint, opContainer, opOnContainer) = when (current.operation) {
        "update" -> Triple(tokens.warning, tokens.warningContainer, tokens.onWarningContainer)
        "delete" -> Triple(tokens.danger, tokens.dangerContainer, tokens.onDangerContainer)
        else -> Triple(tokens.info, tokens.infoContainer, tokens.onInfoContainer)
    }
    val borderColor = when (current.status) {
        "confirmed" -> tokens.success.copy(alpha = .55f)
        "rejected", "reverted" -> colors.outlineVariant
        else -> opTint.copy(alpha = .65f)
    }

    fun runAction(block: suspend (MobileClient) -> WorkRuleActionResult) {
        if (busy) return
        val activeClient = client
        if (activeClient == null || !online) {
            error = "オフラインのため操作できません。接続後に再試行してください。"
            return
        }
        busy = true
        error = null
        scope.launch {
            try {
                val result = block(activeClient)
                current = result.proposal
                statusMessage = result.message
                editing = false
                onUpdated(result.proposal)
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                error = description(e)
            } finally {
                busy = false
            }
        }
    }

    val shape = RoundedCornerShape(10.dp)
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = shape,
        color = colors.surfaceContainerHigh,
        border = BorderStroke(1.dp, borderColor),
    ) {
        Column(
            Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            FlowRow(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
                itemVerticalAlignment = Alignment.CenterVertically,
            ) {
                WorkRulePill(
                    label = current.operationLabel,
                    container = opContainer,
                    content = opOnContainer,
                )
                WorkRulePill(
                    label = current.resolvedScopeLabel,
                    container = tokens.chipContainer,
                    content = colors.onSurfaceVariant,
                )
                current.statusLabel?.let { label ->
                    val (badgeBg, badgeFg) = when (current.status) {
                        "confirmed" -> tokens.successContainer to tokens.onSuccessContainer
                        "reverted" -> tokens.warningContainer to tokens.onWarningContainer
                        else -> colors.surfaceVariant to colors.onSurfaceVariant
                    }
                    WorkRulePill(label = label, container = badgeBg, content = badgeFg)
                }
            }

            if (busy) {
                LinearProgressIndicator(Modifier.fillMaxWidth())
            }

            if (editing && current.status == "pending") {
                OutlinedTextField(
                    value = draftText,
                    onValueChange = { draftText = it },
                    modifier = Modifier.fillMaxWidth(),
                    label = { Text("ルール文面") },
                    minLines = 2,
                    maxLines = 6,
                    enabled = !busy,
                )
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(
                        "適用範囲",
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.onSurfaceVariant,
                    )
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        workRuleScopeOptions.forEach { (kind, label) ->
                            FilterChip(
                                selected = draftScopeKind == kind,
                                onClick = { draftScopeKind = kind },
                                enabled = !busy,
                                label = { Text(label, maxLines = 1) },
                                colors = FilterChipDefaults.filterChipColors(
                                    selectedContainerColor = tokens.chipSelectedContainer,
                                    selectedLabelColor = tokens.onChipSelectedContainer,
                                ),
                            )
                        }
                    }
                }
                if (draftScopeKind == "file_type") {
                    OutlinedTextField(
                        value = draftFileType,
                        onValueChange = { draftFileType = it },
                        modifier = Modifier.fillMaxWidth(),
                        singleLine = true,
                        label = { Text("ファイル種別") },
                        enabled = !busy,
                    )
                } else if (draftScopeKind == "work_type") {
                    OutlinedTextField(
                        value = draftWorkType,
                        onValueChange = { draftWorkType = it },
                        modifier = Modifier.fillMaxWidth(),
                        singleLine = true,
                        label = { Text("作業種別") },
                        enabled = !busy,
                    )
                }
                OutlinedTextField(
                    value = draftStoragePath,
                    onValueChange = { draftStoragePath = it },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("保存先フォルダ（任意）") },
                    enabled = !busy,
                )
                FlowRow(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                    itemVerticalAlignment = Alignment.CenterVertically,
                ) {
                    val canConfirmEdit = !busy && online && (draftText.trim().isNotEmpty() || current.operation == "delete")
                    Button(
                        onClick = {
                            val trimmed = draftText.trim()
                            runAction { active ->
                                WorkRuleApi.confirm(
                                    active,
                                    current,
                                    WorkRuleConfirmRequest(
                                        ruleText = trimmed.takeIf { it.isNotEmpty() },
                                        scopeKind = draftScopeKind,
                                        projectId = current.projectId.takeIf { draftScopeKind == "project" },
                                        fileType = draftFileType.trim().takeIf { draftScopeKind == "file_type" && it.isNotEmpty() },
                                        workType = draftWorkType.trim().takeIf { draftScopeKind == "work_type" && it.isNotEmpty() },
                                        storagePath = draftStoragePath.trim().takeIf { it.isNotEmpty() },
                                    ),
                                )
                            }
                        },
                        enabled = canConfirmEdit,
                        colors = ButtonDefaults.buttonColors(
                            containerColor = tokens.actionContainer,
                            contentColor = tokens.onActionContainer,
                        ),
                    ) {
                        Text("この内容で確定")
                    }
                    TextButton(
                        onClick = {
                            editing = false
                            error = null
                        },
                        enabled = !busy,
                    ) {
                        Text("キャンセル")
                    }
                }
            } else {
                if (!current.previousRuleText.isNullOrBlank()) {
                    Column(
                        Modifier.fillMaxWidth()
                            .background(colors.surfaceVariant.copy(alpha = .5f), RoundedCornerShape(6.dp))
                            .border(1.dp, colors.outlineVariant, RoundedCornerShape(6.dp))
                            .padding(horizontal = 10.dp, vertical = 6.dp),
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        Text(
                            if (current.operation == "delete") "削除対象" else "変更前",
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.onSurfaceVariant,
                        )
                        SelectionContainer {
                            Text(
                                current.previousRuleText.orEmpty(),
                                style = MaterialTheme.typography.bodySmall.copy(lineHeight = 18.sp),
                                color = colors.onSurfaceVariant,
                            )
                        }
                    }
                }

                if (current.ruleText.isNotBlank()) {
                    SelectionContainer {
                        Text(
                            current.ruleText,
                            style = MaterialTheme.typography.bodyMedium.copy(
                                lineHeight = 20.sp,
                                fontWeight = FontWeight.Medium,
                            ),
                            color = colors.onSurface,
                        )
                    }
                }

                if (!current.conflictSummary.isNullOrBlank()) {
                    WorkRuleCallout(
                        title = "変更・統合の理由",
                        body = current.conflictSummary.orEmpty(),
                        container = tokens.infoContainer.copy(alpha = .6f),
                        content = tokens.onInfoContainer,
                    )
                }

                if (!current.ambiguityNote.isNullOrBlank()) {
                    WorkRuleCallout(
                        title = "確認ポイント",
                        body = current.ambiguityNote.orEmpty(),
                        container = tokens.warningContainer.copy(alpha = .75f),
                        content = tokens.onWarningContainer,
                    )
                }

                if (!current.storagePath.isNullOrBlank()) {
                    Text(
                        "保存先: ${current.storagePath}",
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.onSurfaceVariant,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }

                when (current.status) {
                    "pending" -> {
                        FlowRow(
                            Modifier.fillMaxWidth().padding(top = 2.dp),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalArrangement = Arrangement.spacedBy(6.dp),
                            itemVerticalAlignment = Alignment.CenterVertically,
                        ) {
                            Button(
                                onClick = { runAction { active -> WorkRuleApi.confirm(active, current) } },
                                enabled = !busy && online,
                                contentPadding = PaddingValues(horizontal = 16.dp, vertical = 8.dp),
                                modifier = Modifier.heightIn(min = 40.dp),
                                colors = ButtonDefaults.buttonColors(
                                    containerColor = tokens.actionContainer,
                                    contentColor = tokens.onActionContainer,
                                ),
                            ) {
                                Text("はい")
                            }
                            OutlinedButton(
                                onClick = { runAction { active -> WorkRuleApi.reject(active, current) } },
                                enabled = !busy && online,
                                contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
                                modifier = Modifier.heightIn(min = 40.dp),
                            ) {
                                Text("いいえ")
                            }
                            TextButton(
                                onClick = {
                                    draftText = current.ruleText
                                    draftScopeKind = current.scopeKind
                                    draftFileType = current.fileType.orEmpty()
                                    draftWorkType = current.workType.orEmpty()
                                    draftStoragePath = current.storagePath.orEmpty()
                                    error = null
                                    editing = true
                                },
                                enabled = !busy && online,
                                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 8.dp),
                                modifier = Modifier.heightIn(min = 40.dp),
                            ) {
                                Text("文面を直す")
                            }
                        }
                    }

                    "confirmed" -> {
                        val confirmLine = current.confirmationText?.takeIf { it.isNotBlank() }
                            ?: statusMessage?.takeIf { it.isNotBlank() }
                            ?: "ルールを確定しました。"
                        FlowRow(
                            Modifier.fillMaxWidth()
                                .background(tokens.successContainer.copy(alpha = .75f), RoundedCornerShape(6.dp))
                                .padding(horizontal = 10.dp, vertical = 7.dp),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalArrangement = Arrangement.spacedBy(6.dp),
                            itemVerticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                confirmLine,
                                style = MaterialTheme.typography.bodySmall,
                                color = tokens.onSuccessContainer,
                            )
                            if (current.canUndo) {
                                OutlinedButton(
                                    onClick = { runAction { active -> WorkRuleApi.undo(active, current) } },
                                    enabled = !busy && online,
                                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                                    modifier = Modifier.heightIn(min = 36.dp),
                                ) {
                                    Text("元に戻す", style = MaterialTheme.typography.labelMedium, maxLines = 1)
                                }
                            }
                        }
                    }

                    "rejected" -> {
                        Text(
                            statusMessage?.takeIf { it.isNotBlank() } ?: "このルールは見送りました（保存していません）。",
                            style = MaterialTheme.typography.bodySmall,
                            color = colors.onSurfaceVariant,
                        )
                    }

                    "reverted" -> {
                        Text(
                            statusMessage?.takeIf { it.isNotBlank() } ?: "直前のルール変更を元に戻しました。",
                            style = MaterialTheme.typography.bodySmall,
                            color = colors.onSurfaceVariant,
                        )
                    }
                }
            }

            error?.let { message ->
                Text(
                    message,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    style = MaterialTheme.typography.bodySmall,
                    color = colors.error,
                )
            }
        }
    }
}

@Composable
private fun WorkRulePill(label: String, container: Color, content: Color) {
    Text(
        text = label,
        modifier = Modifier
            .background(container, RoundedCornerShape(6.dp))
            .padding(horizontal = 8.dp, vertical = 3.dp),
        style = MaterialTheme.typography.labelSmall.copy(fontWeight = FontWeight.SemiBold),
        color = content,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
    )
}

@Composable
private fun WorkRuleCallout(title: String, body: String, container: Color, content: Color) {
    Column(
        Modifier.fillMaxWidth()
            .background(container, RoundedCornerShape(6.dp))
            .padding(horizontal = 10.dp, vertical = 6.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Text(
            title,
            style = MaterialTheme.typography.labelSmall.copy(fontWeight = FontWeight.SemiBold),
            color = content,
        )
        Text(
            body,
            style = MaterialTheme.typography.bodySmall.copy(lineHeight = 18.sp),
            color = content,
        )
    }
}
