"""SQLAlchemy models.

Every user gets their own private space: the five top-level entities a user can
create (Project, Skill, KbArticle, BrandPackage, LibraryAsset) carry a `user_id` owner, and
everything else hangs off a Project, so ownership is reachable for any row.

`user_id` is nullable at the DB level only because SQLite's ADD COLUMN cannot add
a NOT NULL column to an existing table — the API always sets it. Rows that predate
auth therefore read as ownerless and belong to nobody; `app.purge` removes them."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def _uuid() -> str:
    return uuid.uuid4().hex


def _now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    """An account. `email` is stored lower-cased and is the login identifier."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String, default="")
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    # "user" | "admin". Admins can see every user's space. Nullable at the DB
    # level only because SQLite's ADD COLUMN backfill needs it (see module
    # docstring); treat NULL as "user" via `is_admin`.
    role: Mapped[str | None] = mapped_column(String, default="user", server_default="user")
    # Unix time (fractional seconds) of the last password change, or NULL if it
    # has never changed. Tokens issued before it are refused, which is how a
    # reset signs the old sessions out despite tokens being stateless. Kept as
    # a plain number rather than a DateTime so the comparison against the
    # token's `iat` claim never depends on SQLite's timezone handling.
    password_changed_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Present on every other mutable row here, and required by `users` tables
    # created before this model existed (that column is NOT NULL with no default,
    # so omitting it makes every INSERT fail against such a database).
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    @property
    def is_admin(self) -> bool:
        return (self.role or "user") == "admin"


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True, nullable=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    favorite: Mapped[int] = mapped_column(Integer, default=0)  # 0/1 — starred/pinned
    # 0/1 — the user typed this name, so the pipeline's auto-title must never
    # replace it (a re-process would otherwise silently undo a rename).
    name_locked: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    sessions: Mapped[list["CaptureSession"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    graphs: Mapped[list["WorkflowGraphRow"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class ProjectCollaborator(Base):
    """A registered user the owner has invited to edit a project. Collaborators
    get the owner's edit rights on everything under the project, but cannot
    delete it, invite others, or manage its public share links."""

    __tablename__ = "project_collaborators"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_project_collaborator"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    invited_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


IST = timezone(timedelta(hours=5, minutes=30))


def _now_ist() -> datetime:
    """Naive IST wall-clock time — the storage convention for usage_events only
    (everything else in this schema stores UTC)."""
    return datetime.now(IST).replace(tzinfo=None)


class UsageEvent(Base):
    """Usage tracking for admin reporting: one row per event (who did what, when).
    `user_id` is a plain string on purpose (no FK) and rows are never deleted —
    they are history, so totals stay correct after projects or accounts go away.
    `created_at` is stored as naive IST (UTC+05:30) — reports read it verbatim."""

    __tablename__ = "usage_events"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    kind: Mapped[str] = mapped_column(String, nullable=False, index=True)  # "video" | "recording" | "upload"
    user_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)  # length of the video/recording
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=_now_ist, index=True)


class Feedback(Base):
    """A product-feedback response, asked while a video or document is generating.
    The first generation of each video (`VideoProject`) / document must be rated;
    later regenerations ask again but can be skipped, so one target can collect
    several rows (hence no unique constraint — routers/feedback.py decides). Keyed on
    the video/document, not the project, so it still holds when a project becomes a
    folder of several videos. Like UsageEvent it is history: ids are plain strings
    (no FK) and the email is copied in, so a response stays readable after the
    project or account is gone."""

    __tablename__ = "feedback"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String, index=True, nullable=False)
    email: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)  # "video" | "doc"
    target_id: Mapped[str] = mapped_column(String, nullable=False)  # VideoProject.id | Document.id
    project_id: Mapped[str | None] = mapped_column(String, nullable=True)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)  # 1..5 stars, the only required answer
    challenges: Mapped[str | None] = mapped_column(Text, nullable=True)
    improvements: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class CaptureSession(Base):
    __tablename__ = "capture_sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    source_type: Mapped[str] = mapped_column(String, nullable=False)  # extension|recorder|upload
    telemetry: Mapped[str] = mapped_column(String, default="absent")  # present|absent
    status: Mapped[str] = mapped_column(String, default="created")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    trim_start_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    trim_end_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    keep_ranges_json: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [[startMs,endMs],…]
    viewport_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Token of the pipeline request now running. A redelivered copy of the same
    # message carries the same token and is dropped; a new request (re-trim,
    # reprocess) carries a new one and waits for the running one to finish.
    pipeline_token: Mapped[str | None] = mapped_column(String, nullable=True)
    # A narration script the user supplied (recordings without a voiceover).
    # When set it replaces transcription: the pipeline aligns it to the video
    # (worker scriptalign) instead of running Whisper.
    script_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    project: Mapped[Project] = relationship(back_populates="sessions")
    assets: Mapped[list["MediaAsset"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )
    events: Mapped[list["Event"]] = relationship(
        back_populates="session", cascade="all, delete-orphan"
    )


class AutoRecordRun(Base):
    """An AI-driven Auto Record session: the agent drives the user's browser tab
    (via the extension + CDP) through a coverage plan while the tab is recorded.

    One run maps 1:1 to a CaptureSession (source_type="auto"). The `agent_log_json`
    is the authoritative source for the Workflow Graph — the agent knows each step's
    action/target/intent/screen at decision time, so no LLM extraction is needed."""

    __tablename__ = "autorecord_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id"), index=True)
    # created|driving|capture_done|processing|ready|failed|aborted
    status: Mapped[str] = mapped_column(String, default="created")
    start_url: Mapped[str | None] = mapped_column(String, nullable=True)
    # [{ "id": "p1", "text": "...", "status": "pending|active|done" }, …]
    coverage_plan_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    transcript_text: Mapped[str] = mapped_column(Text, default="")
    # ordered decisions: [{ index, action, ref, target, intent, screen_name,
    #   plan_item_id, reason, ok, selector, bbox, t_ms, error }, …]
    agent_log_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    current_plan_item: Mapped[str | None] = mapped_column(String, nullable=True)
    step_count: Mapped[int] = mapped_column(Integer, default=0)
    max_steps: Mapped[int] = mapped_column(Integer, default=60)
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class Event(Base):
    """A captured user action (click/input/navigation/...) on the session timeline.
    `value_redacted` never holds raw password/PII values — masking happens at capture."""

    __tablename__ = "events"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String, nullable=False)  # click|input|navigation|scroll|keydown
    selector: Mapped[str | None] = mapped_column(String, nullable=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    bbox_json: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)  # [x,y,w,h]
    value_redacted: Mapped[str | None] = mapped_column(String, nullable=True)
    t_ms: Mapped[int] = mapped_column(Integer, nullable=False)

    session: Mapped["CaptureSession"] = relationship(back_populates="events")


class MediaAsset(Base):
    __tablename__ = "media_assets"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id"), index=True)
    # raw_video|audio|screenshot|frame|docshot — docshot = a documentation snapshot
    # the worker grabbed (and maybe annotated) for one doc step; never client-uploaded.
    kind: Mapped[str] = mapped_column(String, nullable=False)
    storage_key: Mapped[str] = mapped_column(String, nullable=False)
    meta_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    session: Mapped[CaptureSession] = relationship(back_populates="assets")


class Upload(Base):
    """A resumable multipart upload of a large capture file, straight to storage.
    The asset row is created only on complete, so a half-finished upload never
    looks like a recording the pipeline could process."""

    __tablename__ = "uploads"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id"), index=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)  # raw_video | audio
    storage_key: Mapped[str] = mapped_column(String, nullable=False)
    backend_upload_id: Mapped[str] = mapped_column(String, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    part_size: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String, default="uploading")  # uploading | done | aborted
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class WorkflowGraphRow(Base):
    __tablename__ = "workflow_graphs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    graph_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    project: Mapped[Project] = relationship(back_populates="graphs")


class Transcript(Base):
    __tablename__ = "transcripts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id"), index=True)
    # words_json: [{"w": "hello", "t_start": 0.0, "t_end": 0.4}, ...]
    words_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider: Mapped[str] = mapped_column(String, default="none")


class VideoProject(Base):
    """The editable video layer over a Workflow Graph — scenes, per-step script,
    filler removal, zooms, captions, music, aspect. One per project (V1)."""

    __tablename__ = "video_projects"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    graph_version: Mapped[int] = mapped_column(Integer, nullable=False)
    edit_spec_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class AutoEditJob(Base):
    """A 'smart' render of the original recording: silent stretches sped up,
    motion regions zoomed. Independent of the step-based studio render."""

    __tablename__ = "autoedit_jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    status: Mapped[str] = mapped_column(String, default="pending")
    options_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    output_key: Mapped[str | None] = mapped_column(String, nullable=True)
    stats_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class Share(Base):
    """A public, tokenized link to a project's rendered video or generated doc."""

    __tablename__ = "shares"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    token: Mapped[str] = mapped_column(String, unique=True, index=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String, default="video")  # video | doc
    revoked: Mapped[bool] = mapped_column(default=False)
    # Whether the public share page offers a Download button. Off by default;
    # the owner (or an admin) opts in per link.
    allow_download: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Document(Base):
    """A step-by-step doc derived from a Workflow Graph (doc_json is a DocV2, see
    schemas.py; legacy v1 rows are upgraded on read). Generation runs in the
    worker (it needs ffmpeg for snapshots), so the row carries its own status
    like AutoEditJob does: the API bumps `doc_version` and enqueues; the task
    refuses anything older than the row's current version (stale redelivery)."""

    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    graph_version: Mapped[int] = mapped_column(Integer, nullable=False)
    doc_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # queued | running | ready | error. Pre-existing rows read as ready.
    status: Mapped[str] = mapped_column(String, default="ready", server_default="ready")
    doc_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    progress: Mapped[float | None] = mapped_column(Float, nullable=True)  # 0..1 while generating
    message: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class RenderJob(Base):
    __tablename__ = "render_jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    video_project_id: Mapped[str] = mapped_column(ForeignKey("video_projects.id"), index=True)
    status: Mapped[str] = mapped_column(String, default="pending")
    output_key: Mapped[str | None] = mapped_column(String, nullable=True)
    stats_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    progress: Mapped[float | None] = mapped_column(Float, nullable=True)  # 0..1
    message: Mapped[str | None] = mapped_column(String, nullable=True)
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(ForeignKey("capture_sessions.id"), index=True)
    stage: Mapped[str] = mapped_column(String, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=0)  # pipeline run version
    status: Mapped[str] = mapped_column(String, default="pending")
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Live progress for the UI: 0..1 within this stage + a human line ("Converting
    # video · 12:03 of 28:46"). The worker also touches updated_at every ~20s while
    # the stage runs (heartbeat) so a redelivered duplicate can tell it is alive.
    progress: Mapped[float | None] = mapped_column(Float, nullable=True)
    message: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class Skill(Base):
    """A reusable generation preset that shapes how AI produces a Video or Doc
    (voice, tone, aspect, captions, zoom). Applied to a project to pre-fill its
    edit-spec."""

    __tablename__ = "skills"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True, nullable=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    target: Mapped[str] = mapped_column(String, default="video")  # "video" | "doc"
    settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class KbArticle(Base):
    """A Knowledge Base entry — a guide/doc that's searchable and shareable."""

    __tablename__ = "kb_articles"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True, nullable=True)
    title: Mapped[str] = mapped_column(String, nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="")
    body_md: Mapped[str] = mapped_column(Text, default="")
    tags_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    project_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class BrandPackage(Base):
    """A reusable brand kit — company intro/outro, logo, fonts, colours. A skill can
    reference a package by name to brand the generated video/doc."""

    __tablename__ = "brand_packages"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True, nullable=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    settings_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class StudioProject(Base):
    """An AI Video: the chat, its storyboard and the state of generating it. One
    per project. `plan_json` is what the user is editing, `built_json` what the
    current video was made from; see app/studio.py for the shape."""

    __tablename__ = "studio_projects"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), unique=True, index=True)
    messages_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    plan_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    built_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    slides_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    # [{id: img1|clip3, kind: picture|clip, label, key | session_id+t0+t1}, …]
    media_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    ai_calls: Mapped[int] = mapped_column(Integer, default=0)
    # One entry per AI call, as the provider billed it (studio.usage_entry). NULL on
    # videos made before this was tracked.
    usage_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    # idle | queued | running | cancelling | ready | error | needs_login
    status: Mapped[str] = mapped_column(String, default="idle")
    progress: Mapped[float | None] = mapped_column(Float, nullable=True)
    message: Mapped[str | None] = mapped_column(String, nullable=True)
    error_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # While needs_login: which site, why, and the message to go on with. Never the
    # username or password (see app/onetime.py).
    login_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # The generate request the worker may act on; anything else is a stale delivery.
    run_token: Mapped[str | None] = mapped_column(String, nullable=True)
    session_id: Mapped[str | None] = mapped_column(String, nullable=True)  # the finished footage
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class LibraryAsset(Base):
    """A file in a user's media library — logo, image, video clip or music track —
    reusable in any of their projects (editor Media tab). Stored under
    `library/{id}/`: `original.<ext>` as uploaded, `normalized.*` in a format the
    renderer always accepts, `poster.jpg`, and `nobg.png` once the background is
    removed. Owned by the user, not a project, so deleting a project never breaks
    another project that placed the same logo."""

    __tablename__ = "library_assets"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True, nullable=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)  # image | video | audio
    name: Mapped[str] = mapped_column(String, nullable=False)
    ext: Mapped[str] = mapped_column(String, default="")
    source: Mapped[str] = mapped_column(String, default="upload")  # upload | recording
    source_session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    storage_key: Mapped[str] = mapped_column(String, nullable=False)
    normalized_key: Mapped[str | None] = mapped_column(String, nullable=True)
    poster_key: Mapped[str | None] = mapped_column(String, nullable=True)
    nobg_key: Mapped[str | None] = mapped_column(String, nullable=True)
    size: Mapped[int] = mapped_column(Integer, default=0)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    has_audio: Mapped[int] = mapped_column(Integer, default=0)
    # uploading -> processing -> ready | error
    status: Mapped[str] = mapped_column(String, default="uploading")
    bg_status: Mapped[str] = mapped_column(String, default="none")  # none | running | ready | error
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # resumable multipart state (large files); empty for a single PUT
    upload_id: Mapped[str | None] = mapped_column(String, nullable=True)
    part_size: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)
