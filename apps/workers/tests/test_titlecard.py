"""Title card templates: the pure layout, and the render keeping plain cards as they were."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from worker.pipeline import render
from worker.pipeline.titlecard import dark_ink, ink_on, layout, template_of, wrap

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
DIMS = (1920, 1080)


def test_unknown_or_missing_template_means_the_plain_card():
    assert template_of({"type": "title"}) is None
    assert template_of({"template": "fancy"}) is None
    assert template_of({"template": "split"}) == "split"


def test_wrap_breaks_long_titles_and_cuts_with_an_ellipsis():
    assert wrap("Short", 100, 1600, "bold", 3) == ["Short"]
    lines = wrap("word " * 60, 100, 800, "bold", 2)
    assert len(lines) == 2 and lines[-1].endswith("…")
    assert wrap("caps please", 50, 1600, "caps", 1) == ["CAPS PLEASE"]
    assert wrap("", 50, 1600, "regular", 2) == []


def test_ink_stays_readable_on_pale_brand_colours():
    assert dark_ink("16283C") == "16283C"
    assert dark_ink("F5E663") == "16283C"  # a pale brand colour isn't used for text on light
    assert ink_on("16283C") == "FFFFFF" and ink_on("FFFFFF") == "16283C"


def _inside(card, w, h):
    for t in card["texts"]:
        assert 0 <= t["y"] and t["y"] + t["size"] * 1.2 <= h + 1, t
    for r in card["rects"]:
        assert r["x"] >= 0 and r["y"] >= 0 and r["x"] + r["w"] <= w and r["y"] + r["h"] <= h, r


@pytest.mark.parametrize("template", ["classic", "split", "bold"])
@pytest.mark.parametrize("dims", [(1920, 1080), (1080, 1920), (1280, 720)])
def test_every_template_stays_inside_the_frame(template, dims):
    item = {"template": template, "title": "Creating a test suite for the A2A integration flow",
            "subtitle": "Execute a suite and read the results", "label": "Part 2"}
    card = layout(item, dims, None, True, 4.4)
    _inside(card, *dims)
    assert any(t["text"] for t in card["texts"])
    assert card["logo"] is not None


def test_classic_centres_text_and_uses_brand_colours():
    card = layout({"template": "classic", "title": "Hello", "subtitle": "World"}, DIMS,
                  {"primary_color": "#112233", "accent_color": "#445566", "text_color": "#ABCDEF"}, False)
    assert card["bg"] == {"c0": "112233", "c1": "445566"}
    assert all(t["align"] == "center" and t["x"] == 960 and t["color"] == "ABCDEF" for t in card["texts"])
    heading, sub = card["texts"]
    assert heading["bold"] and not sub["bold"] and sub["alpha"] < 1 and sub["y"] > heading["y"]
    assert card["logo"] is None


def test_classic_puts_a_light_plate_behind_the_logo():
    card = layout({"template": "classic", "title": "Hi"}, DIMS, None, True, 4.0)
    plate = card["rects"][0]
    lg = card["logo"]
    assert plate["color"] == "FFFFFF" and plate["w"] > lg["h"] * 4 and plate["y"] < lg["y"]


def test_split_puts_the_label_on_the_panel_and_the_title_beside_it():
    card = layout({"template": "split", "title": "Running", "label": "Part 2"}, DIMS, None, True)
    panel = card["rects"][0]
    assert panel == {"x": 0, "y": 0, "w": 730, "h": 1080, "color": "1E8F8E"}
    label = next(t for t in card["texts"] if t["text"] == "Part 2")
    title = next(t for t in card["texts"] if t["text"] == "Running")
    assert label["x"] < panel["w"] < title["x"]
    assert card["logo"]["anchor"] == "right"


def test_bold_uppercases_the_heading_and_keeps_the_subtitle_at_the_bottom():
    card = layout({"template": "bold", "title": "make it big", "subtitle": "small"}, DIMS, None, False)
    heading = next(t for t in card["texts"] if t["bold"])
    sub = next(t for t in card["texts"] if not t["bold"])
    assert heading["text"] == "MAKE IT BIG" and sub["y"] > heading["y"]
    assert card["bg"] == {"color": "F7F8F6"}


def test_a_picked_background_replaces_the_designs_and_text_stays_readable():
    # classic: flat picked colour; a pale one turns the white text navy, drops the plate
    card = layout({"template": "classic", "title": "Hi", "bg_color": "#FFF4D6"}, DIMS, None, True, 4.0)
    assert card["bg"] == {"color": "FFF4D6"}
    assert card["texts"][0]["color"] == "16283C" and card["rects"] == []
    # split / bold on a dark pick: white heading, light-grey subtitle, logo on a plate
    for t in ("split", "bold"):
        card = layout({"template": t, "title": "Hi", "subtitle": "s", "bg_color": "101820"}, DIMS, None, True, 4.0)
        assert card["bg"] == {"color": "101820"}
        heading = next(x for x in card["texts"] if x["bold"] and x["text"].upper() == "HI")
        sub = next(x for x in card["texts"] if x["text"] == "s")
        assert heading["color"] == "FFFFFF" and sub["color"] == "D5DEE5"
        assert any(r["color"] == "FFFFFF" for r in card["rects"])  # the plate
    # split: the left block has its own colour; the line above the title follows it,
    # and a pale block turns its label navy
    card = layout({"template": "split", "title": "Hi", "label": "Part 2", "block_color": "#F5C211"},
                  DIMS, None, False)
    assert card["rects"][0]["color"] == "F5C211" and card["rects"][1]["color"] == "F5C211"
    assert next(x for x in card["texts"] if x["text"] == "Part 2")["color"] == "16283C"
    # a bad value is ignored, not passed to ffmpeg
    assert layout({"template": "bold", "bg_color": "red;x"}, DIMS, None, False)["bg"] == {"color": "F7F8F6"}


@needs_ffmpeg
def test_plain_title_card_still_uses_the_original_renderer(tmp_path, monkeypatch):
    # brand intro/outro and every saved card have no template: they must not move
    called = {}
    monkeypatch.setattr(render, "_render_titlecard", lambda *a, **k: called.setdefault("plain", tmp_path / "p.mp4"))
    monkeypatch.setattr(render, "_render_template_card", lambda *a, **k: called.setdefault("tpl", tmp_path / "t.mp4"))
    render._render_insert({"id": "a", "type": "title", "title": "Old"}, DIMS, None, tmp_path, None, None)
    assert "plain" in called and "tpl" not in called
    render._render_insert({"id": "b", "type": "title", "title": "New", "template": "bold"}, DIMS, None,
                          tmp_path, None, None)
    assert "tpl" in called


@needs_ffmpeg
@pytest.mark.parametrize("template", ["classic", "split", "bold"])
def test_template_card_renders_a_clip_and_reuses_it(tmp_path, template):
    item = {"id": "x", "type": "title", "template": template, "title": "Hello 100%", "subtitle": "sub",
            "label": "Part 1"}
    clip = render._render_template_card(item, 1000, (640, 360), render._font(), tmp_path, "ins_x")
    assert clip.exists()
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height",
                            "-of", "csv=p=0", str(clip)], capture_output=True, text=True).stdout
    assert "video,640,360" in probe and "audio" in probe
    mtime = clip.stat().st_mtime
    assert render._render_template_card(item, 1000, (640, 360), render._font(), tmp_path, "ins_x") == clip
    assert clip.stat().st_mtime == mtime  # cached: a re-export doesn't redraw it
