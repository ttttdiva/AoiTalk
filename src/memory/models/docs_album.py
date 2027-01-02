"""Album assets and their independent Docs node memberships."""

import uuid
from datetime import datetime
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from .base import Base, _encrypted_text_property


class DocsAlbumAsset(Base):
    __tablename__ = "docs_album_assets"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    docs_library_id = Column(
        UUID(as_uuid=True),
        ForeignKey("docs_libraries.id", ondelete="CASCADE"),
        nullable=False,
    )
    sha256 = Column(String(64), nullable=False)
    mime_type = Column(String(100), nullable=False)
    size_bytes = Column(BigInteger, nullable=False)
    width = Column(Integer)
    height = Column(Integer)
    captured_at = Column(DateTime)
    utc_offset_minutes = Column(Integer)
    latitude = Column(Float)
    longitude = Column(Float)
    orientation = Column(Integer)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (
        UniqueConstraint(
            "docs_library_id", "sha256", name="uq_docs_album_asset_library_sha"
        ),
    )


class DocsAlbumItem(Base):
    __tablename__ = "docs_album_items"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    node_id = Column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_nodes.id", ondelete="CASCADE"),
        nullable=False,
    )
    asset_id = Column(
        UUID(as_uuid=True),
        ForeignKey("docs_album_assets.id", deferrable=True, initially="DEFERRED"),
        nullable=False,
    )
    filename = Column(String(255), nullable=False)
    _note = Column("note", Text)
    note = _encrypted_text_property("_note", "docs_album_items.note")
    tags = Column(JSON, nullable=False, default=list)
    place = Column(Text)
    favorite = Column(Boolean, nullable=False, default=False)
    captured_at = Column(DateTime)
    utc_offset_minutes = Column(Integer)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (
        UniqueConstraint("node_id", "asset_id", name="uq_docs_album_item_node_asset"),
        Index("ix_docs_album_item_node_created", "node_id", "created_at", "id"),
    )


class DocsAlbumCover(Base):
    __tablename__ = "docs_album_covers"
    node_id = Column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_nodes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    item_id = Column(
        UUID(as_uuid=True),
        ForeignKey("docs_album_items.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )


class DocsAlbumImport(Base):
    """Receipt for an inbox original, including after the user removes its item."""

    __tablename__ = "docs_album_imports"
    docs_library_id = Column(
        UUID(as_uuid=True),
        ForeignKey("docs_libraries.id", ondelete="CASCADE"),
        primary_key=True,
    )
    source_sha256 = Column(String(64), primary_key=True)
    managed_sha256 = Column(String(64), nullable=False)
    item_id = Column(UUID(as_uuid=True), nullable=False)  # Intentionally survives item deletion.
    original_filename = Column(String(255), nullable=False)
    archive_relative_path = Column(Text, nullable=False)
    archive_verified_at = Column(DateTime, nullable=False)
    captured_at = Column(DateTime)
    utc_offset_minutes = Column(Integer)
    latitude = Column(Float)
    longitude = Column(Float)
