"""Database tables (SQLAlchemy ORM models).

How the data fits together:
- A Document is one uploaded file (one revision of a part). It has one or more Sheets (pages).
- Extraction produces TitleBlockField, BomItem and Callout rows for a document.
  Every one of these "extracted" rows carries the traceability columns from TraceMixin:
    sheet_index : which sheet it was found on
    bbox        : [x0, y0, x1, y1], normalised 0..1, top-left origin
    confidence  : 0..1
    source      : "vector" | "ocr" | "llm" | "manual"
- Correction is the append-only audit trail of human edits (rows are never updated or deleted).
- Job is a unit of background work (extract or diff) with checkpoints so it can resume after a crash.
- Diff stores the result of comparing two documents (Rev A vs Rev B).

Allowed values are kept as plain strings (listed in comments) instead of DB enums, which keeps SQLite simple.
"""
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TraceMixin:
    """Traceability columns shared by every extracted table."""
    sheet_index: Mapped[int] = mapped_column(Integer, default=0)
    bbox: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [x0,y0,x1,y1] normalised 0..1
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    source: Mapped[str] = mapped_column(String(16), default="vector")  # vector|ocr|llm|manual


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(String(1024))
    kind: Mapped[str] = mapped_column(String(16))  # pdf|svg|image|mesh
    part_group: Mapped[str | None] = mapped_column(String(255), nullable=True)  # groups revisions of one part
    revision_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|processing|done|failed
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    sheets: Mapped[list["Sheet"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", order_by="Sheet.index")
    title_block: Mapped[list["TitleBlockField"]] = relationship(cascade="all, delete-orphan")
    bom_items: Mapped[list["BomItem"]] = relationship(cascade="all, delete-orphan")
    callouts: Mapped[list["Callout"]] = relationship(cascade="all, delete-orphan")


class Sheet(Base):
    __tablename__ = "sheets"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    index: Mapped[int] = mapped_column(Integer)  # 0-based sheet number
    width: Mapped[float] = mapped_column(Float)   # native units (PDF points / SVG units / image px)
    height: Mapped[float] = mapped_column(Float)
    image_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)  # display PNG
    image_w: Mapped[int] = mapped_column(Integer, default=0)
    image_h: Mapped[int] = mapped_column(Integer, default=0)
    text_source: Mapped[str] = mapped_column(String(16), default="vector")  # vector|ocr

    document: Mapped[Document] = relationship(back_populates="sheets")


class TitleBlockField(TraceMixin, Base):
    __tablename__ = "title_block_fields"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    field: Mapped[str] = mapped_column(String(64))  # part_number|revision|material|scale|units|author|date|title|sheet
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)


class BomItem(TraceMixin, Base):
    __tablename__ = "bom_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    item_no: Mapped[str] = mapped_column(String(32))
    part_number: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    material: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    parent_item_no: Mapped[str | None] = mapped_column(String(32), nullable=True)  # "2" for item "2.1"
    level: Mapped[int] = mapped_column(Integer, default=0)  # 0 = top level, 1 = child, ...
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)


class Callout(TraceMixin, Base):
    __tablename__ = "callouts"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # dimension|tolerance|fit|gdt|thread|surface_finish|note|angle
    text: Mapped[str] = mapped_column(Text)
    nominal: Mapped[float | None] = mapped_column(Float, nullable=True)
    tol_plus: Mapped[float | None] = mapped_column(Float, nullable=True)
    tol_minus: Mapped[float | None] = mapped_column(Float, nullable=True)
    critical: Mapped[bool] = mapped_column(Boolean, default=False)


class Correction(Base):
    """Append-only audit trail: one row per human edit. Never updated or deleted."""
    __tablename__ = "corrections"

    id: Mapped[int] = mapped_column(primary_key=True)
    user: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # No FK on document_id: audit rows must survive even if the document is deleted.
    document_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    entity_type: Mapped[str] = mapped_column(String(32))  # title_block|bom|callout
    entity_id: Mapped[int] = mapped_column(Integer)
    # Natural key of the corrected row at the time of the edit (title-block field name, BOM item_no, or
    # "<sheet_index>:<text>" for a callout). Row ids change when a document is reprocessed; this key lets the job
    # re-apply the correction to the new row.
    entity_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    field: Mapped[str] = mapped_column(String(64))
    old_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    previous_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # extract|diff
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=True, index=True)
    diff_id: Mapped[int | None] = mapped_column(
        ForeignKey("diffs.id", ondelete="CASCADE"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)  # queued|running|retry_wait|done|failed
    current_step: Mapped[str | None] = mapped_column(String(64), nullable=True)
    checkpoints: Mapped[list] = mapped_column(JSON, default=list)  # names of finished steps
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    log: Mapped[list] = mapped_column(JSON, default=list)  # list of {time, message}
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Diff(Base):
    __tablename__ = "diffs"

    id: Mapped[int] = mapped_column(primary_key=True)
    doc_a_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    doc_b_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|processing|done|failed
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
