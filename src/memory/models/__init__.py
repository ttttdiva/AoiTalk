"""Database models for conversation memory management

ドメイン別モジュールに分割したモデルパッケージ。公開APIは従来どおり
``from src.memory.models import <Model>`` で全モデル名を提供する。
"""

from sqlalchemy.orm import configure_mappers

from .base import Base
# edition:personal begin integrations
from .contact_media import ContactMediaAsset, ContactMediaShare
# edition:personal end integrations
from .docs_album import DocsAlbumAsset, DocsAlbumCover, DocsAlbumImport, DocsAlbumItem
# edition:personal begin personal
from .personal_draft import PersonalDraftEvent
# edition:personal end personal
# edition:personal begin personal
from .personal_reminder import PersonalReminderEvent
# edition:personal end personal
# edition:personal begin personal
from .personal_finance_receipt import PersonalFinanceReceiptCandidate
# edition:personal end personal
from .task_api_receipts import TaskApiOperationReceipt
from .auth_handoff import (
    AuthHandoffClientTransaction,
    AuthHandoffRateLimit,
    AuthHandoffTransaction,
)
from .daily_capture import DocsDailyCapture
from .agent_automation import (
    AgentAutomationEvent, AgentActionPolicy, AgentActionPolicyRevision,
    AGENT_AUTOMATION_EVENT_ACTOR_KINDS, AGENT_ACTION_POLICY_STATES,
)
# edition:personal begin voice
from .telephony import (
    TelephonyRoute, TelephonyCall, TELEPHONY_ROUTE_STATES,
    TELEPHONY_CALL_STATES, TELEPHONY_FALLBACK_MODES,
)
# edition:personal end voice
from .conversations import (
    ConversationSession,
    AgentExecutionBinding,
    ConversationParticipant,
    ConversationMessage,
    ConversationArchive,
    ConversationHistory,
    public_session_context,
    _session_iso,
)
# edition:personal begin media
from .generated_media import GeneratedMedia
# edition:personal end media
from .audit import ContentDeletionEvent
from .agent_runs import (
    AgentRun,
    AgentRunEvent,
    AgentRunToolCall,
)
from .chats import ChatAsk, ChatDecision, ChatDelivery, ChatInput, ChatMade, ChatMember, ChatTurn, DayEffect, DayEntry, LibrarianReadMessage
from .kanban import CardSkill, KanbanCard
from .agent_work import (
    AGENT_WORK_ACTOR_KINDS,
    AGENT_WORK_ITEM_STATES,
    AGENT_WORK_OUTCOME_CLASSES,
    AGENT_WORK_STATES,
    AgentWorkEvent,
    AgentWorkItem,
)
from .agent_identity import (
    AGENT_STATES,
    AGENT_ASSIGNMENT_STATES,
    AGENT_SPACE_ASSIGNMENT_KINDS,
    AGENT_PROJECT_ROLES,
    AGENT_TASK_ASSIGNMENT_ROLES,
    PERSONA_OPERATOR_ROLES,
    AUTONOMY_LEVELS,
    EMPLOYMENT_STATES,
    Organization,
    OrganizationSettings,
    Agent,
    AgentRevision,
    AgentOrganizationProfile,
    AgentSpaceAssignment,
    AgentProjectGrant,
    AgentTaskAssignment,
    PersonaOperatorAssignment,
)
from .skill_learning import (
    SkillProposal,
    SkillSuggestionCandidate,
    SkillSuggestionState,
)
from .users import (
    User,
    ExternalIdentityBinding,
    ScopedMemoryPrincipal,
    LongLivedApiToken,
    # edition:personal begin sns
    UserXCookieCredential,
    # edition:personal end sns
    WebUILoginLog,
    AppConfigSetting,
    FileExplorerBookmark,
    FileExplorerLauncher,
    GoogleCalendarConnection,
    WebexConnection,
    WebexSpaceSelection,
    Feedback,
)
from .automation_platform import AutomationDefinition, AutomationRun as PlatformAutomationRun
from .automation import HeartbeatRunState
from .heartbeat_history import (
    HEARTBEAT_HISTORY_STATUSES,
    HeartbeatHistoryEntry,
    HeartbeatRunHistory,
    HeartbeatRunRecord,
)
from .enterprise import EnterpriseBootstrapState
# edition:personal begin media
from .spotify import (
    SpotifyActivityLog,
    SpotifySessionSummary,
)
# edition:personal end media
from .projects import (
    Space,
    Project,
    ProjectKnowledgeRef,
    ProjectOverview,
    ProjectOverviewRefreshJob,
    ContextMemory,
    ContextMemoryAudit,
    ScopedMemoryJob,
    DreamingMemoryState,
    DreamingMemoryRun,
    MemoryMaintenanceRun,
    ProjectMember,
    ProjectQaEntry,
    ProjectJoinRequest,
)
from .knowledge_capture import (
    DEFAULT_KNOWLEDGE_CAPTURE_MODE,
    KNOWLEDGE_CAPTURE_CANDIDATE_STATES,
    KNOWLEDGE_CAPTURE_CANDIDATE_TERMINAL_STATES,
    KNOWLEDGE_CAPTURE_MODES,
    KNOWLEDGE_CAPTURE_QUEUED_STATE,
    KNOWLEDGE_CAPTURE_QUESTION_STATES,
    KNOWLEDGE_CAPTURE_QUESTION_TERMINAL_STATES,
    MAX_KNOWLEDGE_CAPTURE_QUESTION_ROUNDS,
    KnowledgeCaptureCandidate,
    KnowledgeCaptureQuestion,
    ProjectKnowledgeCaptureSetting,
    normalize_knowledge_capture_mode,
    normalize_candidate_state,
    validate_candidate_transition,
    validate_question_transition,
)
from .meeting_processing import MeetingProcessingJob
from .workspace_files import (
    WorkspaceFileEntry, WorkspaceFileRootObservation, WORKSPACE_FILE_SCOPES, WORKSPACE_FILE_STATUSES,
)
# edition:personal begin personal
from .personal_ledger import (
    PERSONAL_LEDGER_ACTOR_KINDS,
    PERSONAL_LEDGER_ENTRY_TYPES,
    PERSONAL_LEDGER_KINDS,
    PERSONAL_LEDGER_USER_ONLY_ENTRY_TYPES,
    PersonalLedgerEntry,
)
# edition:personal end personal
# edition:personal begin personal
from .personal_career import (
    PersonalCareerProfileConfirmation,
    PersonalCareerProfileVersion,
    PersonalCareerSource,
    PersonalCareerSourceSelection,
)
# edition:personal end personal
# edition:personal begin personal
from .personal_finance import (
    PersonalFinanceDataset,
    PersonalFinanceDatasetMember,
    PersonalFinanceEntry,
    PersonalFinanceImportBatch,
    PersonalFinanceImportDecision,
    PersonalFinanceImportRow,
)
# edition:personal end personal
from .records import (
    RecordTable,
    RecordField,
    RecordRow,
    RecordView,
    RecordAttachment,
    RecordEvent,
)
from .tasks import (
    LocalTask,
    TaskEvent,
    TaskExecutionSession,
    Task,
    ProjectSchedulePhase,
    TaskSchedulePlacement,
    TaskAssignee,
    TaskComment,
    TaskAttachment,
    TaskReference,
    TaskRelation,
    TaskActivity,
    TaskDependency,
    TaskRecurrenceRule,
    TaskRecurrenceScheduleSegment,
    TaskOccurrence,
    TimeEntry,
    Tag,
    TaskTag,
)
from .notifications import (
    ProjectNotificationSetting,
    NotificationDelivery,
    WebPushSubscription,
    ConversationNotificationMute,
)
from .docs_agent import (
    DocsAuthorityState, DocsLibraryRevision, DocsIndexQueue, DocsReadLease,
    DocsEditReadSession,
    DocsMutationReceipt, DocsCoverageRun,
)
from .knowledge import (
    ClipIngestReceipt,
    DocsClipIngestJob,
    DocsClipIngestKey,
    DocsCandidate,
    KnowledgeAiSuggestion,
    KnowledgeAttachment,
    KnowledgeEdge,
    KnowledgeField,
    KnowledgeFieldValue,
    KnowledgeImportItem,
    KnowledgeImportJob,
    KnowledgeNode,
    KnowledgeNodeShare,
    KnowledgeNodePlacement,
    KnowledgeNodeSupertag,
    KnowledgeRevision,
    KnowledgeSavedView,
    KnowledgeSearchIndex,
    KnowledgeSource,
    KnowledgeSourcePermission,
    KnowledgeDocument,
    KnowledgeChunk,
    KnowledgeLink,
    KnowledgeAnnotation,
    KnowledgeEditEvent,
    KnowledgeSupertag,
    KnowledgeSupertagField,
    DocsLibrary,
    KnowledgeWorkspace,
)
from .remote import (
    RemoteServerProfile,
)
# edition:personal begin free-team
from .free_team import (
    CreditAllowancePool,
    CreditAllowanceReservation,
    FreeTeamCandidateModel,
    FreeTeamCredentialProfile,
    FreeTeamGeminiCreditEvidence,
    FreeTeamQuotaPool,
    FreeTeamReservation,
)
# edition:personal end free-team
# edition:personal begin voice
from .yomi import YomiDictionaryEntry, YomiDictionarySync, YomiUnresolvedCandidate
# edition:personal end voice
from .apps import (
    App,
    AppArtifact,
    AppGrant,
    AppJob,
    AppRelease,
    AppTarget,
    ProjectApp,
    TaskAppLink,
)
from .app_actions import (
    APP_ACTION_DISPATCH_STATES,
    APP_ACTION_MODES,
    APP_ACTION_PROCESS_STATES,
    APP_ACTION_READINESS_STATES,
    APP_ACTION_RUN_STATUSES,
    AppActionRun,
    AppRuntimeActivation,
)
from .managed_tools import (
    MANAGED_TOOL_RUNTIMES,
    MANAGED_TOOL_STATUSES,
    ManagedToolLineage,
    ManagedToolRevision,
    ManagedToolObservation,
    ManagedToolPromotionAudit,
    ManagedScriptLineage,
    ManagedScriptRevision,
    ManagedScriptObservation,
    ManagedScriptPromotionAudit,
    ManagedTool,
)
from .project_storage_operations import ProjectStorageOperation
from .operations import (
    ExternalConnection,
    ArtifactVersion,
    EngagementOpportunity,
    Opportunity,
    OpportunityEvaluation,
    Evaluation,
    ApplicationDraft,
    ExternalAction,
    ExternalActionApproval,
    ActionApproval,
    ExternalActionAttempt,
    ActionAttempt,
    ExternalActionReceipt,
    ActionReceipt,
    OperationEvent,
    TimelineEvent,
    # edition:personal begin crowdworks
    CrowdWorksScanItem,
    # edition:personal end crowdworks
)
# edition:personal begin sns
from .media_operations import (
    MEDIA_PLATFORM_VALUES,
    MediaPlatform,
    Persona,
    PersonaRevision,
    PersonaResource,
    PersonaIntakeSlot,
)
from .media_operations_setup import (
    DRAFT_FACT_STATE_VALUES,
    PLATFORM_CAPABILITY_STATUS_VALUES,
    PLATFORM_CREDENTIAL_STATUS_VALUES,
    DraftFactState,
    PlatformCapabilityStatus,
    PlatformCredentialStatus,
    PlatformAccount,
    PlatformAccountRevision,
)
from .media_operations_credentials import (
    MEDIA_CREDENTIAL_AUDIT_EVENTS,
    MEDIA_CREDENTIAL_CAPABILITY_VALUES,
    MEDIA_CREDENTIAL_CONNECTION_TYPES,
    MEDIA_CREDENTIAL_STATUSES,
    MediaCredentialConnectionType,
    MediaCredentialStatus,
    MediaPlatformCredential,
    MediaPlatformCredentialAuditEvent,
    MediaPlatformOAuthRequest,
    media_credential_state_hash,
)
from .media_provider_capability import (
    MEDIA_PROVIDER_CAPABILITY_ACCOUNT_ELIGIBILITY,
    MEDIA_PROVIDER_CAPABILITY_OPERATIONS,
    MEDIA_PROVIDER_CAPABILITY_STATUSES,
    MediaCapabilitySnapshot,
    MediaProviderCapabilitySnapshot,
    ProviderCapabilitySnapshot,
)
from .media_operations_research import (
    RESEARCH_FINDING_KIND_VALUES,
    ResearchFindingKind,
    ResearchRoutine,
    ResearchRoutineRevision,
    ResearchRun,
    ResearchFinding,
    ResearchFindingEvidence,
    EditorialProgram,
    EditorialProgramRevision,
    ContentItem,
    ResearchCandidate,
    RESEARCH_CANDIDATE_STATUS_VALUES,
    RESEARCH_CANDIDATE_DECISION_EVENT_VALUES,
    RESEARCH_CANDIDATE_DECISION_ACTOR_TYPES,
    ResearchCandidateDecision,
    ContentItemFinding,
    ContentItemStockDecision,
)
from .media_operations_generation import (
    GENERATION_WORKSPACE_STATUS_VALUES,
    CREATIVE_RECIPE_TYPE_VALUES,
    GENERATION_PLAN_STATUS_VALUES,
    GENERATION_RUN_INTENT_STATUS_VALUES,
    GENERATION_RUN_STATUS_VALUES,
    GenerationWorkspaceStatus,
    CreativeRecipeType,
    GenerationPlanStatus,
    GenerationRunIntentStatus,
    GenerationRunStatus,
    GenerationWorkspace,
    CreativeRecipe,
    CreativeRecipeRevision,
    GenerationPlan,
    GenerationRunIntent,
    GenerationRun,
    GenerationRunObservation,
    GenerationOutput,
    GenerationOutputSelection,
)
from .media_assets import MediaAssetRevision
from .media_browser_preparation import MediaBrowserPreparation
from .media_operations_content import (
    CONTENT_VARIANT_PLATFORM_VALUES,
    ContentVariantPlatform,
    QA_ASSESSMENT_RESULT_VALUES,
    QAAssessmentResult,
    RIGHTS_ASSESSMENT_RESULT_VALUES,
    RightsAssessmentResult,
    ContentVariant,
    ContentVariantRevision,
    QAAssessment,
    RightsAssessment,
)
# edition:personal end sns
from .verification import (
    VERIFICATION_ARTIFACT_CLEANUP_STATUSES,
    VERIFICATION_CLEANUP_ITEM_STATUSES,
    VERIFICATION_CLEANUP_STATUSES,
    VERIFICATION_PROVENANCE_SCHEMA_VERSION,
    VERIFICATION_RUN_STATUSES,
    VerificationArtifactProvenance,
    VerificationCleanupItem,
    VerificationCleanupRun,
    VerificationRun,
)
# ECC's Character table shares this Base but lives in ``src.models`` for
# historical reasons.  Import it before final mapper configuration so the
# optional Agent -> Character foreign key is present in full metadata.  The
# guarded import keeps the legacy direct ``src.models.ecc_models`` bootstrap
# cycle safe: that module may still be defining Character at this point.
try:  # pragma: no cover - import order depends on the entry point
    from ...models.ecc_models import Character  # noqa: F401
except (ImportError, AttributeError):
    # ``src.models.ecc_models`` may be the module currently importing us.  It
    # will finish defining Character immediately after this package returns;
    # avoid publishing a misleading ``Character = None`` sentinel.
    pass
from .app_repositories import AppRepository, AppRepositoryParent
from .app_external_work import AppExternalWork
configure_mappers()


def __getattr__(name):
    """Lazily expose ECC Character after an import-order cycle."""

    if name in {"AgentJob", "AgentJobArtifact", "AgentJobDelivery", "AgentJobEvent", "AgentMemory", "TaskJobLink", "AgentJobDocsNode", "ModelPriorityRule"}:
        from src.jobs import models as job_models
        value = getattr(job_models, name)
        globals()[name] = value
        return value
    if name == "Character":
        from ...models.ecc_models import Character as _Character

        globals()[name] = _Character
        return _Character
    raise AttributeError(name)

__all__ = [
    "AutomationDefinition", "PlatformAutomationRun",
    "AgentJob", "AgentJobArtifact", "AgentJobDelivery", "AgentJobEvent", "AgentMemory", "TaskJobLink", "AgentJobDocsNode", "ModelPriorityRule",
    "DocsAuthorityState", "DocsLibraryRevision", "DocsIndexQueue", "DocsReadLease",
    "DocsEditReadSession",
    "DocsMutationReceipt", "DocsCoverageRun",
    "AgentAutomationEvent", "AgentActionPolicy", "AgentActionPolicyRevision",
    "TelephonyRoute", "TelephonyCall",
    "AGENT_AUTOMATION_EVENT_ACTOR_KINDS", "AGENT_ACTION_POLICY_STATES",

    "TELEPHONY_ROUTE_STATES", "TELEPHONY_CALL_STATES", "TELEPHONY_FALLBACK_MODES",
    "Organization",
    "OrganizationSettings",
    "Agent",
    "AgentRevision",
    "AgentOrganizationProfile",
    "AgentSpaceAssignment",
    "AgentProjectGrant",
    "AgentTaskAssignment",
    "PersonaOperatorAssignment",
    "AGENT_STATES",
    "AGENT_ASSIGNMENT_STATES",
    "AGENT_SPACE_ASSIGNMENT_KINDS",
    "AGENT_PROJECT_ROLES",
    "AGENT_TASK_ASSIGNMENT_ROLES",
    "PERSONA_OPERATOR_ROLES",
    "AUTONOMY_LEVELS",
    "EMPLOYMENT_STATES",
    "AgentRun",
    "CardSkill",
    "ChatAsk",
    "ChatDecision",
    "ChatDelivery",
    "ChatInput",
    "ChatMade",
    "ChatMember",
    "ChatTurn",
    "DayEffect",
    "DayEntry",
    "LibrarianReadMessage",
    "KanbanCard",
    "AgentRunEvent",
    "AgentRunToolCall",
    "AgentWorkItem",
    "AgentWorkEvent",
    "AGENT_WORK_STATES",
    "AGENT_WORK_ITEM_STATES",
    "AGENT_WORK_OUTCOME_CLASSES",
    "AGENT_WORK_ACTOR_KINDS",
    "SkillProposal",
    "SkillSuggestionCandidate",
    "SkillSuggestionState",
    "AppConfigSetting",
    "Base",
    "AuthHandoffClientTransaction",
    "AuthHandoffRateLimit",
    "AuthHandoffTransaction",
    "ContextMemory",
    "ContextMemoryAudit",
    "DreamingMemoryState",
    "DreamingMemoryRun",
    "MemoryMaintenanceRun",
    "ConversationArchive",
    "ConversationHistory",
    "ConversationMessage",
    # edition:personal begin media
    "GeneratedMedia",
    # edition:personal end media
    "ContentDeletionEvent",
    "ConversationParticipant",
    "ConversationSession",
    "AgentExecutionBinding",
    "public_session_context",
    "Feedback",
    "EnterpriseBootstrapState",
    "FileExplorerBookmark",
    "FileExplorerLauncher",
    # edition:personal begin free-team
    "CreditAllowancePool",
    "CreditAllowanceReservation",
    # edition:personal end free-team
    # edition:personal begin free-team
    "FreeTeamCandidateModel",
    "FreeTeamCredentialProfile",
    "FreeTeamQuotaPool",
    "FreeTeamReservation",
    # edition:personal end free-team
    "GoogleCalendarConnection",
    "HeartbeatRunState",
    
    
    
    "HeartbeatRunHistory",
    "HeartbeatRunRecord",
    "HeartbeatHistoryEntry",
    "HEARTBEAT_HISTORY_STATUSES",
    "KnowledgeAnnotation",
    "ClipIngestReceipt",
    "DocsClipIngestJob",
    "DocsClipIngestKey",
    "DocsDailyCapture",
    "DocsCandidate",
    "KnowledgeAiSuggestion",
    "KnowledgeAttachment",
    "KnowledgeChunk",
    "KnowledgeDocument",
    "KnowledgeEdge",
    "KnowledgeEditEvent",
    "KnowledgeField",
    "KnowledgeFieldValue",
    "KnowledgeImportItem",
    "KnowledgeImportJob",
    "KnowledgeLink",
    "KnowledgeNode",
    "KnowledgeNodeShare",
    "KnowledgeNodePlacement",
    "KnowledgeNodeSupertag",
    "KnowledgeRevision",
    "KnowledgeSavedView",
    "KnowledgeSearchIndex",
    "KnowledgeSource",
    "KnowledgeSourcePermission",
    "KnowledgeSupertag",
    "KnowledgeSupertagField",
    "DocsLibrary",
    "DocsAlbumAsset",
    "DocsAlbumCover",
    "DocsAlbumImport",
    "DocsAlbumItem",
    "KnowledgeWorkspace",
    "LocalTask",
    "LongLivedApiToken",
    "NotificationDelivery",
    "WebPushSubscription",
    "Project",
    "ProjectOverview",
    "ProjectOverviewRefreshJob",
    "ProjectJoinRequest",
    "ProjectKnowledgeCaptureSetting",
    "KnowledgeCaptureCandidate",
    "KnowledgeCaptureQuestion",
    "KNOWLEDGE_CAPTURE_MODES",
    "KNOWLEDGE_CAPTURE_QUEUED_STATE",
    "DEFAULT_KNOWLEDGE_CAPTURE_MODE",
    "KNOWLEDGE_CAPTURE_CANDIDATE_STATES",
    "KNOWLEDGE_CAPTURE_CANDIDATE_TERMINAL_STATES",
    "KNOWLEDGE_CAPTURE_QUESTION_STATES",
    "KNOWLEDGE_CAPTURE_QUESTION_TERMINAL_STATES",
    "MAX_KNOWLEDGE_CAPTURE_QUESTION_ROUNDS",
    "normalize_knowledge_capture_mode",
    "normalize_candidate_state",
    "validate_candidate_transition",
    "validate_question_transition",
    "MeetingProcessingJob",
    "WorkspaceFileEntry",
    "WorkspaceFileRootObservation",
    "WORKSPACE_FILE_SCOPES",
    "WORKSPACE_FILE_STATUSES",
    "ProjectMember",
    "ProjectNotificationSetting",
    "ProjectQaEntry",
    # edition:personal begin personal
    "PERSONAL_LEDGER_ACTOR_KINDS",
    "PERSONAL_LEDGER_ENTRY_TYPES",
    "PERSONAL_LEDGER_KINDS",
    "PERSONAL_LEDGER_USER_ONLY_ENTRY_TYPES",
    "PersonalLedgerEntry",
    "PersonalCareerProfileConfirmation",
    "PersonalCareerProfileVersion",
    "PersonalCareerSource",
    "PersonalCareerSourceSelection",
    "PersonalFinanceDataset",
    "PersonalFinanceDatasetMember",
    "PersonalFinanceEntry",
    "PersonalFinanceImportBatch",
    "PersonalFinanceImportDecision",
    "PersonalFinanceImportRow",
    "PersonalFinanceReceiptCandidate",
    # edition:personal end personal
    "RecordAttachment",
    "RecordEvent",
    "RecordField",
    "RecordRow",
    "RecordTable",
    "RecordView",
    "RemoteServerProfile",
    "Space",
    "ScopedMemoryJob",
    # edition:personal begin media
    "SpotifyActivityLog",
    "SpotifySessionSummary",
    # edition:personal end media
    "Tag",
    "Task",
    "ProjectSchedulePhase",
    "TaskSchedulePlacement",
    "TaskActivity",
    "TaskAssignee",
    "TaskAttachment",
    "TaskReference",
    "TaskRelation",
    "TaskComment",
    "TaskDependency",
    "TaskEvent",
    "TaskExecutionSession",
    "TaskOccurrence",
    "TaskRecurrenceRule",
    "TaskRecurrenceScheduleSegment",
    "TaskTag",
    "TimeEntry",
    "User",
    "ExternalIdentityBinding",
    "ScopedMemoryPrincipal",
    # edition:personal begin sns
    "UserXCookieCredential",
    # edition:personal end sns
    "WebexConnection",
    "WebexSpaceSelection",
    "WebUILoginLog",
    # edition:personal begin voice
    "YomiDictionaryEntry",
    "YomiDictionarySync",
    "YomiUnresolvedCandidate",
    # edition:personal end voice
    "App",
    "AppArtifact",
    "AppGrant",
    "AppJob",
    "AppRelease",
    "AppTarget",
    "APP_ACTION_DISPATCH_STATES",
    "APP_ACTION_MODES",
    "APP_ACTION_PROCESS_STATES",
    "APP_ACTION_READINESS_STATES",
    "APP_ACTION_RUN_STATUSES",
    "AppActionRun",
    "AppRuntimeActivation",
    "ProjectApp",
    "TaskAppLink",
    "MANAGED_TOOL_RUNTIMES",
    "MANAGED_TOOL_STATUSES",
    "ManagedToolLineage",
    "ManagedToolRevision",
    "ManagedToolObservation",
    "ManagedToolPromotionAudit",
    "ManagedScriptLineage",
    "ManagedScriptRevision",
    "ManagedScriptObservation",
    "ManagedScriptPromotionAudit",
    "ManagedTool",
    "ProjectStorageOperation",
    "ExternalConnection",
    "ArtifactVersion",
    "EngagementOpportunity",
    "Opportunity",
    "OpportunityEvaluation",
    "Evaluation",
    "ApplicationDraft",
    "ExternalAction",
    "ExternalActionApproval",
    "ActionApproval",
    "ExternalActionAttempt",
    "ActionAttempt",
    "ExternalActionReceipt",
    "ActionReceipt",
    "OperationEvent",
    "TimelineEvent",
    # edition:personal begin crowdworks
    "CrowdWorksScanItem",
    # edition:personal end crowdworks
    # edition:personal begin sns
    "MEDIA_PLATFORM_VALUES",
    "MediaPlatform",
    "Persona",
    "PersonaRevision",
    "PersonaResource",
    "PersonaIntakeSlot",
    "DRAFT_FACT_STATE_VALUES",
    "PLATFORM_CAPABILITY_STATUS_VALUES",
    "PLATFORM_CREDENTIAL_STATUS_VALUES",
    "DraftFactState",
    "PlatformCapabilityStatus",
    "PlatformCredentialStatus",
    
    "PlatformAccount",
    "PlatformAccountRevision",
    "MEDIA_CREDENTIAL_AUDIT_EVENTS",
    "MEDIA_CREDENTIAL_CAPABILITY_VALUES",
    "MEDIA_CREDENTIAL_CONNECTION_TYPES",
    "MEDIA_CREDENTIAL_STATUSES",
    "MediaCredentialConnectionType",
    "MediaCredentialStatus",
    "MediaPlatformCredential",
    "MediaPlatformCredentialAuditEvent",
    "MediaPlatformOAuthRequest",
    "media_credential_state_hash",
    "MEDIA_PROVIDER_CAPABILITY_ACCOUNT_ELIGIBILITY",
    "MEDIA_PROVIDER_CAPABILITY_OPERATIONS",
    "MEDIA_PROVIDER_CAPABILITY_STATUSES",
    "MediaCapabilitySnapshot",
    "MediaProviderCapabilitySnapshot",
    "ProviderCapabilitySnapshot",
    
    "RESEARCH_FINDING_KIND_VALUES",
    "ResearchFindingKind",
    "ResearchRoutine",
    "ResearchRoutineRevision",
    "ResearchRun",
    "ResearchFinding",
    "ResearchFindingEvidence",
    "ResearchCandidate",
    "ResearchCandidateDecision",
    "RESEARCH_CANDIDATE_STATUS_VALUES",
    "RESEARCH_CANDIDATE_DECISION_EVENT_VALUES",
    "RESEARCH_CANDIDATE_DECISION_ACTOR_TYPES",
    "EditorialProgram",
    "EditorialProgramRevision",
    "ContentItem",
    "ContentItemFinding",
    "ContentItemStockDecision",
    "GENERATION_WORKSPACE_STATUS_VALUES",
    "CREATIVE_RECIPE_TYPE_VALUES",
    "GENERATION_PLAN_STATUS_VALUES",
    "GENERATION_RUN_INTENT_STATUS_VALUES",
    "GENERATION_RUN_STATUS_VALUES",
    "GenerationWorkspaceStatus",
    "CreativeRecipeType",
    "GenerationPlanStatus",
    "GenerationRunIntentStatus",
    "GenerationRunStatus",
    "GenerationWorkspace",
    "CreativeRecipe",
    "CreativeRecipeRevision",
    "GenerationPlan",
    "GenerationRunIntent",
    "GenerationRun",
    "GenerationRunObservation",
    "GenerationOutput",
    "MediaAssetRevision",
    "GenerationOutputSelection",
    "CONTENT_VARIANT_PLATFORM_VALUES",
    "ContentVariantPlatform",
    "QA_ASSESSMENT_RESULT_VALUES",
    "QAAssessmentResult",
    "RIGHTS_ASSESSMENT_RESULT_VALUES",
    "RightsAssessmentResult",
    "ContentVariant",
    "ContentVariantRevision",
    "QAAssessment",
    "RightsAssessment",
    # edition:personal end sns
    
    
    
    
    
    
    
    
    
    
    
    
    
    
    
    "VERIFICATION_ARTIFACT_CLEANUP_STATUSES",
    "VERIFICATION_CLEANUP_ITEM_STATUSES",
    "VERIFICATION_CLEANUP_STATUSES",
    "VERIFICATION_PROVENANCE_SCHEMA_VERSION",
    "VERIFICATION_RUN_STATUSES",
    "VerificationArtifactProvenance",
    "VerificationCleanupItem",
    "VerificationCleanupRun",
    "VerificationRun",
]

# Direct import of src.jobs.models can reach this package while that module is
# still initialising. Register the tables when safe; __getattr__ handles that cycle.
import sys as _sys
if "src.jobs.models" not in _sys.modules:
    from src.jobs.models import AgentJob, AgentJobArtifact, AgentJobDelivery, AgentJobEvent, AgentMemory, TaskJobLink, AgentJobDocsNode

from .shared_resources import Resource, ResourceRequest, ResourceEvent

# edition:personal begin personal
from .health_drive import GoogleDriveHealthConnection, GoogleDriveHealthExport
# edition:personal end personal
# edition:personal begin personal
from .personal_health import (
    DEFAULT_HEALTH_ALLOWED_DOMAINS,
    PersonalHealthCheckup,
    PersonalHealthLog,
    PersonalHealthMeal,
    PersonalHealthPlan,
    PersonalHealthPreference,
    decrypt_health_payload,
    encrypt_health_payload,
    health_record_aad,
)
# edition:personal end personal
# edition:personal begin personal
from .personal_document_intake import (
    GoogleDriveDocumentConnection, GoogleDriveDocumentReceipt, PersonalDocumentFollowup,
)
# edition:personal end personal
# edition:personal begin personal
from .personal_clip_intake import (
    PersonalClipIntakeRecord, PersonalClipIntakeHint, PersonalPersonEntity,
)
# edition:personal end personal
