"""AI Video chat: describe a video (or attach a .pptx, pictures, a recording), get
a storyboard, refine it by chatting or by hand, then generate it.

A studio hangs off a Project, so ownership, sharing and delete work as everywhere
else, and the finished video opens in the ordinary editor. See app/studio.py for
where AI tokens are spent (only POST …/messages) and why."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field, SecretStr
from redis import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import studio_look
from app import onetime, studio
from app.auth import CurrentUser
from app.config import get_settings
from app.db import get_session
from app.llm import NoLLMConfigured, RateLimited, has_llm, track_usage
from app.models import CaptureSession, MediaAsset, Project, StudioProject, WorkflowGraphRow
from app.ownership import owned_project, project_ids_for
from app.pptxread import MAX_IMAGE_BYTES, BadPptx, image_ext, read_pptx
from app.queue import enqueue_studio, enqueue_studio_capture
from app.storage import store
from app.studio_history import previous_design
from app.usage_tracking import current as usage, tracked

router = APIRouter(prefix="/studio", tags=["studio"])

MAX_FILE_BYTES = 60 * 1024 * 1024
MAX_MEDIA = 60
MAX_MESSAGES = 100  # kept for display; never sent to the model
LIVE = ("queued", "running", "cancelling")


class StudioCreate(BaseModel):
    name: str = Field(default="New AI video", min_length=1, max_length=120)


class StudioMessage(BaseModel):
    text: str = Field(min_length=1, max_length=studio.MAX_BRIEF)
    minutes: float = Field(default=2, ge=0.5, le=8)


class StudioPlanPatch(BaseModel):
    plan: dict


class StudioRecording(BaseModel):
    project_id: str


class StudioLogin(BaseModel):
    username: SecretStr = Field(min_length=1, max_length=200)
    password: SecretStr = Field(min_length=1, max_length=200)


class StudioSummary(BaseModel):
    project_id: str
    name: str
    status: str
    scenes: int
    cost: float | None  # AI cost in US dollars; None when not known
    updated_at: datetime


class StudioOut(BaseModel):
    project_id: str
    name: str
    status: str
    progress: float | None
    message: str | None
    error: str | None
    ai_available: bool
    ai_calls: int
    usage: list[dict]  # each AI call: at, kind, model, input, output, cost
    usage_total: dict
    messages: list[dict]
    plan: dict | None
    seconds: int
    media: list[dict]
    slides: int
    has_video: bool
    outdated: bool  # the storyboard changed since the video was made
    login: dict | None  # {host, reason} while waiting for a sign-in


def _row(db: Session, user, project_id: str) -> tuple[Project, StudioProject]:
    project = owned_project(db, user, project_id)
    row = db.scalar(select(StudioProject).where(StudioProject.project_id == project_id))
    if row is None:
        raise HTTPException(status_code=404, detail="no AI video in this project")
    return project, row


def _live(row: StudioProject) -> bool:
    """Generating right now. A row whose worker died (stale heartbeat) is not."""
    if row.status not in LIVE:
        return False
    if row.status == "queued":  # no heartbeat until a worker picks it up
        return True
    at = row.updated_at if row.updated_at.tzinfo else row.updated_at.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - at).total_seconds() < get_settings().pipeline_stale_after_s


def _idle(db: Session, user, project_id: str) -> tuple[Project, StudioProject]:
    project, row = _row(db, user, project_id)
    if _live(row):
        usage().failed("RUN_IN_PROGRESS", stage="validate")
        raise HTTPException(status_code=409, detail="This video is being generated. Wait for it to finish, or cancel it.")
    return project, row


def _media(row: StudioProject) -> list[dict]:
    return list(row.media_json or [])


def _ids(row: StudioProject) -> set[str]:
    return {m["id"] for m in _media(row)}


def _out(project: Project, row: StudioProject) -> StudioOut:
    plan = row.plan_json or None
    return StudioOut(
        project_id=project.id, name=project.name, status=row.status, progress=row.progress, message=row.message,
        error=(row.error_json or {}).get("error"), ai_available=has_llm(), ai_calls=row.ai_calls or 0,
        usage=list(row.usage_json or []), usage_total=studio.usage_total(row.usage_json),
        messages=list(row.messages_json or []), plan=plan, seconds=studio.estimate_seconds(plan) if plan else 0,
        media=[{"id": m["id"], "kind": m["kind"], "label": m["label"], "key": m.get("key"),
                "palette": m.get("palette")} for m in _media(row)],
        slides=len(row.slides_json or []), has_video=row.session_id is not None,
        outdated=row.session_id is not None and plan != row.built_json,
        login={k: row.login_json[k] for k in ("host", "reason")} if _asking(row) else None,
    )


def _asking(row: StudioProject) -> bool:
    return row.status == "needs_login" and bool(row.login_json)


def _say(row: StudioProject, role: str, text: str) -> None:
    row.messages_json = [*(row.messages_json or []), {"role": role, "text": text}][-MAX_MESSAGES:]


def _add_style(row: StudioProject, label: str, palette: dict, key: str) -> None:
    """Remember a colour reference; the newest one wins."""
    media = [m for m in _media(row) if m.get("key") != key]
    n = 1 + max((int(m["id"][3:]) for m in media if m["id"].startswith("ref")), default=0)
    row.media_json = [*media, {"id": f"ref{n}", "kind": "style", "label": label, "key": key, "palette": palette}]


def _read_reference(project_id: str, row: StudioProject, text: str) -> str | None:
    """Take the colours a message points at: a YouTube link, or "use this picture
    as the theme". Returns what to tell the user, or None if it points at none."""
    ids = studio_look.youtube_ids(text)
    if ids:
        stills = studio_look.youtube_stills(ids[0])
        palette = studio_look.palette_from_images(stills, stills=True)
        if palette is None:
            return "I couldn't read that YouTube video's pictures, so the look is unchanged."
        key = f"studio/{project_id}/ref_{ids[0]}.jpg"
        store.write(key, studio_look.contact_sheet(stills))
        _add_style(row, "YouTube reference", palette, key)
        return "I took the colours from that YouTube video (colours only, not its layout or animation)."
    if studio.wants_reference(text) or studio_look.wants_design_of_picture(text) or studio_look.design_intent(text):
        for m in reversed(_media(row)):
            if m["kind"] == "style":
                _add_style(row, m["label"], m["palette"], m["key"])
                return f"The look now uses the colours of {m['label']}."
            if m["kind"] == "picture" and m.get("palette"):
                _add_style(row, m["label"], m["palette"], m["key"])  # a reference, not a scene
                return f"The look now uses the colours of {m['label']}."
    return None


def _queue_generate(db: Session, project: Project, row: StudioProject) -> StudioOut:
    row.status, row.progress, row.message, row.error_json = "queued", 0.0, "Waiting for a worker…", None
    row.login_json = None
    row.run_token = uuid.uuid4().hex
    out = _save(db, project, row)
    enqueue_studio(project.id, row.run_token)
    return out


def _changed_look(before: dict | None, after: dict) -> bool:
    return bool(before) and (before.get("theme"), before.get("palette")) != (after.get("theme"), after.get("palette"))


def _save(db: Session, project: Project, row: StudioProject) -> StudioOut:
    db.commit()
    db.refresh(row)
    return _out(project, row)


@router.get("", response_model=list[StudioSummary])
def list_studios(user: CurrentUser, db: Session = Depends(get_session)) -> list[StudioSummary]:
    rows = db.execute(
        select(StudioProject, Project.name).join(Project, Project.id == StudioProject.project_id)
        .where(StudioProject.project_id.in_(project_ids_for(db, user)))
        .order_by(StudioProject.updated_at.desc()).limit(50)
    ).all()
    return [StudioSummary(project_id=r.project_id, name=name, status=r.status,
                          scenes=len((r.plan_json or {}).get("scenes", [])),
                          cost=studio.usage_total(r.usage_json)["cost"], updated_at=r.updated_at)
            for r, name in rows]


@router.post("", response_model=StudioOut, status_code=201)
@tracked("ai_video", "create_ai_video", "ai_video.created", "project", entity_id=lambda o: o.project_id)
def create_studio(payload: StudioCreate, user: CurrentUser, db: Session = Depends(get_session)) -> StudioOut:
    project = Project(name=payload.name, user_id=user.id)
    db.add(project)
    db.flush()
    row = StudioProject(project_id=project.id)
    db.add(row)
    return _save(db, project, row)


@router.get("/{project_id}", response_model=StudioOut)
def get_studio(project_id: str, user: CurrentUser, db: Session = Depends(get_session)) -> StudioOut:
    return _out(*_row(db, user, project_id))


@router.post("/{project_id}/messages", response_model=StudioOut)
@tracked("ai_video", "write_storyboard", "storyboard.written", "project", entity_id="project_id")
def send_message(
    project_id: str, payload: StudioMessage, user: CurrentUser, db: Session = Depends(get_session)
) -> StudioOut:
    """The one route that spends AI tokens: the first message writes the
    storyboard, every later one changes it."""
    project, row = _idle(db, user, project_id)
    text, media, slides = payload.text.strip(), _media(row), list(row.slides_json or [])
    if not text:
        raise HTTPException(status_code=422, detail="Type what you want the video to show.")
    if studio.has_password(text):
        usage().failed("INVALID_REQUEST", stage="validate")
        raise HTTPException(status_code=422, detail="Please take the password out of your message: the chat is saved and sent to the AI. "
                            "If the site needs a sign-in, I'll ask for it securely.")
    if row.status == "needs_login":  # a new message instead of the sign-in
        row.status, row.login_json = "idle", None
    first = not (row.plan_json or {}).get("scenes")
    quick = None if first else studio.quick_change(text, row.plan_json)
    if quick:  # only a setting: no AI needed
        usage().skip()
        reply, plan = quick
        plan = studio.normalize_plan(plan, _ids(row))
        return _apply_without_ai(db, project, row, text, reply, plan)
    note = _read_reference(project_id, row, text)
    if note is not None:
        media = _media(row)
        if studio.only_about_look(text) and not studio_look.design_intent(text):
            usage().skip()
            palette = studio.reference_palette(media)
            if first or palette is None:
                _say(row, "user", text)
                _say(row, "assistant", note + (" Now tell me what the video should show." if first and palette else ""))
                return _save(db, project, row)
            plan = studio.normalize_plan(studio.with_palette(row.plan_json, palette), _ids(row))
            return _apply_without_ai(db, project, row, text, note, plan)
    # A link not filmed yet: the worker records it, then writes the storyboard.
    filmed = {m["url"] for m in media if m.get("url")}
    if (first or has_llm()) and any(u not in filmed for u in studio.find_urls(text)):
        usage().skip()  # recorded by the worker when the storyboard is done
        _say(row, "user", text)
        row.status, row.progress, row.message, row.error_json = "queued", 0.0, "Waiting to open the link…", None
        row.run_token = uuid.uuid4().hex
        out = _save(db, project, row)
        enqueue_studio_capture(project_id, row.run_token, text, payload.minutes)
        return out
    try:
        if not has_llm() and not first:
            raise NoLLMConfigured("no key")
        if not has_llm():
            plan = studio.offline_plan(text, slides, media)
            reply = ("No AI key is set up on this server, so I laid out your own text as scenes. "
                     "You can edit them below and generate the video.")
        else:
            row.ai_calls = (row.ai_calls or 0) + 1
            db.commit()  # counted even when the call then fails: it may have been billed
            media = _media(row)  # a picture may just have become the colour reference
            pictures = studio_look.reference_pictures(media, text, store.fetch)
            match = bool(pictures) and studio_look.design_intent(text)  # draw the slides like it
            design = studio.next_design(previous_design(db, project))
            with track_usage() as calls:
                try:
                    if first:
                        reply, plan = studio.ask_plan(text, slides, media, payload.minutes, design, pictures, match)
                    elif match:
                        reply, plan = studio.ask_restyle(text, row.plan_json, media, pictures)
                    else:
                        reply, plan = studio.ask_revision(text, row.plan_json, media, pictures)
                finally:  # an answer that couldn't be used was billed too
                    if calls:
                        row.usage_json = [*(row.usage_json or []),
                                          *(studio.usage_entry("storyboard" if first else "change", c) for c in calls)]
                        db.commit()
    except NoLLMConfigured as e:
        usage().failed("AI_NOT_CONFIGURED")
        raise HTTPException(status_code=503, detail="AI is not set up on this server. You can still edit the storyboard by hand.") from e
    except RateLimited as e:
        usage().failed("AI_RATE_LIMITED")
        raise HTTPException(status_code=503, detail="The AI service is busy. Please try again in a minute.") from e
    except ValueError as e:  # BadPlan, or an answer cut off at the token cap
        usage().failed("AI_EMPTY_RESULT")
        raise HTTPException(status_code=502, detail=str(e) if isinstance(e, studio.BadPlan)
                            else "The AI's answer was too long. Ask for a shorter video, or one change at a time.") from e
    except Exception as e:  # transport / provider error: the text may hold anything, so don't echo it
        usage().failed("AI_PROVIDER_FAILED")
        raise HTTPException(status_code=502, detail="The AI service could not be reached. Please try again.") from e
    db.commit()  # keeps the colour reference across the refresh
    db.refresh(row)
    if _live(row):  # someone pressed Generate while the model was thinking
        raise HTTPException(status_code=409, detail="This video started generating, so your change was not applied.")
    if first:
        plan = studio.first_look(plan, text, media, studio.next_design(previous_design(db, project)))
        if not plan["theme_chosen"]:
            reply = f"{reply} {studio.ASK_LOOK}"
    elif note is not None and studio.reference_palette(media):
        plan = studio.with_palette(plan, studio.reference_palette(media))
    if note and not (has_llm() and studio_look.design_intent(text)):
        reply = f"{note} {reply}"
    # a restyled video is redrawn at once: seeing it is the point of asking
    redraw = (row.session_id is not None and studio_look.design_intent(text) and plan != row.plan_json
              and plan.get("theme_chosen") is not False)
    if redraw:
        reply = f"{reply} I'm updating your video now."
    row.plan_json = plan
    _say(row, "user", text)
    _say(row, "assistant", reply)
    if first and not project.name_locked:
        project.name = plan["title"]
    usage().item_count(len(plan["scenes"]))
    return _queue_generate(db, project, row) if redraw else _save(db, project, row)


def _apply_without_ai(
    db: Session, project: Project, row: StudioProject, text: str, reply: str, plan: dict
) -> StudioOut:
    """Apply a settings change. A new look on a finished video redraws it straight
    away (it costs nothing), so the video the user sees is never the old colours."""
    redraw = row.session_id is not None and _changed_look(row.plan_json, plan)
    row.plan_json = plan
    _say(row, "user", text)
    _say(row, "assistant", f"{reply} I'm updating your video now." if redraw else reply)
    return _queue_generate(db, project, row) if redraw else _save(db, project, row)


def _resume(db: Session, project: Project, row: StudioProject, mode: str, message: str) -> StudioOut:
    """Go on with the message that was waiting for a sign-in."""
    text, minutes = row.login_json["text"], row.login_json["minutes"]
    row.status, row.progress, row.message, row.error_json = "queued", 0.0, message, None
    out = _save(db, project, row)
    enqueue_studio_capture(project.id, row.run_token, text, minutes, mode)
    return out


@router.post("/{project_id}/login", response_model=StudioOut)
def give_login(
    project_id: str, payload: StudioLogin, user: CurrentUser, db: Session = Depends(get_session)
) -> StudioOut:
    """The sign-in the chat asked for. Passed to the worker once, encrypted (see
    app/onetime.py); never stored, logged, or shown to the model."""
    project, row = _row(db, user, project_id)
    if not _asking(row):
        raise HTTPException(status_code=409, detail="No sign-in is needed right now.")
    row.run_token = uuid.uuid4().hex
    try:
        onetime.put(row.run_token, {"username": payload.username.get_secret_value(),
                                    "password": payload.password.get_secret_value()})
    except RedisError:
        raise HTTPException(status_code=503, detail="The sign-in could not be passed on. Please try again.") from None
    row.login_json = {**row.login_json, "tries": int(row.login_json.get("tries") or 0) + 1}
    return _resume(db, project, row, "login", "Waiting to sign in…")


@router.post("/{project_id}/login/skip", response_model=StudioOut)
def skip_login(project_id: str, user: CurrentUser, db: Session = Depends(get_session)) -> StudioOut:
    """Record only what the site shows without signing in."""
    project, row = _row(db, user, project_id)
    if not _asking(row):
        raise HTTPException(status_code=409, detail="No sign-in is needed right now.")
    row.run_token = uuid.uuid4().hex
    return _resume(db, project, row, "public", "Waiting to open the link…")


@router.put("/{project_id}/plan", response_model=StudioOut)
def put_plan(
    project_id: str, payload: StudioPlanPatch, user: CurrentUser, db: Session = Depends(get_session)
) -> StudioOut:
    """Hand edits to the storyboard (no AI)."""
    project, row = _idle(db, user, project_id)
    plan = studio.normalize_plan(payload.plan, _ids(row))
    if not plan["scenes"]:
        raise HTTPException(status_code=422, detail="A video needs at least one scene.")
    row.plan_json = plan
    return _save(db, project, row)


@router.post("/{project_id}/files", response_model=StudioOut)
def attach_file(
    project_id: str, user: CurrentUser, file: UploadFile = File(...), db: Session = Depends(get_session)
) -> StudioOut:
    """Attach a .pptx (its text and pictures become source material) or a picture."""
    project, row = _idle(db, user, project_id)
    name = (file.filename or "file").rsplit("/", 1)[-1][:80]
    file.file.seek(0, 2)
    size = file.file.tell()
    file.file.seek(0)
    if size > MAX_FILE_BYTES:
        usage().failed("FILE_TOO_LARGE", stage="validate")
        raise HTTPException(status_code=413, detail="Files can be up to 60 MB.")
    media = _media(row)

    def add_image(data: bytes, label: str, once: bool = False) -> str | None:
        ext = image_ext(data)
        if ext is None or len(media) >= MAX_MEDIA:
            return None
        n = 1 + max((int(m["id"][3:]) for m in media if m["id"].startswith("img")), default=0)
        key = f"studio/{project_id}/{hashlib.sha1(data).hexdigest() if once else uuid.uuid4().hex}.{ext}"
        same = next((m["id"] for m in media if m.get("key") == key), None)
        if same:  # the same picture again
            return same
        store.write(key, data)
        media.append({"id": f"img{n}", "kind": "picture", "label": label, "key": key,
                      "palette": studio_look.palette_from_images([data])})
        return f"img{n}"

    if name.lower().endswith(".pptx"):
        try:
            slides = read_pptx(file.file)
        except BadPptx as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        if not slides:
            raise HTTPException(status_code=422, detail="This presentation has no visible slides.")
        row.slides_json = [
            {"n": s.n, "title": s.title[:200], "lines": [x[:300] for x in s.lines[:20]], "notes": s.notes[:800],
             "media": [i for i in (add_image(b, f"slide {s.n}: {s.title[:50]}") for b in s.images) if i]}
            for s in slides
        ]
        note = f"I read {len(slides)} slides from {name}. Tell me who the video is for, or just say “make the video”."
    elif name.lower().endswith(".ppt"):
        raise HTTPException(status_code=422, detail="Old .ppt files aren't supported. Save it as .pptx and try again.")
    else:
        data = file.file.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Pictures can be up to 12 MB.")
        mid = add_image(data, name, once=True)  # attached twice is still one picture
        if mid is None:
            raise HTTPException(status_code=422, detail="Attach a .pptx, or a PNG, JPG or WebP picture."
                                if image_ext(data) is None else "This video already has the most pictures it can hold.")
        note = (f"Added the picture {name}. To colour the video like it, say “use it as the theme” "
                f"or choose “Match {name}” under Look.")
    row.media_json = media
    _say(row, "assistant", note)
    return _save(db, project, row)


@router.post("/{project_id}/recording", response_model=StudioOut)
def attach_recording(
    project_id: str, payload: StudioRecording, user: CurrentUser, db: Session = Depends(get_session)
) -> StudioOut:
    """Use the screens of one of the caller's recordings: each of its steps becomes
    a clip the storyboard can show."""
    project, row = _idle(db, user, project_id)
    source = owned_project(db, user, payload.project_id)
    graph = db.scalar(select(WorkflowGraphRow).where(WorkflowGraphRow.project_id == source.id)
                      .order_by(WorkflowGraphRow.version.desc()))
    sess = db.scalar(
        select(CaptureSession).join(MediaAsset, MediaAsset.session_id == CaptureSession.id)
        .where(CaptureSession.project_id == source.id, MediaAsset.kind == "raw_video")
        .order_by(CaptureSession.created_at.desc())
    )
    if graph is None or sess is None or source.id == project_id:
        raise HTTPException(status_code=422, detail="Choose a project with a processed recording.")
    media = [m for m in _media(row) if "session_id" not in m]  # one recording at a time
    for step in graph.graph_json.get("steps", []):
        t0, t1 = float(step.get("t_start") or 0), float(step.get("t_end") or 0)
        if t1 - t0 < 0.5 or len(media) >= MAX_MEDIA:
            continue
        label = " ".join(str(step.get("intent") or step.get("target") or "screen").split())[:70]
        media.append({"id": f"clip{len(media) + 1}", "kind": "clip", "label": f"{label} ({t1 - t0:.0f}s)",
                      "session_id": sess.id, "t0": t0, "t1": t1})
    if not any("session_id" in m for m in media):
        raise HTTPException(status_code=422, detail="That recording has no steps to show yet.")
    row.media_json = media
    if row.plan_json:  # scenes that showed the previous recording lose their clip
        row.plan_json = studio.normalize_plan(row.plan_json, _ids(row))
    _say(row, "assistant", f"I can now show screens from “{source.name}”.")
    return _save(db, project, row)


@router.post("/{project_id}/generate", response_model=StudioOut)
def generate(project_id: str, user: CurrentUser, db: Session = Depends(get_session)) -> StudioOut:
    """Make the video. No AI tokens: drawing and voice both run on this server."""
    project, row = _idle(db, user, project_id)
    if not (row.plan_json or {}).get("scenes"):
        raise HTTPException(status_code=422, detail="Describe the video first.")
    if row.plan_json.get("theme_chosen") is False:
        raise HTTPException(status_code=422, detail="Choose a look for this video first.")
    return _queue_generate(db, project, row)


@router.post("/{project_id}/cancel", response_model=StudioOut)
def cancel(project_id: str, user: CurrentUser, db: Session = Depends(get_session)) -> StudioOut:
    """Stop generating. Scenes already drawn stay cached."""
    project, row = _row(db, user, project_id)
    if row.status == "running" and _live(row):
        row.status, row.message = "cancelling", "Stopping…"
    elif row.status in LIVE or row.status == "needs_login":  # not picked up yet, its worker died, or waiting
        onetime.drop(row.run_token)
        row.status, row.message, row.run_token, row.login_json = "idle", None, None, None
    return _save(db, project, row)
