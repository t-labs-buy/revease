"""Per-scene speed and hold-at-end, set in the editor's scene inspector. Changing
one scene's timing must re-render that scene only, stay drift-free (the hold is
part of the scene's audio slot, so build_timeline still sums exactly), and a
scene with neither set must keep its old audio file name — and so its clip hash."""

from __future__ import annotations

import shutil

import pytest

from app.db import SessionLocal
from app.editspec import mark_dirty, scene_timing, voice_signature
from app.models import RenderJob
from tests.test_render import _probe_s, _setup
from worker.pipeline.render import compute_step_audio, run_render


def test_scene_timing_defaults_and_clamps():
    assert scene_timing({}) == (1.0, 0)
    assert scene_timing({"speed": None, "hold_ms": None}) == (1.0, 0)
    assert scene_timing({"speed": 9, "hold_ms": 60_000}) == (1.5, 5000)
    assert scene_timing({"speed": 0.1, "hold_ms": -5}) == (0.75, 0)
    assert scene_timing({"speed": "fast"}) == (1.0, 0)


def test_unset_timing_keeps_the_voice_signature():
    seg = {"step_id": "a", "words": ["Hi"], "removed": [], "source_start_ms": 0, "source_end_ms": 900}
    base = voice_signature({"segments": [seg]})
    assert voice_signature({"segments": [{**seg, "speed": 1.0, "hold_ms": 0}]}) == base
    assert voice_signature({"segments": [{**seg, "hold_ms": 500}]}) != base


def test_timing_change_marks_only_that_scene_dirty():
    old = {"segments": [{"step_id": "a", "words": ["x"]}, {"step_id": "b", "words": ["y"]}]}
    new = {"segments": [{"step_id": "a", "words": ["x"]}, {"step_id": "b", "words": ["y"], "speed": 1.25}]}
    out = mark_dirty(old, new)
    assert [s["dirty"] for s in out["segments"]] == [False, True]


def test_silent_scene_speed_and_hold_set_its_length(tmp_path):
    seg = {"step_id": "s", "words": [], "removed": [], "source_start_ms": 0, "source_end_ms": 3000}
    kw = dict(work=tmp_path, src_video=None, pace=1.0, voice={"voice_id": "v"}, use_original=False)
    assert compute_step_audio(seg, **kw).duration_ms == 3000
    assert compute_step_audio({**seg, "speed": 1.5}, **kw).duration_ms == 2000
    assert compute_step_audio({**seg, "hold_ms": 1200}, **kw).duration_ms == 4200


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_one_scenes_timing_rerenders_only_it_and_stays_drift_free():
    db = SessionLocal()
    try:
        vp = _setup(db)
        job = RenderJob(video_project_id=vp.id, status="pending")
        db.add(job)
        db.commit()
        first = run_render(job.id)
        assert first["segments_rendered"] == 3

        spec = {**vp.edit_spec_json, "segments": [dict(s) for s in vp.edit_spec_json["segments"]]}
        spec["segments"][1]["hold_ms"] = 1500
        spec["segments"][1]["speed"] = 1.25
        vp.edit_spec_json = mark_dirty(vp.edit_spec_json, spec)
        db.commit()

        job2 = RenderJob(video_project_id=vp.id, status="pending")
        db.add(job2)
        db.commit()
        db.refresh(job2)
        second = run_render(job2.id)
        assert second["segments_rendered"] == 1 and second["segments_reused"] == 2, second
        db.refresh(job2)

        expected = (spec["intro"]["duration_ms"] + second["expected_body_ms"]
                    + spec["outro"]["duration_ms"]) / 1000.0
        assert abs(_probe_s(job2.output_key) - expected) < 0.7
    finally:
        db.close()
