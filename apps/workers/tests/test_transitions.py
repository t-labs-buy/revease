"""Transitions: the pure windows/filters, and a real join that fades or blurs at the
cuts while leaving the rest of the picture, and the timeline, alone."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from worker.pipeline import render
from worker.pipeline.render import AUDIO_CHANNELS, AUDIO_RATE, FPS, MP4_TIMESCALE
from worker.pipeline.transitions import cut_windows, transition_chain, transition_of

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def test_only_known_kinds_count():
    assert transition_of({}) is None
    assert transition_of({"transition": "dissolve"}) is None
    assert transition_of({"transition": "fade"}) == "fade"


def test_windows_sit_on_the_cuts_and_shrink_for_short_clips():
    assert cut_windows([2000, 3000, 1000]) == [(2000, 400), (5000, 400)]
    assert cut_windows([2000, 300, 2000]) == [(2000, 150), (2300, 150)]  # never overlap
    assert cut_windows([5000]) == []
    assert cut_windows([]) == []


def test_no_transition_means_no_filters_and_an_unchanged_join():
    assert transition_chain(None, [1000, 1000], 1080) == ""
    assert transition_chain("fade", [1000], 1080) == ""
    plain = render._join_cmd(Path("v.txt"), Path("a.txt"), [], "", 1000, Path("o.mp4"))
    assert "-filter_complex" not in plain  # byte-for-byte the old command


def test_fade_and_blur_filters_are_limited_to_their_windows():
    fade = transition_chain("fade", [2000, 2000], 1080)
    assert fade.count("fade=") == 2 and "between(t,1.600,2.000)" in fade and "between(t,2.000,2.400)" in fade
    blur = transition_chain("blur", [2000, 2000], 720)
    assert blur.count("gblur=") == 12 and "sigma=14.7" in blur  # full blur scales with height


def test_transitions_run_after_the_overlays():
    cmd = render._join_cmd(Path("v.txt"), Path("a.txt"), ["-loop", "1", "-i", "logo.png"],
                           "[0:v][1:v]overlay[x];[x]format=yuv420p[vout]", 1000, Path("o.mp4"),
                           post="fade=t=out")
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert graph.endswith("[pre]fade=t=out[vout]") and graph.count("[vout]") == 1


def _clip(path: Path, color: str, seconds: float) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r={FPS}",
         "-f", "lavfi", "-i", f"anullsrc=r={AUDIO_RATE}:cl=mono", "-t", f"{seconds:.3f}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", str(AUDIO_RATE),
         "-ac", str(AUDIO_CHANNELS), "-video_track_timescale", str(MP4_TIMESCALE), str(path)],
        check=True,
    )
    return path


def _frame(video: Path, t: float, out: Path) -> np.ndarray:
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video),
                    "-frames:v", "1", str(out)], check=True)
    return cv2.imread(str(out))


def _join(tmp_path: Path, kind: str | None) -> Path:
    # red | a red/blue split | blue, each 2 s: the split makes a blur visible
    a = _clip(tmp_path / "a.mp4", "red", 2)
    b = tmp_path / "b.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=red:s=160x180:r={FPS}",
         "-f", "lavfi", "-i", f"color=c=blue:s=160x180:r={FPS}",
         "-f", "lavfi", "-i", f"anullsrc=r={AUDIO_RATE}:cl=mono",
         "-filter_complex", "[0:v][1:v]hstack[v]", "-map", "[v]", "-map", "2:a", "-t", "2",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", str(AUDIO_RATE),
         "-ac", str(AUDIO_CHANNELS), "-video_track_timescale", str(MP4_TIMESCALE), str(b)], check=True)
    c = _clip(tmp_path / "c.mp4", "blue", 2)
    clips, slots = [a, b, c], [2000, 2000, 2000]
    vlist = tmp_path / "v.txt"
    vlist.write_text("".join(f"file '{x}'\n" for x in clips))
    alist = tmp_path / "a.txt"
    alist.write_text("".join(f"file '{render._exact_audio(x, ms)}'\n" for x, ms in zip(clips, slots)))
    out = tmp_path / f"out_{kind}.mp4"
    cmd = render._join_cmd(vlist, alist, [], "", 6000, out, post=transition_chain(kind, slots, 180))
    subprocess.run(cmd, check=True, capture_output=True)
    return out


@needs_ffmpeg
def test_fade_goes_through_black_at_the_cut_only(tmp_path):
    out = _join(tmp_path, "fade")
    at_cut = _frame(out, 2.0, tmp_path / "cut.png")
    mid = _frame(out, 1.0, tmp_path / "mid.png")
    assert at_cut.max() < 60  # (nearly) black at the cut: the first frame fading back in
    assert mid[90, 160, 2] > 200 and mid[90, 160, 0] < 60  # red, untouched, mid-scene
    # the timeline didn't move: same length as without a transition
    dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(out)], capture_output=True, text=True).stdout
    assert abs(float(dur) - 6.0) < 0.1


@needs_ffmpeg
def test_blur_softens_the_picture_near_the_cut_only(tmp_path):
    out = _join(tmp_path, "blur")
    near = _frame(out, 4.0 - 0.05, tmp_path / "near.png")  # the split clip, just before a cut
    mid = _frame(out, 3.0, tmp_path / "mid.png")
    # the red/blue edge at x=160: sharp mid-scene, smeared near the cut
    def edge_width(f):
        row = f[90, :, 2].astype(int)  # red channel across the frame
        return int(((row > 40) & (row < 215)).sum())
    assert edge_width(mid) <= 4
    assert edge_width(near) >= 8
