"""Private contact image assets and their independent sharing records."""
import uuid
from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, Index, text
from sqlalchemy.dialects.postgresql import UUID
from .base import Base, _encrypted_text_property


class ContactMediaAsset(Base):
    __tablename__ = "contact_media_assets"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    docs_library_id = Column(UUID(as_uuid=True), ForeignKey("docs_libraries.id", ondelete="CASCADE"), nullable=False)
    original_sha256 = Column(String(64), nullable=False)
    stored_sha256 = Column(String(64), nullable=False)
    preserve_original = Column(Integer, nullable=False)
    file_path = Column(Text, nullable=False)
    mime_type = Column(String(120), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)
    __table_args__ = (UniqueConstraint("docs_library_id", "original_sha256", "preserve_original", name="uq_contact_media_asset_source"),)


class ContactMediaShare(Base):
    __tablename__ = "contact_media_shares"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    asset_id = Column(UUID(as_uuid=True), ForeignKey("contact_media_assets.id", ondelete="RESTRICT"), nullable=False)
    node_id = Column(UUID(as_uuid=True), ForeignKey("knowledge_nodes.id", ondelete="CASCADE"), nullable=False)
    shared_by = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    shared_at = Column(DateTime)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    _source_url = Column("source_url", Text)
    source_url = _encrypted_text_property("_source_url", "contact_media_shares.source_url")
    _message = Column("message", Text)
    message = _encrypted_text_property("_message", "contact_media_shares.message")
    _note = Column("note", Text)
    note = _encrypted_text_property("_note", "contact_media_shares.note")
    source_conversation_id = Column(String(100))
    source_message_id = Column(String(100))
    source_attachment_index = Column(Integer)
    __table_args__ = (Index("ix_contact_media_shares_node", "node_id"),
        Index("uq_contact_media_share_chat_source", "node_id", "shared_by", "source_message_id", "source_attachment_index", unique=True,
              postgresql_where=text("source_message_id IS NOT NULL AND source_attachment_index IS NOT NULL"),
              sqlite_where=text("source_message_id IS NOT NULL AND source_attachment_index IS NOT NULL")))
