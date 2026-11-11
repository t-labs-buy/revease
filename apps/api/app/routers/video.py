"""Studio video editor API: edit-spec CRUD + render trigger. Render happens only
on export (a Celery job); preview is client-side."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from pydantic import BaseModel

from app.auth import CurrentUser
from app.db import get_session
from app.diff import migrate_edit_spec
from app.editspec import build_edit_spec, mark_dirty, voice_timeline_key, voice_track_key
from app.models import (
    BrandPackage,
    CaptureSession,
    LibraryAsset,
    MediaAsset,
    Project,
    RenderJob,
    Transcript,
    VideoProject,
    WorkflowGraphRow,
)
from app.ownership import owned_project, owned_render_job
from app.queue import enqueue_render, enqueue_voice_track
from app.schemas import EditSpecPatch, RenderJobOut, TranscriptOut, TranscriptWordOut, VideoSpecOut
from app.storage import store
from app.titles import video_title

router = APIRouter(tags=["video"])


def _latest_graph(db: Session, project_id: str) -> WorkflowGraphRow | None:
    return db.scalar(
        select(WorkflowGraphRow)
        .where(WorkflowGraphRow.project_id == project_id)
        .order_by(WorkflowGraphRow.version.desc())
    )


def _source_video(db: Session, project_id: str, kind: str = "raw_video") -> str | None:
    asset = db.scalar(
        select(MediaAsset)
        .join(CaptureSession, CaptureSession.id == MediaAsset.session_id)
        .where(CaptureSession.project_id == project_id, MediaAsset.kind == kind)
        .order_by(CaptureSession.created_at.desc())
    )
    return asset.storage_key if asset else None


def _latest_viewport(db: Session, project_id: str) -> dict | None:
    sess = db.scalar(
        select(CaptureSession)
        .where(CaptureSession.project_id == project_id)
        .order_by(CaptureSession.created_at.desc())
    )
    return sess.viewport_json if sess else None


def _get_or_build(db: Session, user, project_id: str) -> VideoProject:
    """Every project-scoped route funnels through here, so the ownership check
    lives here too — a new route cannot forget it."""
    project = owned_project(db, user, project_id)
    vp = db.scalar(select(VideoProject).where(VideoProject.project_id == project_id))
    graph = _latest_graph(db, project_id)
    if graph is None:
        raise HTTPException(status_code=404, detail="no workflow graph yet — process a capture first")
    if vp is None:
        spec = build_edit_spec(graph.graph_json, _latest_viewport(db, project_id))
        vp = VideoProject(project_id=project_id, graph_version=graph.version, edit_spec_json=spec)
        db.add(vp)
        db.commit()
        db.refresh(vp)
    elif vp.graph_version != graph.version:
        # Project memory: a re-record produced a newer graph. Carry the user's edits
        # onto unchanged steps; only added/changed steps are marked dirty.
        old_graph = db.scalar(
            select(WorkflowGraphRow).where(
                WorkflowGraphRow.project_id == project_id,
                WorkflowGraphRow.version == vp.graph_version,
            )
        )
        if old_graph is not None:
            vp.edit_spec_json = migrate_edit_spec(
                vp.edit_spec_json, old_graph.graph_json, graph.graph_json,
                _latest_viewport(db, project_id),
            )
        else:
            vp.edit_spec_json = build_edit_spec(graph.graph_json, _latest_viewport(db, project_id))
        vp.graph_version = graph.version
        db.commit()
        db.refresh(vp)
    _adopt_project_name(db, vp, project)
    return vp


def _adopt_project_name(db: Session, vp: VideoProject, project) -> None:
    """Show the project's name as the video title until the user types their own.
    The title never enters a clip hash, so this re-renders nothing."""
    spec = vp.edit_spec_json or {}
    title = video_title(spec.get("title"), project.name)
    if title and title != spec.get("title"):
        vp.edit_spec_json = {**spec, "title": title}
        db.commit()
        db.refresh(vp)


def _sync_project_name(db: Session, project_id: str, old_title: str, new_title) -> None:
    """The video title and the project name are one name to the user: typing a
    new title in the editor renames the project (and locks it against the
    auto-title, like any rename). Only a real change counts, so saving other
    edits never touches the name; a blank title leaves the name alone — the
    editor then falls back to showing the project name."""
    name = " ".join(str(new_title or "").split())[:200]
    if not name or name == " ".join(old_title.split()):
        return
    project = db.get(Project, project_id)
    if project is not None and project.name != name:
        project.name = name
        project.name_locked = 1


def _render_out(job: RenderJob) -> RenderJobOut:
    return RenderJobOut(
        id=job.id,
        status=job.status,
        output_key=job.output_key,
        output_url=store.download_url(job.output_key) if job.output_key else None,
        stats_json=job.stats_json,
        error_json=job.error_json,
        progress=job.progress,
        message=job.message,
    )


def _latest_render(db: Session, vp: VideoProject) -> RenderJobOut | None:
    """The newest finished render with a file — so reopening the editor can
    still play/download the last generated video."""
    job = db.scalar(
        select(RenderJob)
        .where(
            RenderJob.video_project_id == vp.id,
            RenderJob.status == "done",
            RenderJob.output_key.is_not(None),
        )
        .order_by(RenderJob.updated_at.desc())
    )
    return _render_out(job) if job else None


def _media_keys(spec: dict) -> set[str]:
    """Every storage key the Media tab placed in a spec (inserts, overlays, music)."""
    keys: set[str] = set()
    for it in [*(spec.get("inserts") or []), *(spec.get("overlays") or [])]:
        if isinstance(it, dict):
            keys.update(str(it[k]) for k in ("media_key", "nobg_key") if it.get(k))
    music = spec.get("music") or {}
    if isinstance(music, dict) and music.get("storage_key"):
        keys.add(str(music["storage_key"]))
    brand = spec.get("brand") or {}
    if isinstance(brand, dict) and brand.get("logo_key"):
        keys.add(str(brand["logo_key"]))  # the renderer fetches it for the watermark
    return keys


def _check_media_keys(db: Session, user, project_id: str, old: dict, new: dict) -> None:
    """The renderer fetches whatever key a spec names, so a spec may only point at
    this project's own uploads or the editor's library assets. Keys already in the
    saved spec stay valid (a collaborator can edit a project that places the
    owner's logo); only newly added keys are checked. 422, never a silent drop."""
    for key in _media_keys(new) - _media_keys(old):
        parts = key.split("/")
        if key.startswith(f"projects/{project_id}/"):
            continue
        if parts[0] == "sessions" and len(parts) > 1:
            sess = db.get(CaptureSession, parts[1])
            if sess is not None and sess.project_id == project_id:
                continue
        if parts[0] == "packages" and len(parts) > 2:  # a brand package's logo / intro / outro
            package = db.get(BrandPackage, parts[1])
            if package is not None and (package.user_id == user.id or user.is_admin
                                        or package.shared):
                continue
        if parts[0] == "library" and len(parts) > 2:
            asset = db.get(LibraryAsset, parts[1])
            if asset is not None and (asset.user_id == user.id or user.is_admin):
                continue
        raise HTTPException(status_code=422, detail=f"media not available to this project: {key}")


@router.get("/projects/{project_id}/video", response_model=VideoSpecOut)
def get_video(
    project_id: str, user: CurrentUser, db: Session = Depends(get_session)
) -> VideoSpecOut:
    vp = _get_or_build(db, user, project_id)
    return VideoSpecOut(
        video_project_id=vp.id,
        project_id=project_id,
        graph_version=vp.graph_version,
        edit_spec=vp.edit_spec_json,
        source_video=_source_video(db, project_id),
        source_proxy=_source_video(db, project_id, "proxy"),
        latest_render=_latest_render(db, vp),
    )


@router.get("/projects/{project_id}/transcript", response_model=TranscriptOut)
def get_transcript(
    project_id: str, user: CurrentUser, db: Session = Depends(get_session)
) -> TranscriptOut:
    """Word timings for the project's latest capture (the same session whose
    recording the editor previews). Times are on the raw recording's clock —
    the pipeline filters trimmed words out but never shifts them — so they
    line up with the edit spec's source_start_ms/source_end_ms as-is. Empty
    when the capture had no speech or Whisper was unavailable."""
    owned_project(db, user, project_id)
    sess = db.scalar(
        select(CaptureSession)
        .where(CaptureSession.project_id == project_id)
        .order_by(CaptureSession.created_at.desc())
    )
    if sess is None:
        return TranscriptOut()
    row = db.scalar(select(Transcript).where(Transcript.session_id == sess.id))
    if row is None:
        return TranscriptOut(session_id=sess.id)
    return TranscriptOut(
        session_id=sess.id,
        provider=row.provider,
        words=[
            TranscriptWordOut(w=str(x.get("w", "")), t_start=float(x.get("t_start", 0.0)),
                              t_end=float(x.get("t_end", 0.0)))
            for x in (row.words_json or [])
        ],
    )


@router.patch("/projects/{project_id}/video", response_model=VideoSpecOut)
def patch_video(
    project_id: str, payload: EditSpecPatch, user: CurrentUser, db: Session = Depends(get_session)
) -> VideoSpecOut:
    vp = _get_or_build(db, user, project_id)
    _check_media_keys(db, user, project_id, vp.edit_spec_json or {}, payload.edit_spec)
    old_title = ((vp.edit_spec_json or {}).get("title") or "").strip()
    new_spec = mark_dirty(vp.edit_spec_json, payload.edit_spec)
    vp.edit_spec_json = new_spec
    _sync_project_name(db, project_id, old_title, new_spec.get("title"))
    db.commit()
    db.refresh(vp)
    return VideoSpecOut(
        video_project_id=vp.id,
        project_id=project_id,
        graph_version=vp.graph_version,
        edit_spec=vp.edit_spec_json,
        source_video=_source_video(db, project_id),
        source_proxy=_source_video(db, project_id, "proxy"),
    )


@router.post("/projects/{project_id}/video/render", response_model=RenderJobOut)
def render_video(
    project_id: str, user: CurrentUser, db: Session = Depends(get_session)
) -> RenderJobOut:
    vp = _get_or_build(db, user, project_id)
    job = RenderJob(video_project_id=vp.id, status="pending")
    db.add(job)
    db.commit()
    db.refresh(job)
    enqueue_render(job.id)
    return RenderJobOut(id=job.id, status=job.status, progress=0.0, message="Queued…")


class VoiceTrackReq(BaseModel):
    voice_id: str
    speed: float = 1.0


@router.post("/projects/{project_id}/voice-track")
def start_voice_track(
    project_id: str, payload: VoiceTrackReq, user: CurrentUser, db: Session = Depends(get_session)
) -> dict:
    """Kick off (once) building the narration preview track. Poll the GET for readiness.
    The key is content-hashed on the script, so editing the script rebuilds it."""
    vp = _get_or_build(db, user, project_id)
    key = voice_track_key(project_id, payload.voice_id, payload.speed, vp.edit_spec_json)
    tkey = voice_timeline_key(project_id, payload.voice_id, payload.speed, vp.edit_spec_json)
    # ready means BOTH the audio and its pacing timeline exist: the editor
    # needs the timeline to place each line under its scene, and a track
    # without one (an interrupted build) is rebuilt rather than served as-is.
    if store.exists(key) and store.exists(tkey):
        return {"url": store.download_url(key), "ready": True, "timeline_url": store.download_url(tkey)}
    enqueue_voice_track(project_id, payload.voice_id, payload.speed)
    return {"url": store.download_url(key), "ready": False, "timeline_url": None}


@router.get("/projects/{project_id}/voice-track")
def voice_track_status(
    project_id: str,
    voice_id: str,
    user: CurrentUser,
    speed: float = 1.0,
    db: Session = Depends(get_session),
) -> dict:
    """Poll-only readiness check — does NOT re-enqueue (avoids flooding the worker)."""
    vp = _get_or_build(db, user, project_id)
    key = voice_track_key(project_id, voice_id, speed, vp.edit_spec_json)
    tkey = voice_timeline_key(project_id, voice_id, speed, vp.edit_spec_json)
    ready = store.exists(key) and store.exists(tkey)  # see start_voice_track
    return {
        "url": store.download_url(key),
        "ready": ready,
        "timeline_url": store.download_url(tkey) if ready else None,
    }


# A running render touches updated_at every ~20s; this long without one means its
# worker died, so nothing is left to honour the flag and the row must be closed here.
RENDER_STALE_S = 120


@router.post("/render/{job_id}/stop", response_model=RenderJobOut)
def stop_render(job_id: str, user: CurrentUser, db: Session = Depends(get_session)) -> RenderJobOut:
    """Ask a render to stop; safe to repeat. A queued job closes now. A running one
    is flagged and its worker kills ffmpeg, deletes what this run made and writes
    "stopped". A job that already ended is returned as it is, so the caller can see
    a video that finished just before the click."""
    job = owned_render_job(db, user, job_id)
    if job.status not in ("pending", "running"):
        return _render_out(job)
    updated = job.updated_at if job.updated_at.tzinfo else job.updated_at.replace(tzinfo=timezone.utc)
    stale = (datetime.now(timezone.utc) - updated).total_seconds() > RENDER_STALE_S
    job.stop_requested = 1
    if job.status == "pending" or stale:
        job.status = "stopped"
        job.message = "Stopped"
    db.commit()
    db.refresh(job)
    return _render_out(job)


@router.get("/render/{job_id}", response_model=RenderJobOut)
def get_render(
    job_id: str, user: CurrentUser, db: Session = Depends(get_session)
) -> RenderJobOut:
    return _render_out(owned_render_job(db, user, job_id))
