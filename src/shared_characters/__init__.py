"""共有キャラクター契約 (shared-characters/v1) — 41正本 / 73・86共用。"""

from .api_dto import (
    AdoptSnapshotRequest,
    CheckUpdateRequest,
    CheckUpdateResponse,
    RegisterSharedProfileRequest,
    RegisterSharedProfileResponse,
    error_body,
)
from .contract import (
    CONTRACT_VERSION,
    AdoptedSnapshot,
    LocalSnapshot,
    SharedCharacterHead,
    SharedCharacterListItem,
    SharedCharacterProfile,
    SharedCharacterRevision,
    SharedCharactersError,
    validate_shared_profile,
    verify_adopted_payload,
)
from .service import SharedCharacterService
from .store import (
    InMemorySharedCharacterStore,
    JsonFileSharedCharacterStore,
    SharedCharacterStore,
)

__all__ = [
    "CONTRACT_VERSION",
    "AdoptSnapshotRequest",
    "AdoptedSnapshot",
    "CheckUpdateRequest",
    "CheckUpdateResponse",
    "InMemorySharedCharacterStore",
    "JsonFileSharedCharacterStore",
    "LocalSnapshot",
    "RegisterSharedProfileRequest",
    "RegisterSharedProfileResponse",
    "SharedCharacterHead",
    "SharedCharacterListItem",
    "SharedCharacterProfile",
    "SharedCharacterRevision",
    "SharedCharacterService",
    "SharedCharacterStore",
    "SharedCharactersError",
    "error_body",
    "validate_shared_profile",
    "verify_adopted_payload",
]
