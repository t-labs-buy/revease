"""AI Video generation. Chrome is not part of the suite, so drawing is replaced by
a plain colour clip of the same length; everything around it is real."""

from __future__ import annotations

import subprocess
import uuid

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import CaptureSession, Project, StudioProject, VideoProject, WorkflowGraphRow
from app.storage import store
from app.studio import normalize_plan
from worker.pipeline import studio_job, studio_render
from worker.pipeline.studio_render import FPS, SceneJob


@pytest.fixture
def drawn(monkeypatch):
    names: list[str] = []

    async def fake(jobs, clips, on_progress):
        for j in jobs:
            names.append(j.scene["id"])
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=teal:s=320x180:r={FPS}",
                            "-frames:v", str(j.frames_n), "-pix_fmt", "yuv420p", str(clips / j.clip_name())], check=True)

    monkeypatch.setattr(studio_render, "_draw_all", fake)
    return names


PLAN = normalize_plan({"title": "Demo", "scenes": [
    {"type": "hook", "lines": ["Hello"], "narration": "So this is right, like, the start."},
    {"type": "points", "title": "Why", "points": ["A"], "narration": "Here is why it matters."},
    {"type": "outro", "title": "Bye"},
]})


def make(plan=PLAN) -> str:
    with SessionLocal() as db:
        p = Project(name="Demo")
        db.add(p)
        db.flush()
        db.add(StudioProject(project_id=p.id, plan_json=plan))
        db.commit()
        return p.id


def run(pid: str, **changes) -> dict:
    token = uuid.uuid4().hex
    with SessionLocal() as db:
        row = db.scalar(select(StudioProject).where(StudioProject.project_id == pid))
        row.status, row.run_token = "queued", token
        for k, v in changes.items():
            setattr(row, k, v)
        db.commit()
    return studio_job.run_studio(pid, token)


def get(model, pid: str):
    with SessionLocal() as db:
        return db.scalars(select(model).where(model.project_id == pid)).all()[-1]


def test_makes_a_project_the_editor_can_open(drawn):
    pid = make()
    assert run(pid)["drawn"] == 3
    row, sess, vp = get(StudioProject, pid), get(CaptureSession, pid), get(VideoProject, pid)
    assert row.status == "ready" and row.session_id == sess.id and sess.status == "ready"
    segs = vp.edit_spec_json["segments"]
    assert [s["step_id"] for s in segs] == ["s1", "s2", "s3"]
    assert segs[1]["made_for"] == "Here is why it matters."
    assert segs[0]["removed"] == []  # written narration has no filler words to strike
    assert vp.edit_spec_json["captions"]["enabled"] is False
    assert store.exists(vp.edit_spec_json["music"]["storage_key"])


def test_footage_lasts_exactly_as_long_as_the_render_gives_each_scene(drawn, tmp_path):
    """Otherwise the render would speed up or freeze the picture under the voice."""
    from worker.pipeline.render import compute_step_audio

    pid = make()
    run(pid)
    spec = get(VideoProject, pid).edit_spec_json
    for seg in spec["segments"][:2]:
        slot = compute_step_audio(seg, work=tmp_path, src_video=None, pace=spec["pace"], voice=spec["voice"], use_original=False)
        assert abs(seg["source_end_ms"] - seg["source_start_ms"] - slot.duration_ms) <= 1000 / FPS


def test_generating_again_redraws_only_what_changed_and_keeps_editor_settings(drawn):
    pid = make()
    run(pid)
    with SessionLocal() as db:
        vp = db.scalar(select(VideoProject).where(VideoProject.project_id == pid))
        spec = dict(vp.edit_spec_json)
        spec["captions"] = {"enabled": True}
        spec["voice"] = {**spec["voice"], "voice_id": "bm_george"}
        vp.edit_spec_json = spec
        db.commit()
    drawn.clear()
    plan = {**PLAN, "scenes": [PLAN["scenes"][0], {**PLAN["scenes"][1], "title": "Why now"}, PLAN["scenes"][2]]}
    out = run(pid, plan_json=plan)
    assert drawn == ["s2"] and out["reused"] == 2
    spec = get(VideoProject, pid).edit_spec_json
    assert spec["captions"]["enabled"] and spec["voice"]["voice_id"] == "bm_george"
    with SessionLocal() as db:
        assert db.query(CaptureSession).filter_by(project_id=pid).count() == 1
        assert db.query(WorkflowGraphRow).filter_by(project_id=pid).count() == 2


def test_narration_edited_in_the_editor_wins_unless_the_storyboard_changed_it():
    spec = {"segments": [{"step_id": "s1", "words": ["Edited."], "removed": []},
                         {"step_id": "s2", "words": ["Edited."], "removed": []}]}
    before = {"s1": "Old one.", "s2": "Old two."}
    plan = {"scenes": [{"id": "s1", "narration": "Old one."}, {"id": "s2", "narration": "New from chat."}, {"id": "s9", "narration": "x"}]}
    out = studio_job._adopt_editor_script(plan, spec, before)
    assert [s["narration"] for s in out["scenes"]] == ["Edited.", "New from chat.", "x"]


def test_stale_and_repeated_deliveries_do_nothing(drawn):
    pid = make()
    assert studio_job.run_studio(pid, "wrong")["skipped"]
    assert studio_job.run_studio("gone", "x")["skipped"]
    run(pid)
    assert studio_job.run_studio(pid, get(StudioProject, pid).run_token)["skipped"]


def test_a_failure_is_shown_and_can_be_retried(drawn, monkeypatch):
    pid = make()
    with monkeypatch.context() as m:
        m.setattr(studio_job, "join_clips", lambda *a: (_ for _ in ()).throw(RuntimeError("/secret/path")))
        assert "error" in run(pid)
    row = get(StudioProject, pid)
    assert row.status == "error" and "secret" not in row.error_json["error"] and row.session_id is None
    drawn.clear()
    run(pid)
    assert drawn == [] and get(StudioProject, pid).status == "ready"  # every clip was kept


def test_cancel_while_drawing(drawn, monkeypatch):
    from worker.pipeline.progress import Cancelled

    pid = make()

    async def cancelled(*a):
        raise Cancelled()

    monkeypatch.setattr(studio_render, "_draw_all", cancelled)
    assert run(pid)["cancelled"] and get(StudioProject, pid).status == "idle"


def test_a_missing_picture_falls_back_to_text(drawn):
    plan = normalize_plan({"scenes": [{"type": "media", "media": "img1", "title": "T", "narration": "x"}]}, {"img1"})
    pid = make(plan)
    run(pid, media_json=[{"id": "img1", "kind": "picture", "label": "x", "key": "studio/x/gone.png"}])
    assert get(StudioProject, pid).status == "ready"


def test_clip_names_follow_what_is_on_screen():
    job = lambda **kw: SceneJob(**{**dict(index=1, scene={"id": "s1", "type": "points", "title": "A", "narration": "n"},  # noqa: E731
                                          theme="tarento", frames_n=60, speech_s=1.0, dark=True, prev_dark=True, last=False), **kw})
    base = job().clip_name()
    assert job(scene={"id": "s7", "type": "points", "title": "A", "narration": "same length"}, index=2).clip_name() == base
    assert job(theme="violet").clip_name() != base
    assert job(frames_n=61).clip_name() != base
