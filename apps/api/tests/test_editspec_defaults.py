"""A new project's edit spec starts plain: no intro/outro cards and no automatic
zooms until the user opts in. Click positions are still kept as zoom targets."""

from __future__ import annotations

from app.editspec import build_edit_spec

GRAPH = {
    "version": 1,
    "title": "Demo",
    "steps": [
        {"id": "s1", "action": "click", "target": "Save", "narration": "Click save.",
         "t_start": 0.0, "t_end": 3.0, "bbox": [100, 100, 40, 20]},
    ],
}


def test_cards_and_auto_zoom_are_off_by_default():
    spec = build_edit_spec(GRAPH, {"w": 1280, "h": 720})
    assert spec["intro"]["enabled"] is False
    assert spec["outro"]["enabled"] is False
    assert spec["motion_zoom"] is False


def test_click_zoom_is_off_but_keeps_its_target():
    spec = build_edit_spec(GRAPH, {"w": 1280, "h": 720})
    zoom = spec["segments"][0]["zoom"]
    assert zoom["enabled"] is False
    # centre of the 40x20 box at (100,100) in a 1280x720 viewport
    assert (zoom["cx"], zoom["cy"]) == (round(120 / 1280, 4), round(110 / 720, 4))


def test_export_defaults_to_high_quality_at_the_recording_size():
    spec = build_edit_spec(GRAPH, {"w": 1280, "h": 720})
    assert spec["export"] == {"quality": "high", "resolution": "source"}


# ---- per-scene voice ----

def test_scene_voice_falls_back_to_the_project_voice():
    from app.editspec import scene_voice

    voice = {"voice_id": "af_sarah", "speed": 1.1, "use_original": False}
    assert scene_voice(voice, {}) == voice
    assert scene_voice(voice, {"voice_id": "  "}) == voice
    assert scene_voice(voice, {"voice_id": 7}) == voice
    assert scene_voice(voice, {"voice_id": "am_adam"}) == {**voice, "voice_id": "am_adam"}


def test_voice_signature_is_unchanged_without_scene_voices():
    from app.editspec import voice_signature

    seg = {"source_start_ms": 0, "source_end_ms": 1000, "words": ["Hi"], "removed": []}
    plain = voice_signature({"segments": [seg]})
    assert voice_signature({"segments": [{**seg, "voice_id": ""}]}) == plain  # no key churn
    assert voice_signature({"segments": [{**seg, "voice_id": "am_adam"}]}) != plain


def test_changing_one_scenes_voice_dirties_only_that_scene():
    from app.editspec import mark_dirty

    segs = [{"step_id": f"s{i}", "words": ["Hi"], "removed": [], "zoom": {}} for i in range(3)]
    old = {"voice": {"voice_id": "af_sarah"}, "segments": segs}
    new = {"voice": {"voice_id": "af_sarah"},
           "segments": [segs[0], {**segs[1], "voice_id": "am_adam"}, segs[2]]}
    assert [s["dirty"] for s in mark_dirty(old, new)["segments"]] == [False, True, False]
