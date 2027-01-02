"""頻出依頼から作る個人スキルの提案と、その検知の記録。"""

import uuid
from datetime import datetime
from typing import Any, Dict

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID

from .base import Base, _encrypted_json_property


class SkillProposal(Base):
    """本人専用スキルを1つ作る提案。承認されるまでファイルは作らない。"""

    __tablename__ = "skill_proposals"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(String(200), nullable=False, index=True)
    target_name = Column(String(160), nullable=False, index=True)
    status = Column(String(16), nullable=False, default="pending", index=True)
    proposed_content = Column(JSON, nullable=False, default=dict)
    applied_hash = Column(String(64), nullable=True, index=True)
    _provenance = Column("provenance", Text, nullable=False, default="")
    provenance = _encrypted_json_property(
        "_provenance",
        "skill_proposals.provenance",
    )
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )
    applied_at = Column(DateTime, nullable=True)
    rejected_at = Column(DateTime, nullable=True)
    stale_at = Column(DateTime, nullable=True)
    rolled_back_at = Column(DateTime, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'applied', 'rejected', 'stale')",
            name="ck_skill_proposals_status",
        ),
    )

    def to_dict(self) -> Dict[str, Any]:
        def when(value: Any) -> Any:
            return value.isoformat() if value else None

        return {
            "id": str(self.id),
            "target_name": self.target_name,
            "status": self.status,
            "proposed_content": self.proposed_content or {},
            "provenance": self.provenance or {},
            "created_at": when(self.created_at),
            "updated_at": when(self.updated_at),
            "applied_at": when(self.applied_at),
            "rejected_at": when(self.rejected_at),
            "stale_at": when(self.stale_at),
            "rolled_back_at": when(self.rolled_back_at),
        }


class SkillSuggestionCandidate(Base):
    """頻出依頼の検知で一度扱った作業のまとまり。

    依頼の本文は持たず、まとまりの代表ベクトルと結果だけを残す。同じ作業を
    繰り返し提案しないため(却下・承認待ち・承認済みの抑制)に使う。
    """

    __tablename__ = "skill_suggestion_candidates"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(String(200), nullable=False, index=True)
    proposal_id = Column(
        UUID(as_uuid=True),
        ForeignKey("skill_proposals.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    outcome = Column(String(16), nullable=False)
    centroid = Column(Text, nullable=False)  # float32 の base64
    embedding_identity = Column(String(200), nullable=False)
    conversation_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        CheckConstraint(
            "outcome IN ('proposed', 'not_task', 'unsafe_draft')",
            name="ck_skill_suggestion_candidates_outcome",
        ),
    )


class SkillSuggestionState(Base):
    """利用者ごとの検知の設定と最後の結果。1日1回の実行と画面表示に使う。"""

    __tablename__ = "skill_suggestion_states"

    user_id = Column(String(200), primary_key=True)
    enabled = Column(Boolean, nullable=True)  # None は設置先の既定に従う
    scanned_at = Column(DateTime, nullable=True)
    status = Column(String(32), nullable=True)
    summary = Column(JSON, nullable=False, default=dict)