"""A chat message with a link: record the pages, then write the storyboard.

Runs in the worker because filming a site takes a minute and needs Chrome. It is
still one message -> at most one model call (see app/studio.py). When nothing can
be recorded the chat says why and no storyboard is written: a video made up from
the address alone is exactly what the user did not ask for.

When a page wants a sign-in the job ends as `needs_login` (no model call made) and
the chat asks for one; the answer starts this job again with mode="login", or
mode="public" to go on without.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select

from app import onetime, studio, studio_look
from app.db import SessionLocal, init_db
from app.llm import RateLimited, has_llm, track_usage
from app.models import Project, StudioProject
from app.storage import store
from app.studio_history import previous_design
from app.usage_tracking import current as usage, email_for_user_id, tracked
from worker.pipeline.progress import Cancelled, CancelWatch, Heartbeat, Reporter, check_cancelled
from worker.pipeline.webcapture import CaptureError, Section, capture_pages
from worker.pipeline.weblogin import SignInNeeded

log = logging.getLogger("refract.pipeline.studio_capture")


@tracked("ai_video", "write_storyboard", "storyboard.written", "project", entity_id="project_id")
def run_studio_capture(
    project_id: str, token: str, text: str, minutes: float, mode: str = "ask"
) -> dict[str, Any]:
    init_db()
    db = SessionLocal()
    try:
        row = db.scalar(select(StudioProject).where(StudioProject.project_id == project_id))
        if row is None or row.run_token != token or row.status != "queued":
            usage().skip()  # deleted, cancelled, superseded, or a redelivered copy
            return {"project_id": project_id, "skipped": True}
        row.status, row.message = "running", "Opening the page…"
        db.commit()
        project = db.get(Project, project_id)
        usage().identify(email_for_user_id(db, project.user_id))
        try:
            with Heartbeat(StudioProject, row.id), CancelWatch(StudioProject, row.id) as watch:
                CancelWatch.active = watch
                scenes = _write(db, project, row, text, minutes, mode, token)
            usage().item_count(scenes)
            return {"project_id": project_id, "scenes": scenes}
        except Cancelled:
            db.rollback()
            _finish(db, row, None)
            usage().skip()
            return {"project_id": project_id, "cancelled": True}
        except SignInNeeded as e:
            db.rollback()
            _ask_login(db, row, e, text, minutes)
            usage().skip()  # not finished yet: waiting for the user
            return {"project_id": project_id, "needs_login": e.why}
        except CaptureError as e:
            db.rollback()
            _finish(db, row, f"I couldn't record that link, so I haven't made a storyboard. {e}")
            usage().failed("PAGE_CAPTURE_FAILED", stage="execute")
        except RateLimited as e:
            db.rollback()
            _finish(db, row, "The AI service is busy. Please send your message again in a minute.")
            usage().failed(exc=e)
        except studio.BadPlan as e:
            db.rollback()
            _finish(db, row, str(e))
            usage().failed("AI_EMPTY_RESULT")
        except Exception as e:
            log.exception("AI video %s: reading the link failed", project_id)
            db.rollback()
            _finish(db, row, "Something went wrong while making the storyboard. Please send your message again.")
            usage().failed(exc=e)
        finally:
            CancelWatch.active = None
        return {"project_id": project_id, "error": True}
    finally:
        db.close()


MAX_LOGIN_TRIES = 3  # so this can't be used to guess passwords, or lock an account


def _ask_login(db, row: StudioProject, need: SignInNeeded, text: str, minutes: float) -> None:
    tries = int((row.login_json or {}).get("tries") or 0)
    stop = {
        "code": f"{need.host} also asks for a verification code, which I can't enter for you.",
        "provider": f"The sign-in is handled by another site ({need.host}), which I can't use for you.",
        "insecure": f"{need.host} doesn't use a secure connection (https), so I won't type a password there.",
    }.get(need.why)
    if stop is None and need.why == "wrong" and tries >= MAX_LOGIN_TRIES:
        stop = f"That sign-in didn't work on {need.host} after {tries} tries, so I've stopped to avoid locking the account."
    if stop:
        row.login_json = None
        _finish(db, row, f"{stop} You can record those screens yourself with Auto Record in the browser extension, "
                         "then choose that recording below.")
        return
    reason = (f"That username or password didn't work on {need.host}. Please check them and try again."
              if need.why == "wrong" else
              f"Your link opens a sign-in page on {need.host}. I need a username and password to get past it and "
              "record the screens you asked for.")
    row.login_json = {"host": need.host, "reason": reason, "text": text, "minutes": minutes, "tries": tries}
    row.status, row.progress, row.message = "needs_login", None, None
    row.messages_json = [*(row.messages_json or []), {"role": "assistant", "text": reason}]
    db.commit()


def _finish(db, row: StudioProject, reply: str | None) -> None:
    if reply:
        row.messages_json = [*(row.messages_json or []), {"role": "assistant", "text": reply}]
    row.status, row.progress, row.message = "idle", None, None
    db.commit()


def _store(project_id: str, sections: list[Section]) -> list[dict[str, Any]]:
    """Keep the clips and describe them as storyboard media."""
    media = []
    for i, s in enumerate(sections):
        base = f"studio/{project_id}/web/{uuid.uuid4().hex}"
        for path, key in ((s.video, f"{base}.mp4"), (s.thumb, f"{base}.jpg")):
            dst = store.local_path(key)
            dst.parent.mkdir(parents=True, exist_ok=True)
            path.replace(dst)
            store.commit(key)
        media.append({"id": f"web{i + 1}", "kind": "clip", "label": s.label, "key": f"{base}.jpg",
                      "video_key": f"{base}.mp4", "t0": 0.0, "t1": s.seconds, "url": s.url, "text": s.text})
    return media


def _write(db, project: Project, row: StudioProject, text: str, minutes: float, mode: str, token: str) -> int:
    report = Reporter(StudioProject, row.id)
    pages = 0

    def on_page(name: str) -> None:
        nonlocal pages
        pages += 1
        report(min(0.7, 0.1 + 0.2 * (pages - 1)), f"Recording {name[:60]}…")

    login = None
    if mode == "login":
        given, host = onetime.take(token), (row.login_json or {}).get("host")
        login = {**given, "host": host} if given and host else None  # expired: asks again
    sections, notes = capture_pages(studio.find_urls(text), text,
                                    store.local_path(f"studio/{project.id}/work/web"), on_page,
                                    login=login, public_only=mode == "public")
    row.login_json = None
    check_cancelled()
    web = _store(project.id, sections)
    media = [*(m for m in row.media_json or [] if not m.get("video_key")), *web]
    slides = list(row.slides_json or [])
    first = not (row.plan_json or {}).get("scenes")
    report(0.75, "Writing the storyboard…")
    design = studio.next_design(previous_design(db, project))
    pictures = studio_look.reference_pictures(media, text, store.fetch)
    if has_llm():
        row.ai_calls = (row.ai_calls or 0) + 1
        db.commit()  # counted even when the call then fails: it may have been billed
        with track_usage() as calls:
            try:
                reply, plan = (studio.ask_plan(text, slides, media, minutes, design, pictures,
                                               bool(pictures) and studio_look.design_intent(text)) if first
                               else studio.ask_revision(text, row.plan_json, media, pictures))
            finally:  # an answer that couldn't be used was billed too
                if calls:
                    row.usage_json = [*(row.usage_json or []),
                                      *(studio.usage_entry("storyboard" if first else "change", c) for c in calls)]
                    db.commit()
    else:
        reply = ("No AI key is set up on this server, so each recorded screen became a scene with the page's "
                 "own words. You can edit them below.")
        plan = studio.offline_page_plan(media)
    check_cancelled()
    palette = studio.reference_palette(media)
    if first:
        plan = studio.first_look(studio.ensure_screens(plan, [m["id"] for m in web]), text, media, design)
        if not plan["theme_chosen"]:
            reply = f"{reply} {studio.ASK_LOOK}"
    elif palette and (studio_look.youtube_ids(text) or studio.wants_reference(text)):
        plan = studio.with_palette(plan, palette)
    row.media_json, row.plan_json = media, plan
    if first and not project.name_locked:
        project.name = plan["title"]
    recorded = f"I recorded {len(web)} screen{'s' if len(web) != 1 else ''} from the link."
    _finish(db, row, " ".join([recorded, reply, *notes]))
    return len(plan["scenes"])
