"""The Stop button: a stopped render leaves nothing behind, never damages the last
finished video, and is not retried. Offline: real ffmpeg, silent TTS."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import time

import pytest
from sqlalchemy import update

from app.db import SessionLocal
from app.editspec import build_edit_spec
from app.models import CaptureSession, MediaAsset, Project, RenderJob, VideoProject
from app.storage import store
from worker.pipeline import render
from worker.pipeline.smoothzoom import apply_zoom

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _project(db, name: str = "stop", scenes: int = 3) -> VideoProject:
    p = Project(name=name)
    db.add(p)
    db.commit()
    sess = CaptureSession(project_id=p.id, source_type="upload", telemetry="absent",
                          status="ready", viewport_json={"w": 640, "h": 360})
    db.add(sess)
    db.commit()
    key = f"sessions/{sess.id}/raw_video.mp4"
    out = store.local_path(key)
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=10:duration=3",
                    "-pix_fmt", "yuv420p", str(out)], capture_output=True, check=True)
    db.add(MediaAsset(session_id=sess.id, kind="raw_video", storage_key=key))
    steps = [{"id": f"s{i}", "action": "click", "target": "x", "bbox": [0, 0, 1, 1], "screenshot": None,
              "narration": f"Scene number {i} of {name}.", "t_start": float(i), "t_end": i + 1.0,
              "confidence": 0.9} for i in range(scenes)]
    spec = build_edit_spec({"workflow_id": "w", "version": 1, "title": "t", "edges": [], "steps": steps},
                           {"w": 640, "h": 360})
    spec["motion_zoom"] = False
    vp = VideoProject(project_id=p.id, graph_version=1, edit_spec_json=spec)
    db.add(vp)
    db.commit()
    db.refresh(vp)
    return vp


def _job(db, vp, **kw) -> RenderJob:
    job = RenderJob(video_project_id=vp.id, status="pending", **kw)
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def _flag(job_id: str) -> None:
    with SessionLocal() as s:
        s.execute(update(RenderJob).where(RenderJob.id == job_id).values(stop_requested=1))
        s.commit()


def _stop_after_scenes(monkeypatch, job_id: str, scenes: int) -> None:
    """Click Stop for real once `scenes` scenes are made, and wait for the watcher."""
    real = render._render_segment
    done = {"n": 0}

    def wrapped(*a, **k):
        out = real(*a, **k)
        done["n"] += 1
        if done["n"] == scenes:
            _flag(job_id)
            end = time.monotonic() + 5
            while not render._stop_event.is_set() and time.monotonic() < end:
                time.sleep(0.05)
        return out

    monkeypatch.setattr(render, "_render_segment", wrapped)


def _work(vp) -> set[str]:
    return {p.name for p in store.local_path(f"renders/{vp.id}").iterdir()}


def _sha(key: str) -> str:
    return hashlib.sha256(store.local_path(key).read_bytes()).hexdigest()


def test_stop_midway_leaves_nothing_and_does_not_raise(monkeypatch):
    db = SessionLocal()
    try:
        vp = _project(db, "first")
        job = _job(db, vp)
        _stop_after_scenes(monkeypatch, job.id, 1)
        result = render.run_render(job.id)  # returns: an exception would make Celery retry
        assert result == {"render_job_id": job.id, "stopped": True}
        db.refresh(job)
        assert job.status == "stopped" and job.output_key is None
        assert _work(vp) == set()
    finally:
        db.close()


def test_stop_keeps_the_last_video_and_its_scenes(monkeypatch):
    db = SessionLocal()
    try:
        vp = _project(db, "second")
        first = _job(db, vp)
        assert render.run_render(first.id)["segments_rendered"] == 3
        db.refresh(first)
        before = _sha(first.output_key)
        files = _work(vp)

        spec = dict(vp.edit_spec_json)
        spec["segments"] = [{**s, "words": ["A", "changed", "line", str(i)], "removed": []}
                            for i, s in enumerate(spec["segments"])]
        vp.edit_spec_json = spec
        db.commit()
        job = _job(db, vp)
        _stop_after_scenes(monkeypatch, job.id, 2)
        render.run_render(job.id)
        db.refresh(job)
        assert job.status == "stopped"
        assert _work(vp) == files  # the two scenes it made are gone, the old ones are not
        assert _sha(first.output_key) == before
    finally:
        db.close()


def test_stopped_scenes_are_made_again_and_finished_ones_reused(monkeypatch):
    db = SessionLocal()
    try:
        vp = _project(db, "third")
        first = _job(db, vp)
        render.run_render(first.id)
        spec = dict(vp.edit_spec_json)
        seg = {**spec["segments"][0], "words": ["New", "first", "line"], "removed": []}
        vp.edit_spec_json = {**spec, "segments": [seg, *spec["segments"][1:]]}
        db.commit()
        stopped = _job(db, vp)
        _stop_after_scenes(monkeypatch, stopped.id, 1)
        render.run_render(stopped.id)
        monkeypatch.undo()
        again = _job(db, vp)
        stats = render.run_render(again.id)
        assert stats["segments_rendered"] == 1 and stats["segments_reused"] == 2, stats
    finally:
        db.close()


def test_stop_with_nothing_changed_cannot_damage_the_same_named_video(monkeypatch):
    """Unchanged content gets the same file name as the last video."""
    db = SessionLocal()
    try:
        vp = _project(db, "fourth")
        first = _job(db, vp)
        render.run_render(first.id)
        db.refresh(first)
        before = _sha(first.output_key)
        job = _job(db, vp)
        real = render._join_cmd

        def stop_at_join(*a, **k):
            render._stop_event.set()
            return real(*a, **k)

        monkeypatch.setattr(render, "_join_cmd", stop_at_join)
        render.run_render(job.id)
        db.refresh(job)
        assert job.status == "stopped"
        assert _sha(first.output_key) == before
    finally:
        db.close()


def test_a_click_just_before_saving_still_stops():
    db = SessionLocal()
    try:
        vp = _project(db, "fifth", scenes=1)
        first = _job(db, vp)
        render.run_render(first.id)
        job = _job(db, vp)
        # the flag is read directly at the end, whatever the watcher saw
        import worker.pipeline.progress as progress

        original = progress.StopWatch.__init__

        def slow(self, model, row_id, event, every=1.0):
            original(self, model, row_id, event, every=3600)  # the watcher never fires

        progress.StopWatch.__init__ = slow
        try:
            real_join = render._join_cmd

            def flag_at_join(*a, **k):
                _flag(job.id)
                return real_join(*a, **k)

            render._join_cmd = flag_at_join
            try:
                result = render.run_render(job.id)
            finally:
                render._join_cmd = real_join
        finally:
            progress.StopWatch.__init__ = original
        assert result.get("stopped") is True
    finally:
        db.close()


def test_job_stopped_while_queued_never_starts(monkeypatch):
    db = SessionLocal()
    try:
        vp = _project(db, "sixth", scenes=1)
        job = _job(db, vp, stop_requested=1)
        monkeypatch.setattr(render, "_render_segment", lambda *a, **k: pytest.fail("must not run"))
        assert render.run_render(job.id)["stopped"] is True
        db.refresh(job)
        assert job.status == "stopped"
    finally:
        db.close()


def test_new_voice_audio_is_deleted_but_cached_audio_stays(monkeypatch):
    db = SessionLocal()
    try:
        vp = _project(db, "seventh")
        first = _job(db, vp)
        render.run_render(first.id)
        render._tts_made = None
        cached = {p.name for p in (store.root / "tts").iterdir()}
        spec = dict(vp.edit_spec_json)
        seg = {**spec["segments"][0], "words": ["Brand", "new", "voice", "line"], "removed": []}
        vp.edit_spec_json = {**spec, "segments": [seg, *spec["segments"][1:]]}
        db.commit()
        job = _job(db, vp)
        _stop_after_scenes(monkeypatch, job.id, 1)
        render.run_render(job.id)
        assert {p.name for p in (store.root / "tts").iterdir()} == cached
    finally:
        db.close()


def test_a_real_failure_is_still_an_error(monkeypatch):
    db = SessionLocal()
    try:
        vp = _project(db, "eighth", scenes=1)
        job = _job(db, vp)

        def boom(*a, **k):
            raise RuntimeError("segment failed")

        monkeypatch.setattr(render, "_render_segment", boom)
        with pytest.raises(RuntimeError):
            render.run_render(job.id)
        db.refresh(job)
        assert job.status == "error"
    finally:
        db.close()


def test_a_stopped_run_does_not_affect_the_next_one(monkeypatch):
    assert not render._stop_event.is_set()
    assert render._tts_made is None
    db = SessionLocal()
    try:
        vp = _project(db, "ninth", scenes=1)
        job = _job(db, vp)
        _stop_after_scenes(monkeypatch, job.id, 1)
        render.run_render(job.id)
        assert not render._stop_event.is_set() and render._tts_made is None
        monkeypatch.undo()
        again = _job(db, vp)
        assert render.run_render(again.id)["segments_rendered"] == 1
    finally:
        db.close()


def test_stop_kills_a_running_ffmpeg_quickly():
    render._stop_event.clear()
    timer = render.threading.Timer(0.3, render._stop_event.set)
    timer.start()
    start = time.monotonic()
    try:
        with pytest.raises(render.RenderStopped):
            render._run(["ffmpeg", "-y", "-re", "-f", "lavfi", "-i", "testsrc=rate=10:duration=60",
                         "-f", "null", "-"])
    finally:
        timer.cancel()
        render._stop_event.clear()
    assert time.monotonic() - start < 5


def test_run_still_reports_failure_and_success_without_a_stop():
    assert render._run(["ffmpeg", "-version"]) is True
    assert render._run(["ffmpeg", "-i", "/nonexistent/file.mp4"]) is False


def test_stop_interrupts_a_zoom_part_way(tmp_path):
    src = tmp_path / "a.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=2",
                    "-pix_fmt", "yuv420p", str(src)], capture_output=True, check=True)
    calls = {"n": 0}

    def stop_on_tenth():
        calls["n"] += 1
        if calls["n"] == 10:
            raise render.RenderStopped()

    with pytest.raises(render.RenderStopped):
        apply_zoom(src, tmp_path / "b.mp4", scale=1.5, cx=0.5, cy=0.5, dur_s=2.0, ease_s=0.5,
                   check_stop=stop_on_tenth)
    assert calls["n"] == 10


# ---- per-scene voice ----

def test_changing_one_scenes_voice_rerenders_only_that_scene():
    db = SessionLocal()
    try:
        vp = _project(db, "voices")
        first = _job(db, vp)
        assert render.run_render(first.id)["segments_rendered"] == 3
        spec = dict(vp.edit_spec_json)
        spec["segments"] = [spec["segments"][0], {**spec["segments"][1], "voice_id": "am_adam"},
                            spec["segments"][2]]
        vp.edit_spec_json = spec
        db.commit()
        stats = render.run_render(_job(db, vp).id)
        assert stats["segments_rendered"] == 1 and stats["segments_reused"] == 2, stats
    finally:
        db.close()


def test_scene_voice_reaches_the_voice_engine(monkeypatch):
    seen = []
    real = render.synth_step

    def spy(text, **kw):
        seen.append(kw["voice_id"])
        return real(text, **kw)

    monkeypatch.setattr(render, "synth_step", spy)
    db = SessionLocal()
    try:
        vp = _project(db, "voices2", scenes=2)
        spec = dict(vp.edit_spec_json)
        spec["voice"] = {**spec["voice"], "voice_id": "af_sarah"}
        spec["segments"] = [spec["segments"][0], {**spec["segments"][1], "voice_id": "am_adam"}]
        vp.edit_spec_json = spec
        db.commit()
        render.run_render(_job(db, vp).id)
        assert seen == ["af_sarah", "am_adam"]
    finally:
        db.close()
