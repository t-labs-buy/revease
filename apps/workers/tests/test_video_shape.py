"""The final video must never zoom or cut the recording to fit a frame.

Sources carry 10%-thick coloured bands on every edge, so a render that enlarges
and trims the picture shows up as thinner bands. Offline: real ffmpeg, silent TTS.
"""

from __future__ import annotations

import shutil
import subprocess

import cv2
import numpy as np
import pytest

from app.db import SessionLocal
from app.editspec import build_edit_spec
from app.models import CaptureSession, MediaAsset, Project, RenderJob, VideoProject
from app.storage import store
from worker.pipeline.render import (
    _render_media_card,
    corner_radius,
    export_dims,
    insert_fit,
    matches_recording,
    picture_box,
    run_render,
)

COLORS = {"top": (0, 0, 255), "bottom": (255, 0, 0), "left": (0, 255, 0), "right": (0, 255, 255)}
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


# ---- pure sizing ----

@pytest.mark.parametrize("src,res,expected", [
    ((1920, 1080), "source", (1920, 1080)),
    ((1920, 1200), "source", (1920, 1200)),  # 16:10 laptop
    ((1440, 900), "source", (1440, 900)),
    ((2560, 1080), "source", (2560, 1080)),  # ultrawide
    ((1080, 1920), "source", (1080, 1920)),  # portrait recording
    ((1850, 1053), "source", (1850, 1052)),  # odd sizes come out even
    ((640, 400), "source", (1152, 720)),  # small recordings still reach 720
    ((1920, 1200), "1080p", (1728, 1080)),  # resolution still sets the short side
])
def test_match_recording_frame_follows_the_recording(src, res, expected):
    assert export_dims({"export": {"resolution": res}}, src) == expected


def test_older_projects_without_the_setting_match_the_recording():
    assert matches_recording({"aspect": "16:9"}) and matches_recording({})


def test_no_source_falls_back_to_16_9():
    assert export_dims({"export": {"resolution": "1080p"}}, None) == (1920, 1080)


def test_16_9_shape_keeps_the_fixed_frame_with_the_whole_picture_inside():
    spec = {"video_shape": "16:9", "export": {"resolution": "1080p"}}
    frame = export_dims(spec, (1920, 1200))
    assert frame == (1920, 1080)
    assert picture_box(spec, (1920, 1200), frame) == (1728, 1080)  # narrower: sides
    assert picture_box(spec, (2560, 1080), frame) == (1920, 810)  # wider: top and bottom


@pytest.mark.parametrize("src", [(1920, 1080), (1280, 720), (1366, 768)])
def test_16_9_recording_needs_no_picture_box(src):
    spec = {"video_shape": "16:9", "export": {"resolution": "1080p"}}
    assert picture_box(spec, src, export_dims(spec, src)) is None


@pytest.mark.parametrize("aspect,expected", [("9:16", (1080, 1920)), ("1:1", (1080, 1080))])
def test_portrait_and_square_specs_are_unchanged(aspect, expected):
    spec = {"aspect": aspect, "export": {"resolution": "1080p"}}
    assert export_dims(spec, (1920, 1200)) == expected
    assert picture_box(spec, (1920, 1200), expected) is None


# ---- real renders ----

def _make_source(out, w: int, h: int) -> None:
    frame = np.full((h, w, 3), 128, np.uint8)
    bh, bw = round(h * 0.10), round(w * 0.10)
    frame[:bh, :] = COLORS["top"]
    frame[h - bh:, :] = COLORS["bottom"]
    frame[:, :bw] = COLORS["left"]
    frame[:, w - bw:] = COLORS["right"]
    png = out.with_name(f"{out.stem}_bands.png")
    assert cv2.imwrite(str(png), frame)
    subprocess.run(["ffmpeg", "-y", "-loop", "1", "-i", str(png), "-t", "2", "-r", "10",
                    "-pix_fmt", "yuv420p", str(out)], capture_output=True, check=True)


def _render_project(db, w: int, h: int, **over) -> VideoProject:
    p = Project(name="shape")
    db.add(p)
    db.commit()
    sess = CaptureSession(project_id=p.id, source_type="upload", telemetry="absent",
                          status="ready", viewport_json={"w": w, "h": h})
    db.add(sess)
    db.commit()
    key = f"sessions/{sess.id}/raw_video.mp4"
    out = store.local_path(key)
    out.parent.mkdir(parents=True, exist_ok=True)
    _make_source(out, w, h)
    db.add(MediaAsset(session_id=sess.id, kind="raw_video", storage_key=key))
    graph = {"workflow_id": "w", "version": 1, "title": "t", "edges": [], "steps": [{
        "id": "s1", "action": "click", "target": "x", "bbox": [0, 0, 1, 1], "screenshot": None,
        "narration": "Click the button to continue now.", "t_start": 0.0, "t_end": 2.0,
        "confidence": 0.9}]}
    spec = build_edit_spec(graph, {"w": w, "h": h})
    spec["motion_zoom"] = False
    spec.update(over)
    vp = VideoProject(project_id=p.id, graph_version=1, edit_spec_json=spec)
    db.add(vp)
    db.commit()
    db.refresh(vp)
    return vp


def _render(db, vp) -> tuple[dict, np.ndarray]:
    job = RenderJob(video_project_id=vp.id, status="pending")
    db.add(job)
    db.commit()
    db.refresh(job)
    stats = run_render(job.id)
    db.refresh(job)
    png = store.local_path(f"renders/{vp.id}/check_{job.id}.png")
    subprocess.run(["ffmpeg", "-y", "-ss", "1", "-i", str(store.local_path(job.output_key)),
                    "-frames:v", "1", str(png)], capture_output=True, check=True)
    return stats, cv2.imread(str(png))


def _is(pixels: np.ndarray, color) -> np.ndarray:
    return np.abs(pixels.astype(int) - np.array(color)).sum(axis=-1) < 120


def _share(line: np.ndarray, color) -> float:
    return float(_is(line, color).mean())


@needs_ffmpeg
@pytest.mark.parametrize("src", [(1920, 1200), (1440, 900), (1280, 720)])
def test_default_render_keeps_the_whole_picture(src):
    db = SessionLocal()
    try:
        # no captions: one would hide part of the bottom band this measures
        stats, f = _render(db, _render_project(db, *src, captions={"enabled": False}))
        assert stats["dims"] == list(src)
        h, w = f.shape[:2]
        # each band is still its full 10%: nothing was enlarged or cut off
        assert _share(f[:, w // 2], COLORS["top"]) == pytest.approx(0.10, abs=0.01)
        assert _share(f[:, w // 2], COLORS["bottom"]) == pytest.approx(0.10, abs=0.01)
        assert _share(f[h // 2, :], COLORS["left"]) == pytest.approx(0.10, abs=0.01)
        assert _share(f[h // 2, :], COLORS["right"]) == pytest.approx(0.10, abs=0.01)
    finally:
        db.close()


@needs_ffmpeg
def test_16_9_shape_adds_black_sides_without_cutting_the_picture():
    db = SessionLocal()
    try:
        stats, f = _render(db, _render_project(db, 1920, 1200, video_shape="16:9"))
        assert stats["dims"] == [2134, 1200]
        h, w = f.shape[:2]
        side = (w - 1920) // 2
        assert f[h // 2, :side - 2].max() < 30 and f[h // 2, w - side + 2:].max() < 30  # black
        # the bands are 10% of the PICTURE, top to bottom and across its width
        assert _share(f[:, w // 2], COLORS["top"]) == pytest.approx(0.10, abs=0.01)
        assert _share(f[h // 2, side:w - side], COLORS["left"]) == pytest.approx(0.10, abs=0.01)
    finally:
        db.close()


@needs_ffmpeg
def test_16_9_shape_with_a_background_shows_no_black_at_all():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1200, video_shape="16:9",
                             background={"enabled": True, "style": "ocean"})
        _, f = _render(db, vp)
        h, w = f.shape[:2]
        # the row through the middle runs backdrop, picture, backdrop
        assert not (f[h // 2, :20].max(axis=-1) < 40).any()
        assert not (f[h // 2, -20:].max(axis=-1) < 40).any()
        assert not (f[10, :].max(axis=-1) < 40).any()
        # picture is centred and whole: every band is present
        for color, line in ((COLORS["top"], f[:, w // 2]), (COLORS["bottom"], f[:, w // 2]),
                            (COLORS["left"], f[h // 2, :]), (COLORS["right"], f[h // 2, :])):
            assert _share(line, color) > 0.03
    finally:
        db.close()


@needs_ffmpeg
def test_zoom_stays_inside_the_picture_and_leaves_the_sides_alone():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1200, video_shape="16:9")
        spec = dict(vp.edit_spec_json)
        spec["segments"] = [{**spec["segments"][0],
                             "zoom": {"enabled": True, "scale": 2.0, "cx": 0.5, "cy": 0.5, "speed": 5}}]
        vp.edit_spec_json = spec
        db.commit()
        _, f = _render(db, vp)
        h, w = f.shape[:2]
        side = (w - 1920) // 2
        assert f[h // 2, :side - 2].max() < 30  # the side space never zooms
        assert w == 2134 and h == 1200
    finally:
        db.close()


@needs_ffmpeg
def test_16_9_recording_does_not_rerender_when_the_shape_changes():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1280, 720)
        first, _ = _render(db, vp)
        assert first["segments_rendered"] == 1
        vp.edit_spec_json = {**vp.edit_spec_json, "video_shape": "16:9"}
        db.commit()
        second, _ = _render(db, vp)
        assert second["segments_rendered"] == 0 and second["segments_reused"] == 1, second
    finally:
        db.close()


@needs_ffmpeg
def test_other_recordings_rerender_once_when_the_shape_changes():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1440, 900)
        assert _render(db, vp)[0]["segments_rendered"] == 1
        assert _render(db, vp)[0]["segments_rendered"] == 0  # cached
        vp.edit_spec_json = {**vp.edit_spec_json, "video_shape": "16:9"}
        db.commit()
        assert _render(db, vp)[0]["segments_rendered"] == 1
        assert _render(db, vp)[0]["segments_rendered"] == 0  # cached again
    finally:
        db.close()


@needs_ffmpeg
def test_cropped_scene_renders_inside_the_16_9_frame():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1200, video_shape="16:9",
                             crops=[{"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5}])
        stats, f = _render(db, vp)
        h, w = f.shape[:2]
        side = (w - 1920) // 2
        assert stats["dims"] == [2134, 1200]
        assert f[h // 2, :side - 2].max() < 30  # frame sides stay black
        assert np.abs(f[h // 2, w // 2].astype(int) - 128).max() < 25  # the cropped grey centre
    finally:
        db.close()


@needs_ffmpeg
def test_image_element_is_placed_on_the_picture_not_the_frame():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1200, video_shape="16:9")
        key = f"projects/{vp.project_id}/mark.png"
        path = store.local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        white = np.full((100, 100, 3), 255, np.uint8)
        assert cv2.imwrite(str(path), white)
        spec = dict(vp.edit_spec_json)
        spec["elements"] = [{"id": "e", "type": "image", "media_key": key,
                             "x": 0.4, "y": 0.4, "w": 0.1, "h": 0.1}]
        vp.edit_spec_json = spec
        db.commit()
        _, f = _render(db, vp)
        h, w = f.shape[:2]
        side = (w - 1920) // 2
        # 45% across the PICTURE, not 45% across the wider frame
        x = side + int(1920 * 0.45)
        y = int(1200 * 0.45)
        assert f[y, x].min() > 200, f[y, x]
    finally:
        db.close()


# ---- inserted full-screen clips ----

@pytest.mark.parametrize("item,expected", [
    ({"type": "video"}, "contain"),
    ({"type": "video", "fit": "cover"}, "contain"),  # saved automatically, never chosen
    ({"type": "video", "fit": "contain"}, "contain"),
    ({"type": "video", "fit": "fill"}, "cover"),
    ({"type": "image", "fit": "contain"}, "contain"),  # images are unchanged
    ({"type": "image", "fit": "cover"}, "cover"),
    ({"type": "image"}, "cover"),
    ({"type": "image", "nobg": True}, "contain"),
])
def test_insert_fit(item, expected):
    assert insert_fit(item) == expected


def _banded_clip(key: str, w: int = 1280, h: int = 720) -> str:
    path = store.local_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    _make_source(path, w, h)
    return key


def _card_frame(tmp_path, tag: str, media_type: str = "video", **kw) -> np.ndarray:
    key = f"cards/{tag}.mp4"
    _banded_clip(key)
    clip, _ = _render_media_card(key, media_type, 1000, (1920, 1200), tmp_path, tag, **kw)
    png = tmp_path / f"{tag}.png"
    subprocess.run(["ffmpeg", "-y", "-ss", "0.5", "-i", str(clip), "-frames:v", "1", str(png)],
                   capture_output=True, check=True)
    return cv2.imread(str(png))


@needs_ffmpeg
def test_whole_clip_keeps_its_edges_and_shows_black_in_the_gap(tmp_path):
    f = _card_frame(tmp_path, "whole", fit="contain")
    assert f.shape[:2] == (1200, 1920)
    assert f[20, 960].max() < 30  # the 60 px gap above a 16:9 clip
    assert abs(_share(f[600, :], COLORS["left"]) - 0.10) < 0.02  # left edge not cut
    assert abs(_share(f[600, :], COLORS["right"]) - 0.10) < 0.02


@needs_ffmpeg
def test_whole_clip_on_a_background_has_margins_on_all_four_sides(tmp_path):
    f = _card_frame(tmp_path, "bg", fit="contain", background={"enabled": True, "style": "indigo"})
    # a 1280x720 clip in 88% of 1920x1200 comes out 1689x950, centred
    for y, x in ((60, 960), (1140, 960), (600, 60), (600, 1860)):
        px = f[y, x]
        assert px.max() > 40, (y, x, px)  # background, not black
        for color in COLORS.values():
            assert not _is(px[None, :], color).any(), (y, x, px)  # and not the clip
    assert _share(f[600, :], COLORS["left"]) == pytest.approx(0.088, abs=0.01)  # edge not cut
    assert _share(f[:, 960], COLORS["top"]) == pytest.approx(0.079, abs=0.01)


@needs_ffmpeg
def test_whole_clip_on_a_matching_frame_still_shows_the_background(tmp_path):
    key = _banded_clip("cards/same.mp4", 1920, 1200)
    clip, _ = _render_media_card(key, "video", 1000, (1920, 1200), tmp_path, "same", fit="contain",
                                 background={"enabled": True, "style": "indigo"})
    png = tmp_path / "same.png"
    subprocess.run(["ffmpeg", "-y", "-ss", "0.5", "-i", str(clip), "-frames:v", "1", str(png)],
                   capture_output=True, check=True)
    f = cv2.imread(str(png))
    assert f[30, 960].max() > 40 and not _is(f[30, 960][None, :], COLORS["top"]).any()


@needs_ffmpeg
def test_fill_still_fills_the_frame_and_cuts_the_edges(tmp_path):
    f = _card_frame(tmp_path, "fill", fit="cover")
    assert f[20, 960].max() > 40  # no gap: the clip's own top band reaches the edge
    assert _share(f[600, :], COLORS["left"]) < 0.07  # enlarged, so the edge is cut


@needs_ffmpeg
def test_changing_a_clips_fit_rerenders_no_scenes():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1200)
        key = _banded_clip(f"projects/{vp.project_id}/intro.mp4")
        item = {"id": "i", "type": "video", "media_key": key, "position": "start", "duration_ms": 1000}
        vp.edit_spec_json = {**vp.edit_spec_json, "inserts": [item]}
        db.commit()
        first, _ = _render(db, vp)
        assert first["inserts"] == 1 and first["segments_rendered"] >= 1
        vp.edit_spec_json = {**vp.edit_spec_json, "inserts": [{**item, "fit": "fill"}]}
        db.commit()
        again, _ = _render(db, vp)
        assert again["segments_rendered"] == 0, again
        assert again["segments_reused"] == first["segments_rendered"]
    finally:
        db.close()


def _image_frame(tmp_path, tag: str, **kw) -> np.ndarray:
    key = f"cards/{tag}.png"
    path = store.local_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    assert cv2.imwrite(str(path), np.full((1200, 1920, 3), 255, np.uint8))  # white, frame-shaped
    clip, _ = _render_media_card(key, "image", 1000, (1920, 1200), tmp_path, tag, **kw)
    png = tmp_path / f"{tag}.png"
    subprocess.run(["ffmpeg", "-y", "-ss", "0.5", "-i", str(clip), "-frames:v", "1", str(png)],
                   capture_output=True, check=True)
    return cv2.imread(str(png))


@needs_ffmpeg
def test_whole_image_on_a_background_has_margins_on_all_four_sides(tmp_path):
    f = _image_frame(tmp_path, "imgbg", fit="contain", background={"enabled": True, "style": "indigo"})
    for y, x in ((30, 960), (1170, 960), (600, 40), (600, 1880)):
        assert 40 < f[y, x].max() and f[y, x].min() < 230, (y, x, f[y, x])  # background
    assert f[600, 960].min() > 240  # the image itself


@needs_ffmpeg
def test_image_without_a_background_stays_as_it_was(tmp_path):
    f = _image_frame(tmp_path, "imgplain", fit="contain")
    assert f[30, 960].min() > 240  # frame-shaped image still fills the frame
    off = _image_frame(tmp_path, "imgoff", fit="contain", background={"enabled": False, "style": "indigo"})
    assert off[30, 960].min() > 240


@needs_ffmpeg
def test_filled_image_ignores_the_background(tmp_path):
    f = _image_frame(tmp_path, "imgfill", fit="cover", background={"enabled": True, "style": "indigo"})
    assert f[30, 960].min() > 240


# ---- rounded corners on a backdrop ----

BG = {"enabled": True, "style": "indigo"}


def _corner_is_background(f: np.ndarray, frame_w: int, frame_h: int, pic_w: int, pic_h: int) -> None:
    """The picture's very corner shows backdrop; just along its edges is picture."""
    x0, y0 = (frame_w - pic_w) // 2, (frame_h - pic_h) // 2
    for cx, cy in ((x0 + 1, y0 + 1), (x0 + pic_w - 2, y0 + 1), (x0 + 1, y0 + pic_h - 2),
                   (x0 + pic_w - 2, y0 + pic_h - 2)):
        px = f[cy, cx]
        for color in COLORS.values():
            assert not _is(px[None, :], color).any(), (cx, cy, px)
    assert _is(f[y0 + 3, frame_w // 2][None, :], COLORS["top"]).any()  # edge itself is intact
    assert _is(f[frame_h // 2, x0 + 3][None, :], COLORS["left"]).any()


def test_corner_radius_scales_with_the_picture():
    assert corner_radius(1591) == 22
    assert corner_radius(100) == 2


@needs_ffmpeg
def test_scene_on_a_background_has_rounded_corners():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1200, background=BG)
        _, f = _render(db, vp)
        _corner_is_background(f, 1920, 1200, 1689, 1056)
    finally:
        db.close()


@needs_ffmpeg
def test_scene_without_a_background_keeps_square_corners():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1200)
        _, f = _render(db, vp)
        assert _is(f[1, 1][None, :], COLORS["left"]).any() or _is(f[1, 1][None, :], COLORS["top"]).any()
    finally:
        db.close()


@needs_ffmpeg
def test_added_video_on_a_background_has_rounded_corners(tmp_path):
    f = _card_frame(tmp_path, "round", fit="contain", background=BG)
    _corner_is_background(f, 1920, 1200, 1689, 950)


@needs_ffmpeg
def test_added_image_on_a_background_has_rounded_corners(tmp_path):
    f = _image_frame(tmp_path, "imgr", fit="contain", background=BG)
    x0, y0 = (1920 - 1689) // 2, (1200 - 1056) // 2
    assert f[y0 + 1, x0 + 1].min() < 230  # corner: backdrop
    assert f[y0 + 3, 960].min() > 240  # edge: the white image


@needs_ffmpeg
def test_see_through_logo_keeps_its_transparency(tmp_path):
    key = "cards/cutout.png"
    path = store.local_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    logo = np.zeros((400, 400, 4), np.uint8)
    logo[150:250, 150:250] = (255, 255, 255, 255)  # opaque square, clear around it
    assert cv2.imwrite(str(path), logo)
    clip, _ = _render_media_card(key, "image", 1000, (1920, 1200), tmp_path, "cutout", fit="contain", background=BG)
    png = tmp_path / "cutout_frame.png"
    subprocess.run(["ffmpeg", "-y", "-ss", "0.5", "-i", str(clip), "-frames:v", "1", str(png)],
                   capture_output=True, check=True)
    f = cv2.imread(str(png))
    assert f[600, 960].min() > 240  # the logo
    assert f[300, 960].min() < 230  # clear area shows the backdrop, not a block


@needs_ffmpeg
def test_zoomed_scene_on_a_background_keeps_rounded_corners():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1200, background=BG)
        spec = dict(vp.edit_spec_json)
        spec["segments"] = [{**spec["segments"][0], "zoom": {"enabled": True, "scale": 2.0, "cx": 0.5, "cy": 0.5}}]
        vp.edit_spec_json = spec
        db.commit()
        _, f = _render(db, vp)
        x0, y0 = (1920 - 1689) // 2, (1200 - 1056) // 2
        assert f[y0 + 1, x0 + 1].max() > 40
        assert np.abs(f[y0 + 1, x0 + 1].astype(int) - f[y0 - 5, x0 - 5].astype(int)).max() < 40  # backdrop
    finally:
        db.close()


@needs_ffmpeg
def test_rounding_does_not_rerender_a_project_without_a_background():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1200)
        first, _ = _render(db, vp)
        again, _ = _render(db, vp)
        assert first["segments_rendered"] == 1
        assert again["segments_rendered"] == 0 and again["segments_reused"] == 1
    finally:
        db.close()


@pytest.mark.skipif(
    "drawtext" not in subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout,
    reason="this ffmpeg cannot draw text",
)
def test_text_element_is_drawn_on_the_picture():
    db = SessionLocal()
    try:
        el = {"id": "t", "type": "text", "text": "HELLO WORLD", "x": 0.3, "y": 0.4, "w": 0.4, "h": 0.2,
              "size": 0.1, "color": "#ff00ff"}
        vp = _render_project(db, 1920, 1200, captions={"enabled": False}, elements=[el])
        _, f = _render(db, vp)
        assert _is(f[480:720, 576:1344], (255, 0, 255)).mean() > 0.01  # magenta letters in the video
    finally:
        db.close()


# ---- brand ----

def test_brand_background_resolves_to_the_brand_colour():
    from worker.pipeline.render import resolve_background

    spec = {"background": {"enabled": True, "style": "brand"}, "brand": {"bg_color": "#12AB34"}}
    assert resolve_background(spec)["color"] == "12ab34"
    plain = {"background": {"enabled": True, "style": "ocean"}}
    assert resolve_background(plain) is plain["background"]  # unchanged: old hashes hold
    assert resolve_background({"background": {"enabled": True, "style": "brand"}})["color"] == "0b0f1a"


def test_indigo_and_sunset_match_the_editor():
    from worker.pipeline.render import BG_PRESETS

    assert BG_PRESETS["indigo"] == ("1E8F8E", "16283C")
    assert BG_PRESETS["sunset"] == ("f97316", "16283C")


def _brand_spec(color: str = "#ff00ff", **brand) -> dict:
    return {"background": {"enabled": True, "style": "brand"},
            "brand": {"name": "Acme", "bg_color": color, **brand}}


@needs_ffmpeg
def test_brand_background_is_the_brand_colour_in_the_video():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1200, **_brand_spec())
        _, f = _render(db, vp)
        assert _is(f[20, 960][None, :], (255, 0, 255)).all()  # BGR magenta margin
    finally:
        db.close()


@needs_ffmpeg
def test_changing_the_brand_colour_rerenders_and_other_edits_do_not():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1280, 720, **_brand_spec("#ff00ff"))
        first, _ = _render(db, vp)
        assert first["segments_rendered"] == 1
        vp.edit_spec_json = {**vp.edit_spec_json, "brand": {**vp.edit_spec_json["brand"], "name": "Renamed"}}
        db.commit()
        same, _ = _render(db, vp)
        assert same["segments_rendered"] == 0  # the name doesn't change a frame
        vp.edit_spec_json = {**vp.edit_spec_json, "brand": {**vp.edit_spec_json["brand"], "bg_color": "#00ff00"}}
        db.commit()
        again, f = _render(db, vp)
        assert again["segments_rendered"] == 1
        assert _is(f[10, 640][None, :], (0, 255, 0)).all()
    finally:
        db.close()


@needs_ffmpeg
def test_uploaded_brand_logo_is_placed_on_scenes():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1080)
        key = f"packages/p_{vp.id}/logo.png"
        path = store.local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        assert cv2.imwrite(str(path), np.full((100, 300, 3), (255, 255, 0), np.uint8))  # BGR cyan
        vp.edit_spec_json = {**vp.edit_spec_json,
                             "brand": {"name": "Acme", "logo_key": key, "logo_position": "Top Left"}}
        db.commit()
        _, f = _render(db, vp)
        assert _is(f[28 + 60, 28 + 30][None, :], (255, 255, 0)).all()  # 120 px tall at 28 px in
    finally:
        db.close()


def test_logo_size_is_clamped_and_margin_follows_the_frame():
    from worker.pipeline.render import LOGO_SIZE_DEFAULT, _logo_box, logo_size_pct

    assert logo_size_pct(None) == LOGO_SIZE_DEFAULT
    assert logo_size_pct({"logo_size": 6}) == 6
    assert logo_size_pct({"logo_size": 500}) == 30 and logo_size_pct({"logo_size": 0.1}) == 3
    assert logo_size_pct({"logo_size": "big"}) == LOGO_SIZE_DEFAULT
    assert _logo_box(1080, LOGO_SIZE_DEFAULT) == (120, 28)  # unchanged default
    assert _logo_box(1052, LOGO_SIZE_DEFAULT) == (116, 27)
    assert _logo_box(720, 5) == (36, 19)


@needs_ffmpeg
def test_brand_logo_size_and_corner_follow_the_spec():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1080)
        key = f"packages/p_{vp.id}/logo.png"
        path = store.local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        assert cv2.imwrite(str(path), np.full((100, 300, 3), (255, 255, 0), np.uint8))
        brand = {"name": "Acme", "logo_key": key, "logo_position": "Bottom Right"}
        vp.edit_spec_json = {**vp.edit_spec_json, "brand": brand}
        db.commit()
        _render(db, vp)
        # half the default height (60 px), bottom-right, 28 px in
        vp.edit_spec_json = {**vp.edit_spec_json, "brand": {**brand, "logo_size": 50 / 9}}
        db.commit()
        stats, f = _render(db, vp)
        assert stats["segments_rendered"] == 1  # the size is part of the clip
        assert _is(f[1080 - 28 - 30, 1920 - 28 - 90][None, :], (255, 255, 0)).all()  # inside
        assert not _is(f[1080 - 28 - 75, 1920 - 28 - 90][None, :], (255, 255, 0)).all()  # was logo at 120 px
    finally:
        db.close()


def test_dragged_logo_position_is_read_and_clamped():
    from worker.pipeline.render import logo_xy

    assert logo_xy(None) is None and logo_xy({"logo_x": 0.5}) is None
    assert logo_xy({"logo_x": "a", "logo_y": 0.2}) is None
    assert logo_xy({"logo_x": 0.25, "logo_y": 0.5}) == (0.25, 0.5)
    assert logo_xy({"logo_x": -1, "logo_y": 3}) == (0.0, 1.0)


@needs_ffmpeg
def test_dragged_logo_lands_where_it_was_dropped_and_stays_in_frame():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1080)
        key = f"packages/p_{vp.id}/logo.png"
        path = store.local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        assert cv2.imwrite(str(path), np.full((100, 300, 3), (255, 255, 0), np.uint8))  # 360x120 placed
        brand = {"name": "Acme", "logo_key": key, "logo_x": 0.5, "logo_y": 0.5}
        vp.edit_spec_json = {**vp.edit_spec_json, "brand": brand}
        db.commit()
        _, f = _render(db, vp)
        assert _is(f[540 + 60, 960 + 180][None, :], (255, 255, 0)).all()  # top-left at the middle
        assert not _is(f[540 - 10, 960 + 180][None, :], (255, 255, 0)).all()
        # dropped past the corner: pushed back inside, flush with the bottom-right
        vp.edit_spec_json = {**vp.edit_spec_json, "brand": {**brand, "logo_x": 1, "logo_y": 1}}
        db.commit()
        stats, f = _render(db, vp)
        assert stats["segments_rendered"] == 1
        assert _is(f[1080 - 5, 1920 - 5][None, :], (255, 255, 0)).all()
    finally:
        db.close()


def test_svg_aspect_comes_from_the_viewbox_or_size():
    from worker.pipeline.render import _svg_aspect

    assert round(_svg_aspect('<svg viewBox="0 0 871.21 197.94">'), 2) == 4.40
    assert _svg_aspect('<svg width="300px" height="100px">') == 3
    assert _svg_aspect("<svg>") == 1.0
    assert _svg_aspect('<svg viewBox="0 0 10 0">') == 1.0


def _has_librsvg() -> bool:
    out = subprocess.run(["ffmpeg", "-hide_banner", "-decoders"], capture_output=True, text=True).stdout
    return "librsvg" in out


@needs_ffmpeg
def test_svg_brand_logo_is_converted_and_placed():
    if not _has_librsvg():
        pytest.skip("this ffmpeg has no librsvg; an SVG logo is skipped there")
    db = SessionLocal()
    try:
        vp = _render_project(db, 1920, 1080)
        key = f"packages/p_{vp.id}/logo.svg"
        path = store.local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        # viewBox only, no width/height — how logos usually come; 3:1 cyan bar
        path.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 100">'
                        '<rect width="300" height="100" fill="#00ffff"/></svg>')
        vp.edit_spec_json = {**vp.edit_spec_json,
                             "brand": {"name": "Acme", "logo_key": key, "logo_position": "Top Left"}}
        db.commit()
        _, f = _render(db, vp)
        assert _is(f[28 + 60, 28 + 300][None, :], (255, 255, 0)).all()  # 360x120, not squashed
        again, _ = _render(db, vp)
        assert again["segments_rendered"] == 0  # the converted PNG is reused
    finally:
        db.close()


@needs_ffmpeg
def test_unreadable_brand_logo_is_skipped_not_fatal():
    db = SessionLocal()
    try:
        vp = _render_project(db, 1280, 720)
        key = f"packages/p_{vp.id}/logo.svg"
        path = store.local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("this is not an image")
        vp.edit_spec_json = {**vp.edit_spec_json, "brand": {"name": "Acme", "logo_key": key}}
        db.commit()
        stats, _ = _render(db, vp)
        assert stats["segments_rendered"] == 1  # the video is still made
    finally:
        db.close()
