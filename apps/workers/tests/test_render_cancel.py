"""Cancelling an export: a queued job never runs, a running one stops at its
next checkpoint (or kills its ffmpeg), and what was finished stays cached so the
next export reuses it. A killed encode must not leave a truncated clip behind:
clips are reused whenever their file exists."""

from __future__ import annotations

import shutil
import threading
import time

import pytest

from app.db import SessionLocal
from app.models import RenderJob
from tests.test_render import _setup
from worker.pipeline import render
from worker.pipeline.progress import CancelWatch, Cancelled

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _job(db, vp, status="pending") -> RenderJob:
    job = RenderJob(video_project_id=vp.id, status=status)
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def test_a_job_cancelled_while_queued_never_renders():
    db = SessionLocal()
    try:
        job = _job(db, _setup(db), status="cancelled")
        assert render.run_render(job.id) == {"render_job_id": job.id, "cancelled": True}
        db.refresh(job)
        assert job.status == "cancelled" and job.output_key is None
    finally:
        db.close()


def test_cancel_mid_render_stops_and_the_next_export_reuses_finished_scenes(monkeypatch):
    db = SessionLocal()
    try:
        vp = _setup(db)
        calls = {"n": 0}
        real = render.check_cancelled

        def cancel_at_second_scene():
            calls["n"] += 1
            # checkpoints: 3 voiceovers, then "Rendering scene 1", "scene 2", ...
            if calls["n"] == 5:
                raise Cancelled()
            real()

        monkeypatch.setattr(render, "check_cancelled", cancel_at_second_scene)
        job = _job(db, vp)
        assert render.run_render(job.id)["cancelled"] is True
        db.refresh(job)
        assert job.status == "cancelled" and job.output_key is None

        monkeypatch.setattr(render, "check_cancelled", real)
        stats = render.run_render(_job(db, vp).id)
        assert stats["segments_reused"] == 1 and stats["segments_rendered"] == 2, stats
    finally:
        db.close()


def test_a_cancelled_ffmpeg_is_killed_and_its_partial_output_removed(tmp_path):
    out = tmp_path / "seg_000_abc.mp4"
    watch = CancelWatch(RenderJob, "no-such-job")
    CancelWatch.active = watch
    try:
        threading.Timer(0.6, watch.cancelled.set).start()
        t0 = time.monotonic()
        with pytest.raises(Cancelled):
            render._run(["ffmpeg", "-y", "-re", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=30",
                         "-pix_fmt", "yuv420p", str(out)])
        assert time.monotonic() - t0 < 5  # killed, not run to its 30s end
        assert not out.exists()
    finally:
        CancelWatch.active = None


def test_the_watch_notices_a_cancelled_row():
    db = SessionLocal()
    try:
        job = _job(db, _setup(db), status="running")
        with CancelWatch(RenderJob, job.id, every=0.05) as watch:
            watch.check()  # running: nothing to do
            job.status = "cancelling"
            db.commit()
            assert watch.cancelled.wait(2)
            with pytest.raises(Cancelled):
                watch.check()
        assert CancelWatch.active is None
    finally:
        db.close()
