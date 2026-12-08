"""Generate an AI Video: storyboard -> footage, graph and edit spec, so the result
is an ordinary project the editor opens.

The picture is drawn here without sound. The voice, captions and music are the
editor's: each scene becomes a graph step whose narration is the script, and the
render speaks it. For the two to line up, a scene's footage must last exactly as
long as the render will give it, so its length comes from the render's own
`compute_step_audio`, fed the same speed and hold the segment is saved with.

Generating again reuses the session and keeps what the user set in the editor
(voice, look, music, overlays). A narration line edited there wins over the
storyboard's, unless the storyboard's own line changed since.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from sqlalchemy import func, select

from app.db import SessionLocal, init_db
from app.editspec import build_edit_spec, effective_script, scene_timing, tokenize
from app.models import CaptureSession, MediaAsset, Project, StudioProject, VideoProject, WorkflowGraphRow
from app.storage import store
from app.usage_tracking import current as usage, email_for_user_id, tracked
from refract_workflow_graph import assert_valid
from worker.pipeline import media as media_stage
from worker.pipeline.progress import Cancelled, CancelWatch, Heartbeat, Reporter, check_cancelled
from worker.pipeline.render import compute_step_audio
from worker.pipeline.studio_music import write_loop
from worker.pipeline.studio_render import FPS, SceneJob, draw_scenes, extract_clip, is_dark, join_clips

log = logging.getLogger("refract.pipeline.studio")

HOLD_MS = 700  # a beat to take the screen in before the next scene
SILENT_MS = 3500  # a scene with nothing to say


@tracked("ai_video", "generate_ai_video", "ai_video.generated", "project", entity_id="project_id")
def run_studio(project_id: str, token: str) -> dict[str, Any]:
    init_db()
    db = SessionLocal()
    try:
        row = db.scalar(select(StudioProject).where(StudioProject.project_id == project_id))
        if row is None or row.run_token != token or row.status != "queued":
            usage().skip()  # deleted, cancelled, superseded, or a redelivered copy
            return {"project_id": project_id, "skipped": True}
        row.status, row.message = "running", "Starting…"
        db.commit()
        project = db.get(Project, project_id)
        usage().identify(email_for_user_id(db, project.user_id))
        try:
            with Heartbeat(StudioProject, row.id), CancelWatch(StudioProject, row.id):
                stats = _generate(db, project, row)
            row.status, row.progress, row.message = "ready", 1.0, "Your video is ready"
            db.commit()
            usage().item_count(stats["scenes"])
            return stats
        except Cancelled:
            db.rollback()
            row.status, row.message, row.progress = "idle", None, None
            db.commit()
            usage().skip()
            return {"project_id": project_id, "cancelled": True}
        except Exception as e:
            log.exception("AI video %s failed", project_id)
            db.rollback()
            row.status, row.message = "error", "Generating failed"
            row.error_json = {"error": "The video could not be generated. Please try again.", "detail": str(e)[:500]}
            db.commit()
            usage().failed(exc=e)
            return {"project_id": project_id, "error": str(e)}
        finally:
            CancelWatch.active = None
    finally:
        db.close()


def _adopt_editor_script(plan: dict, spec: dict, spoken_before: dict[str, str]) -> dict:
    """The plan with narration the user rewrote in the editor. `spoken_before` is
    what each scene said when the current video was made. Pure."""
    edited = {s.get("step_id"): effective_script(s.get("words", []), s.get("removed", []))
              for s in spec.get("segments", [])}
    scenes = []
    for sc in plan["scenes"]:
        old, new = spoken_before.get(sc["id"]), edited.get(sc["id"])
        keep = old is not None and new is not None and new != old and " ".join(tokenize(sc["narration"])) == old
        scenes.append({**sc, "narration": new} if keep else sc)
    return {**plan, "scenes": scenes}


def _pictures(db, row: StudioProject, scene: dict, scratch) -> tuple[list, str]:
    m = next((x for x in row.media_json or [] if x["id"] == scene.get("media")), None)
    if m is None or scene["type"] != "media":
        return [], ""
    if m["kind"] == "picture":
        path = store.fetch(m["key"])
        return ([path], m["key"]) if path else ([], "")
    key = m.get("video_key")  # a recorded web page; else a stretch of a recording
    if not key:
        asset = db.scalar(select(MediaAsset).where(MediaAsset.session_id == m["session_id"], MediaAsset.kind == "raw_video"))
        key = asset.storage_key if asset else None
    src = store.fetch(key) if key else None
    if src is None:  # the recording was deleted since
        return [], ""
    tag = hashlib.sha1(f"{key}|{m['t0']}|{m['t1']}".encode()).hexdigest()[:16]
    frames = extract_clip(src, m["t0"], m["t1"], scratch / "frames" / tag)
    return frames, tag if frames else ""


def _block_pictures(db, row: StudioProject, scene: dict, scratch) -> tuple[dict, list, str]:
    """A layout slide's image blocks: each gets one still, referred to by number."""
    ids = list(dict.fromkeys(b["media"] for b in scene["blocks"] if b.get("media")))
    found: dict[str, int] = {}
    paths, tags = [], []
    for mid in ids:
        got, tag = _pictures(db, row, {"type": "media", "media": mid}, scratch)
        if got:
            found[mid] = len(paths)
            paths.append(got[0])
            tags.append(tag)
    blocks = [{**b, "pic": found[b["media"]]} if b.get("media") in found else b for b in scene["blocks"]]
    return {**scene, "blocks": blocks}, paths, "|".join(tags)


def _generate(db, project: Project, row: StudioProject) -> dict[str, Any]:
    report = Reporter(StudioProject, row.id)
    vp = db.scalar(select(VideoProject).where(VideoProject.project_id == project.id))
    old_spec = (vp.edit_spec_json or {}) if vp else {}
    old_steps = {s["id"]: " ".join(tokenize(s.get("narration") or ""))
                 for s in _latest_graph_steps(db, project.id)}
    plan = _adopt_editor_script(row.plan_json, old_spec, old_steps)
    scenes = plan["scenes"]
    # The plan's voice leads until the user picks another in the editor.
    built_voice = (row.built_json or {}).get("voice_id")
    voice = dict(old_spec.get("voice") or {})
    if not voice or voice.get("voice_id") == built_voice:
        voice["voice_id"] = plan["voice_id"]
    voice = {"speed": 1.0, **voice, "use_original": False}
    pace = float(old_spec.get("pace") or 1.0)
    old_segs = {s.get("step_id"): s for s in old_spec.get("segments", [])}

    # 1. voice: how long each scene must last
    jobs: list[SceneJob] = []
    scratch = store.local_path(f"studio/{project.id}/work")
    voice_work = scratch / "voice"
    voice_work.mkdir(parents=True, exist_ok=True)
    for i, sc in enumerate(scenes):
        check_cancelled()
        report(0.15 * i / len(scenes), f"Recording the voice · {i + 1} of {len(scenes)}")
        speed, hold = scene_timing(old_segs.get(sc["id"]) or {"hold_ms": HOLD_MS})
        audio = compute_step_audio(
            {"step_id": sc["id"], "words": tokenize(sc["narration"]), "removed": [], "source_start_ms": 0,
             "source_end_ms": SILENT_MS, "speed": speed, "hold_ms": hold},
            work=voice_work, src_video=None, pace=pace, voice=voice, use_original=False)
        ms, speech = audio.duration_ms, audio.duration_ms - (audio.gap_ms or 800)
        pics, tag = _pictures(db, row, sc, scratch)
        if sc["type"] == "layout":
            sc, pics, tag = _block_pictures(db, row, sc, scratch)
        if sc["type"] == "media" and not pics:
            sc = {**sc, "type": "points", "points": sc.get("points", [])}
        dark = is_dark(sc, i)
        look = plan["palette"] if plan["theme"] == "custom" else plan["theme"]
        jobs.append(SceneJob(i, sc, look, max(FPS, round(ms * FPS / 1000)), speech / 1000, dark,
                             jobs[-1].dark if jobs else dark, i == len(scenes) - 1, pics, tag,
                             plan.get("design", "glass")))

    # 2. picture
    report(0.15, "Drawing the scenes…")
    sub = report.sub(0.15, 0.9)
    clips, drawn = draw_scenes(jobs, scratch / "clips",
                               lambda f: sub(f, f"Drawing the scenes · {round(f * 100)}%"))
    check_cancelled()

    # 3. assemble into the project's session
    report(0.92, "Putting it together…")
    sess = db.get(CaptureSession, row.session_id) if row.session_id else None
    if sess is None:
        sess = CaptureSession(project_id=project.id, source_type="studio", status="processing",
                              viewport_json={"w": 1920, "h": 1080})
        db.add(sess)
        db.flush()
    version = (db.scalar(select(func.max(WorkflowGraphRow.version))
                         .where(WorkflowGraphRow.project_id == project.id)) or 0) + 1
    # a new name each time: browsers cache media by URL
    base = f"sessions/{sess.id}/studio_v{version}"
    join_clips(clips, store.local_path(f"{base}.mp4"))
    media_stage.make_proxy(store.local_path(f"{base}.mp4"), store.local_path(f"{base}_proxy.mp4"))
    for kind, key in (("raw_video", f"{base}.mp4"), ("proxy", f"{base}_proxy.mp4")):
        store.commit(key)
        asset = db.scalar(select(MediaAsset).where(MediaAsset.session_id == sess.id, MediaAsset.kind == kind))
        if asset:
            asset.storage_key = key
        else:
            db.add(MediaAsset(session_id=sess.id, kind=kind, storage_key=key))

    steps, at = [], 0
    for job in jobs:
        sc = job.scene
        steps.append({"id": sc["id"], "action": "custom",
                      "target": sc["title"] or " ".join(sc.get("lines", [])) or sc["type"].title(),
                      "narration": sc["narration"], "t_start": round(at / FPS, 4),
                      "t_end": round((at + job.frames_n) / FPS, 4), "review_status": "accepted"})
        at += job.frames_n
    graph = {"workflow_id": f"wf_{sess.id[:8]}", "version": version, "title": plan["title"], "steps": steps,
             "edges": [{"from": a["id"], "to": b["id"]} for a, b in zip(steps, steps[1:])]}
    assert_valid(graph)
    db.add(WorkflowGraphRow(project_id=project.id, version=version, graph_json=graph))
    sess.duration_ms, sess.status = round(at * 1000 / FPS), "ready"

    music_key = f"projects/{project.id}/studio_music.mp3"
    if plan["music"] and not store.exists(music_key):
        write_loop(store.local_path(music_key))
        store.commit(music_key)
    spec = _edit_spec(graph, old_spec, voice, plan, music_key, (row.built_json or {}).get("music"), project.name)
    if vp is None:
        db.add(VideoProject(project_id=project.id, graph_version=version, edit_spec_json=spec))
    else:
        vp.graph_version, vp.edit_spec_json = version, spec
    row.session_id, row.plan_json, row.built_json = sess.id, plan, plan
    db.commit()
    _tidy(scratch / "clips", {c.name for c in clips})
    return {"project_id": project.id, "scenes": len(scenes), "drawn": drawn, "reused": len(scenes) - drawn}


def _edit_spec(graph: dict, old: dict, voice: dict, plan: dict, music_key: str, built_music: bool | None,
               name: str) -> dict:
    """A fresh spec for the new footage, carrying over what the user set. Pure."""
    spec = build_edit_spec(graph, {"w": 1920, "h": 1080})
    old_segs = {s.get("step_id"): s for s in old.get("segments", [])}
    for seg in spec["segments"]:
        prev = old_segs.get(seg["step_id"])
        # this narration was written, not spoken: "right" or "so" in it is no filler word
        seg.update(removed=[], hold_ms=prev.get("hold_ms", 0) if prev else HOLD_MS,
                   # tells the editor this line fits its footage exactly: no "too long" warning
                   made_for=effective_script(seg["words"], []))
        if prev and prev.get("speed"):
            seg["speed"] = prev["speed"]
        if prev and prev.get("skipped"):
            seg["skipped"] = prev["skipped"]
    if old:  # crops, trims and timed elements are tied to the old footage's clock: not carried
        for k in ("aspect", "export", "captions", "pace", "background", "music", "inserts", "overlays"):
            if k in old:
                spec[k] = old[k]
    else:
        spec["captions"] = {"enabled": False}  # the words are already on screen
    if built_music is None or built_music != plan["music"]:  # new, or switched in the chat
        spec["music"] = {**spec["music"], "enabled": plan["music"],
                         "storage_key": spec["music"].get("storage_key") or music_key}
    spec["voice"] = voice
    spec["title"] = name
    return spec


def _latest_graph_steps(db, project_id: str) -> list[dict]:
    graph = db.scalar(select(WorkflowGraphRow).where(WorkflowGraphRow.project_id == project_id)
                      .order_by(WorkflowGraphRow.version.desc()))
    return graph.graph_json.get("steps", []) if graph else []


def _tidy(clips_dir, used: set[str]) -> None:
    """Keep the clips in use plus the most recent others (undo is common)."""
    spare = sorted((p for p in clips_dir.glob("*.mp4") if p.name not in used), key=lambda p: -p.stat().st_mtime)
    for p in spare[40:]:
        p.unlink(missing_ok=True)
