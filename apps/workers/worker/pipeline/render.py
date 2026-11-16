"""FFmpeg-first render (master §Phase-4 E4/E5) + the regenerate loop (E6).

Each step becomes a self-contained segment clip (a still — screenshot or a frame
pulled from the raw video — with a click-centered zoom, its per-step TTS as audio,
and burned captions). Clips are cached by a content hash, so re-rendering after an
edit re-renders ONLY the changed segments and reuses the rest — that IS the
regenerate loop, and it is provable via the returned stats.

The output clock comes entirely from buildTimeline, so audio never drifts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import textwrap
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from sqlalchemy import select

from app.db import SessionLocal
from app.editspec import effective_inserts, effective_script, scene_voice, spoken_text, split_pauses
from app.usage import record_event
from app.models import MediaAsset, Project, RenderJob, VideoProject, WorkflowGraphRow
from app.storage import store
from worker.pipeline.placement import Placed, enable_expr, insert_slots, overlay_box, overlay_windows
from worker.pipeline.smoothzoom import apply_zoom
from worker.pipeline.timeline import StepInput, build_timeline
from worker.pipeline.titlecard import layout as titlecard_layout
from worker.pipeline.titlecard import template_of
from worker.pipeline.transitions import transition_chain, transition_of
from worker.pipeline.tts import _probe_duration_ms, _silent_wav, synth_step

log = logging.getLogger("refract.pipeline.render")

ASPECTS = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080)}
FPS = 30


def _even(n: float) -> int:
    return max(2, int(round(n / 2)) * 2)  # yuv420p needs even dimensions


def output_dims(aspect: str, short: int) -> tuple[int, int]:
    """Frame size for `aspect` whose short side is `short` pixels. Both sides
    are even: "Match recording" can hand us a window share such as 1850x1053,
    and libx264 refuses an odd yuv420p dimension outright."""
    short = _even(short)
    if aspect == "9:16":
        return (short, _even(short * 16 / 9))
    if aspect == "1:1":
        return (short, short)
    return (_even(short * 16 / 9), short)


def export_dims(spec: dict[str, Any], source_dims: tuple[int, int] | None) -> tuple[int, int]:
    """The export frame from the spec's video shape + export resolution. Pure.

    "Match recording" (the default, and what every older project gets) follows
    the recording's own proportions. The frame used to be forced to 16:9 and the
    picture enlarged to cover it, so a 16:10 laptop recording came out zoomed in
    by 11% with its top and bottom cut off, unlike the preview."""
    aspect = spec.get("aspect", "16:9")
    res = str((spec.get("export") or {}).get("resolution") or DEFAULT_RESOLUTION)
    if res == "source" and source_dims:
        short = min(max(min(source_dims), 720), 2160)
    else:
        short = RESOLUTIONS.get(res, RESOLUTIONS[FALLBACK_RESOLUTION])
    if matches_recording(spec) and source_dims and min(source_dims) > 0:
        k = short / min(source_dims)
        return (_even(source_dims[0] * k), _even(source_dims[1] * k))
    return output_dims(aspect, short)


def matches_recording(spec: dict[str, Any]) -> bool:
    """Whether the frame follows the recording. Portrait / square specs keep
    their fixed frame and their old cover-crop; only the 16:9 default changes."""
    return spec.get("aspect", "16:9") == "16:9" and spec.get("video_shape") != "16:9"


def picture_box(spec: dict[str, Any], source_dims: tuple[int, int] | None,
                frame: tuple[int, int]) -> tuple[int, int] | None:
    """The size the whole recording is drawn at when it must sit INSIDE a fixed
    16:9 frame, or None when it fills the frame (nothing changes for that clip,
    its cache hash included). Half a percent of slack ignores rounding, such as
    1366x768. Pure."""
    if spec.get("aspect", "16:9") != "16:9" or spec.get("video_shape") != "16:9":
        return None
    if not source_dims or min(source_dims) <= 0:
        return None
    w, h = frame
    ar = source_dims[0] / source_dims[1]
    if abs(ar / (w / h) - 1) <= 0.005:
        return None
    return (_even(min(w, h * ar)), _even(min(h, w / ar)))


def export_quality(spec: dict[str, Any]) -> tuple[str, str, str]:
    """(tier, crf, preset) for the final encode from the spec's export quality."""
    tier = str((spec.get("export") or {}).get("quality") or DEFAULT_QUALITY)
    if tier not in QUALITY:
        tier = DEFAULT_QUALITY
    return (tier, *QUALITY[tier])


def _probe_dims(path: Path) -> tuple[int, int] | None:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "csv=p=0", str(path)], capture_output=True, text=True,
    )
    try:
        w, h = proc.stdout.strip().split(",")[:2]
        return (int(w), int(h))
    except (ValueError, AttributeError):
        return None
# Every clip that feeds the final concat MUST share one video time base. The
# concat demuxer (ffmpeg 4.4 on the deploy host) does not rescale between
# differing time bases: a 30 fps intro (tbn 15360) followed by 25 fps scenes
# (tbn 12800) had the scenes play 20% fast, then freeze on their last frame
# until the outro while the audio kept going. Pinning the mp4 timescale on
# every clip makes the concat safe even if a clip's frame rate ever differs.
MP4_TIMESCALE = FPS * 512  # 15360 — what the mp4 muxer picks for 30 fps anyway
# ...and one audio layout. Scene clips and title cards are mono 24 kHz (Kokoro's
# native rate). Inserted media used to be encoded stereo, and the concat's audio
# path never recovers from a mono → stereo → mono flip: every scene after the
# first insert came out 3 dB quieter (the 1/√2 up/down-mix) with smeared noise
# in the pauses, heard as a distorted voice by the end of the video. Every clip
# that feeds the concat must carry this layout.
AUDIO_RATE = 24000
AUDIO_CHANNELS = 1
DEFAULT_PACE = 1.0  # global tempo, applies uniformly whether a scene has voice or not
# Breathing room after each narrated scene: without it, one script's narration ends
# and the next starts on the very next frame, which reads as rushed. The pause is
# baked into the scene's audio (and thus its timeline slot), so nothing drifts.
SCENE_GAP_MS = 800
# Screen recordings are mostly text, and every clip here is encoded TWICE: once
# as a scene (three times with a zoom) and again at the final join. The x264
# default (crf 23) at each pass smeared it. Intermediates are therefore
# near-lossless (crf 14 — they only feed the next encode and live in the render
# cache), and only the FINAL encode decides the file: the user's export quality.
CRF = "14"
# Export quality tiers -> (crf, x264 preset) for the final join. A slower preset
# finds a better encode at the same crf, so "best" costs export time, not just size.
QUALITY = {"standard": ("20", "veryfast"), "high": ("17", "medium"), "best": ("15", "slow")}
DEFAULT_QUALITY = "high"
# Export resolutions by SHORT side; the aspect decides the frame. "source" takes
# the recording's own short side (clamped to the table's range) — the only way a
# 1440p/4K capture keeps its detail, and pointless for a 720p one.
RESOLUTIONS = {"720p": 720, "1080p": 1080, "1440p": 1440, "2160p": 2160}
DEFAULT_RESOLUTION = "source"
FALLBACK_RESOLUTION = "1080p"  # no source dims, or a spec from before this field

# Auto-zoom density: zooming every scene makes the whole video feel like it never
# stops moving. Keep at least this much SOURCE time between zoom-ins (the output
# is ~2-3x faster than the source, so this lands around one zoom every ~15-20 s
# of output), and don't bother zooming scenes too short to complete the ease-in.
# (Mirrors app.editspec.)
ZOOM_COOLDOWN_MS = 45_000
ZOOM_MIN_SCENE_MS = 1_500

# Backdrop presets behind the (inset) recording — ids match the web editor.
BG_PRESETS: dict[str, tuple[str, str | None]] = {
    "slate": ("0b0f1a", "1e2637"),
    # indigo and sunset once differed here from the editor's swatches, so the video
    # came out purple / pink where the preview showed teal and navy
    "indigo": ("1E8F8E", "16283C"),
    "ocean": ("0ea5e9", "6366f1"),
    "sunset": ("f97316", "16283C"),
    "forest": ("10b981", "0d9488"),
    "light": ("e2e8f0", "f8fafc"),
}
BG_INSET = 0.88  # recording occupies 88% of the frame when a backdrop is on
LOGO_SIZE_DEFAULT = 100 / 9  # brand logo height, % of the frame's height (editor slider)
LOGO_SIZE_RANGE = (3.0, 30.0)
# Corners of a picture on a backdrop, as a share of its width: the editor's
# preview rounds its video box by about this much. In a clip's hash only when a
# backdrop is on, so a video without one re-renders nothing.
CORNER_RADIUS = 0.014
ROUNDED = "rounded1"


def corner_radius(width: int) -> int:
    """Corner radius in pixels for a picture this wide on a backdrop. Pure."""
    return max(2, round(width * CORNER_RADIUS))


def _corner_mask(w: int, h: int, work: Path) -> Path:
    """A w x h greyscale mask, white inside rounded corners. Used with alphamerge
    because ffmpeg's per-pixel geq is far too slow on full-size frames. Drawn at
    4x and shrunk so the curve has soft edges instead of jagged ones."""
    path = work / f"corners_{w}x{h}.png"
    if path.exists():
        return path
    r = corner_radius(w) * 4
    W, H = w * 4, h * 4
    big = np.zeros((H, W), np.uint8)
    big[r:H - r, :] = 255
    big[:, r:W - r] = 255
    for cx, cy in ((r, r), (W - r - 1, r), (r, H - r - 1), (W - r - 1, H - r - 1)):
        cv2.circle(big, (cx, cy), r, 255, -1)
    work.mkdir(parents=True, exist_ok=True)
    tmp = work / f".corners_{w}x{h}.tmp.png"  # complete files only, under the final name
    if not cv2.imwrite(str(tmp), cv2.resize(big, (w, h), interpolation=cv2.INTER_AREA)):
        raise RuntimeError(f"could not write corner mask {tmp}")
    tmp.replace(path)
    return path


def _is_opaque_image(path: Path) -> bool:
    """False for media with see-through pixels (a cut-out logo has no rectangle
    to round, and alphamerge would replace its transparency) or that OpenCV can't
    read: leaving the corners square is the safe answer."""
    img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if img is None:
        return False
    return not (img.ndim == 3 and img.shape[2] == 4 and int(img[:, :, 3].min()) < 255)


def resolve_background(spec: dict[str, Any]) -> dict[str, Any] | None:
    """The backdrop with a "brand" style turned into the brand's own colour, so a
    clip's hash changes when that colour does. Other backdrops come back as they
    are, keeping their old hashes. Pure."""
    bg = spec.get("background")
    if not isinstance(bg, dict) or bg.get("style") != "brand":
        return bg
    brand = spec.get("brand") if isinstance(spec.get("brand"), dict) else {}
    return {**bg, "color": _hex(str(brand.get("bg_color") or ""), "0b0f1a").lower()}


def _bg_key(bg: dict) -> str:
    """What a backdrop looks like, for clip hashes."""
    return f"brand:{bg.get('color')}" if bg.get("style") == "brand" else str(bg.get("style"))


def _bg_source(bg: dict | str | None, dims: tuple[int, int]) -> str:
    """lavfi source for the backdrop (gradient or flat color)."""
    w, h = dims
    if isinstance(bg, dict) and bg.get("style") == "brand":
        c0, c1 = str(bg.get("color") or "0b0f1a"), None  # the brand's flat background colour
    else:
        style = bg.get("style") if isinstance(bg, dict) else bg
        c0, c1 = BG_PRESETS.get(style or "", ("0b0f1a", "1e2637"))
    # r=FPS: lavfi sources default to 25 fps, and `overlay` takes its rate from
    # this (first) input — without it every backed scene came out at 25 fps.
    if not c1:
        return f"color=c=0x{c0}:s={w}x{h}:r={FPS}"
    return f"gradients=s={w}x{h}:c0=0x{c0}:c1=0x{c1}:x0=0:y0=0:x1={w}:y1={h}:r={FPS}"
_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    # macOS (local dev runs the worker outside Docker)
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]


def _font() -> str | None:
    # No font OR no drawtext filter (slim ffmpeg builds lack libfreetype) means
    # captions can't be burned — skip them rather than failing every segment.
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True)
    if "drawtext" not in proc.stdout:
        log.warning("this ffmpeg has no drawtext filter — captions/titles will be skipped")
        return None
    for f in _FONT_CANDIDATES:
        if Path(f).exists():
            return f
    log.warning("no caption font found — captions/titles will be skipped")
    return None


class RenderStopped(Exception):
    """The user clicked Stop. Not a failure: run_render ends normally, so Celery's
    retry-on-exception doesn't start the render again."""


# One render at a time per worker process, so one event. Set by a StopWatch thread.
_stop_event = threading.Event()
# Voice audio synthesized during this run, to delete if it is stopped. Audio that
# was already cached stays: finished videos and other features may rely on it.
# None outside a render: the voice preview track shares compute_step_audio.
_tts_made: list[Path] | None = None


def _check_stop() -> None:
    if _stop_event.is_set():
        raise RenderStopped()


def _synth(text: str, voice: dict, pace: float):
    r = synth_step(text, media_root=store.root, voice_id=voice["voice_id"],
                   speed=voice.get("speed", 1.0) * pace)
    if not r.cached and _tts_made is not None:
        _tts_made.append(store.local_path(r.storage_key))
    return r


def _discard_run(work: Path | None, existing: set[str] | None) -> None:
    """Delete everything a stopped run made: a partial render is worth nothing and
    must not be reused. Files that were there before stay, so the last finished
    video and the scenes it was built from are untouched."""
    if work is not None and existing is not None and work.exists():
        for path in work.iterdir():
            if path.is_file() and path.name not in existing:
                path.unlink(missing_ok=True)
    for path in _tts_made or []:
        path.unlink(missing_ok=True)


def _run(cmd: list[str]) -> bool:
    _check_stop()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    while True:
        try:
            _out, stderr = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if _stop_event.is_set():
                proc.kill()
                proc.communicate()
                raise RenderStopped() from None
    if proc.returncode != 0:
        log.warning("ffmpeg cmd failed: %s\n%s", " ".join(cmd), stderr[-800:])
        return False
    return True


def _sha(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


CAPTION_MAX_CHARS = 86  # ~90% of the frame width at fontsize w/48


def _caption_chunks(script: str, max_chars: int = CAPTION_MAX_CHARS) -> list[str]:
    """Split a scene script into caption-sized pieces: one sentence per caption,
    with overlong sentences broken further on word boundaries so each caption is
    a single line that fits the frame."""
    out: list[str] = []
    for sent in re.split(r"(?<=[.!?])\s+", script.strip()):
        sent = sent.strip()
        while len(sent) > max_chars:
            cut = sent.rfind(" ", 0, max_chars)
            if cut <= 0:
                break
            out.append(sent[:cut])
            sent = sent[cut + 1:].strip()
        if sent:
            out.append(sent)
    return out


def _drawtext(font: str | None, textfile: Path, size: int, y: str,
              color: str = "white", box: bool = True) -> str | None:
    if not font:
        return None
    boxed = ":box=1:boxcolor=black@0.55:boxborderw=14" if box else ""
    return (
        f"drawtext=fontfile={font}:textfile={textfile}:fontcolor={color}:fontsize={size}"
        f"{boxed}:x=(w-text_w)/2:y={y}"
    )


def _make_still(seg: dict, src_video: Path | None, dims: tuple[int, int], out: Path,
                crop: dict | None = None) -> None:
    """Best still for a segment: its screenshot, else a frame from the raw video at
    the step's start, else a slate. The user crop (normalized to the ORIGINAL
    frame) is applied first, then the result covers WxH."""
    w, h = dims
    pre = _crop_filter(crop)
    cover = _fit_filter(crop, w, h)
    cover = f"{pre},{cover}" if pre else cover
    out.parent.mkdir(parents=True, exist_ok=True)

    shot = seg.get("screenshot")
    if shot:
        p = store.fetch(shot)
        if p is not None and _run(["ffmpeg", "-y", "-i", str(p), "-vf", cover, "-frames:v", "1", str(out)]):
            return
    if src_video and src_video.exists():
        ss = max(0, seg.get("source_start_ms", 0)) / 1000.0
        if _run(["ffmpeg", "-y", "-ss", f"{ss:.3f}", "-i", str(src_video), "-vf", cover,
                 "-frames:v", "1", str(out)]):
            return
    _run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=0x0b0f1a:s={w}x{h}", "-frames:v", "1", str(out)])


def _crop_for_segment(crops: list[dict] | None, seg: dict) -> dict | None:
    """The crop that applies to THIS scene. Each crop can carry its own time
    window (start_ms/end_ms) so different parts of the recording get different
    reframes — the first enabled crop whose window overlaps the scene wins; a
    crop without a window applies everywhere. Scenes matching none render
    uncropped."""
    for crop in crops or []:
        if not crop or not crop.get("enabled"):
            continue
        s_ms, e_ms = int(crop.get("start_ms") or 0), int(crop.get("end_ms") or 0)
        if e_ms > s_ms:
            if seg.get("source_end_ms", 0) <= s_ms or seg.get("source_start_ms", 0) >= e_ms:
                continue
        return crop
    return None


def _crop_windows_for_segment(crops: list[dict] | None, seg: dict) -> list[tuple[dict, float, float]]:
    """Every enabled crop that touches THIS scene, with the part of the scene it
    covers as (crop, start_s, end_s) relative to the scene's source start. A crop
    without a window covers the whole scene. Listed in spec order: where windows
    overlap, the earlier crop wins (see _reframe_graph)."""
    s0 = int(seg.get("source_start_ms", 0) or 0)
    s1 = int(seg.get("source_end_ms", 0) or 0)
    length = max(0.0, (s1 - s0) / 1000.0)
    out: list[tuple[dict, float, float]] = []
    for crop in crops or []:
        if not crop or not crop.get("enabled") or not _crop_filter(crop):
            continue
        c0, c1 = int(crop.get("start_ms") or 0), int(crop.get("end_ms") or 0)
        if c1 > c0:
            if s1 <= c0 or s0 >= c1:
                continue
            a = max(0.0, (c0 - s0) / 1000.0)
            b = min(length, (c1 - s0) / 1000.0)
        else:
            a, b = 0.0, length
        if b <= a + 0.005:
            continue
        out.append((crop, round(a, 3), round(b, 3)))
    return out


def _reframe_graph(windows: list[tuple[dict, float, float]], scene_s: float, w: int, h: int) -> str:
    """Filter chain that reframes footage exactly as the editor previews it: the
    picture is uncropped except inside each crop's own time window, where that
    crop's region is shown whole. With one crop covering the whole scene this is
    the plain crop+fit chain; otherwise the input is split into one branch per
    crop and the branches are laid over the uncropped base, each enabled only
    within its window (earlier crops overlaid last so they win overlaps). The
    chain ends unlabelled so more filters can follow it with a comma."""
    if not windows:
        return _fit_filter(None, w, h)
    if len(windows) == 1 and windows[0][1] <= 0.005 and windows[0][2] >= scene_s - 0.005:
        crop = windows[0][0]
        return f"{_crop_filter(crop)},{_fit_filter(crop, w, h)}"
    n = len(windows)
    chains = ["split=" + str(n + 1) + "".join(f"[rf{i}]" for i in range(n + 1))]
    chains.append(f"[rf0]{_fit_filter(None, w, h)}[rfb]")
    for i, (crop, _a, _b) in enumerate(windows, start=1):
        chains.append(f"[rf{i}]{_crop_filter(crop)},{_fit_filter(crop, w, h)}[rfc{i}]")
    last = "rfb"
    for i in range(n, 0, -1):
        _crop, a, b = windows[i - 1]
        # A window reaching the scene's end stays on past it: frames are
        # re-timed onto the FPS grid, so the last one can land a hair beyond
        # `b` and drop out — and the last-frame hold that follows would then
        # freeze on the UNCROPPED picture instead (a visible blink).
        if b >= scene_s - 0.005:
            b = scene_s + 1.0
        ov = f"[{last}][rfc{i}]overlay=0:0:eof_action=pass:enable='between(t,{a:.3f},{b:.3f})'"
        if i > 1:
            chains.append(f"{ov}[rfo{i}]")
            last = f"rfo{i}"
        else:
            chains.append(ov)
    return ";".join(chains)


def _footage_head() -> str:
    """First filter on every footage clip: a constant FPS stream whose first
    frame sits exactly at t=0. An input seek (-ss) yields its first frame up to
    one source frame late, and every later stage (backdrop overlay, element
    windows, the narration audio) assumes the footage starts at 0. The fps
    filter's start_time pads by repeating the first frame rather than shifting
    the footage, so nothing moves in time."""
    return f"fps={FPS}:start_time=0"


def _crop_box(crop: dict) -> tuple[float, float, float, float]:
    """Clamped normalized (x, y, w, h) of a crop region, inside the frame."""
    cw = min(1.0, max(0.05, float(crop.get("w", 1.0))))
    ch = min(1.0, max(0.05, float(crop.get("h", 1.0))))
    cx = min(max(0.0, float(crop.get("x", 0.0))), 1.0 - cw)
    cy = min(max(0.0, float(crop.get("y", 0.0))), 1.0 - ch)
    return cx, cy, cw, ch


def _fit_filter(crop: dict | None, w: int, h: int) -> str:
    """How the (possibly cropped) picture fills the WxH frame. A crop region is
    shown WHOLE: scaled to fit inside the frame and letterboxed/pillarboxed in
    black, so a wide or tall selection is never cut down again to the output
    aspect. Without a crop the full source covers the frame as before."""
    if _crop_filter(crop):
        return (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")
    return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"


def _remap_zoom_into_crop(zoom: dict | None, crop: dict | None) -> dict | None:
    """Zoom centers (click positions) are normalized to the ORIGINAL frame; when a
    crop reframes the scene first, remap the center into output-frame coordinates
    so the zoom still aims at the same on-screen spot. The region is fitted whole
    (see _fit_filter): scaled by k = min(1/w, 1/h) and centered, so a source point
    lands at center + (point - region_center) * k."""
    if not zoom or not zoom.get("enabled") or not crop:
        return zoom
    cx, cy, cw, ch = _crop_box(crop)
    k = min(1.0 / cw, 1.0 / ch)
    zx, zy = float(zoom.get("cx", 0.5)), float(zoom.get("cy", 0.5))
    return {
        **zoom,
        "cx": min(1.0, max(0.0, 0.5 + (zx - (cx + cw / 2)) * k)),
        "cy": min(1.0, max(0.0, 0.5 + (zy - (cy + ch / 2)) * k)),
    }


def _crop_filter(crop: dict | None) -> str | None:
    """Cut the normalized (0..1) region out of the ORIGINAL frame — the same frame
    the crop was drawn on in the editor. It runs BEFORE any cover/scale so the
    coordinates always line up; the caller then covers the output WxH, so only
    the selected content ends up in the video (no source padding leaks back in).
    The region is clamped inside the frame (x+w ≤ 1) so a crop dragged slightly
    past the edge still shows exactly the selected area."""
    if not crop or not crop.get("enabled"):
        return None
    cx, cy, cw, ch = _crop_box(crop)
    if cw >= 0.999 and ch >= 0.999 and cx <= 0.001 and cy <= 0.001:
        return None
    return f"crop=iw*{cw:.4f}:ih*{ch:.4f}:iw*{cx:.4f}:ih*{cy:.4f}"


def _hex(color: str, default: str) -> str:
    c = (color or default).lstrip("#")
    return c if all(ch in "0123456789abcdefABCDEF" for ch in c) and len(c) in (6, 8) else default.lstrip("#")


def _el_active(el: dict, seg_start_ms: int, seg_end_ms: int) -> bool:
    """An element with a time window shows only on scenes it overlaps; without one
    (end<=start) it shows across the whole video."""
    s, e = int(el.get("start_ms", 0) or 0), int(el.get("end_ms", 0) or 0)
    if e <= s:
        return True
    return s < seg_end_ms and e > seg_start_ms


def _element_filters(elements, dims: tuple[int, int], font: str | None, work: Path, tag: str,
                     image_inputs: list[Path], image_input_start: int,
                     seg_start_ms: int = 0, seg_end_ms: int = 0,
                     src_to_clip=None, dur_s: float = 0.0) -> tuple[list[str], list[tuple[int, int, int, int, int, str | None]]]:
    """Build video filters and separate image-overlay specs for screen-space elements."""
    w, h = dims
    out: list[str] = []
    image_overlays: list[tuple[int, int, int, int, int, str | None]] = []
    for i, el in enumerate(elements or []):
        s, e = int(el.get("start_ms", 0) or 0), int(el.get("end_ms", 0) or 0)
        has_window = e > s
        if has_window:
            if s >= seg_end_ms or e <= seg_start_ms:
                continue
            if src_to_clip is not None:
                t0 = max(0.0, float(src_to_clip(s)))
                t1 = min(dur_s, float(src_to_clip(e)))
            else:
                t0 = max(0.0, (s - seg_start_ms) / 1000.0)
                t1 = max(0.0, (e - seg_start_ms) / 1000.0)
            if t1 <= t0 + 0.005:
                continue
            if t0 <= 0.005 and t1 >= dur_s - 0.005:
                enable_str = ""
                enable_expr = None
            else:
                enable_str = f":enable='between(t,{t0:.3f},{t1:.3f})'"
                enable_expr = f"between(t,{t0:.3f},{t1:.3f})"
        else:
            enable_str = ""
            enable_expr = None

        et = el.get("type")
        x = max(0, min(w, int(float(el.get("x", 0.1)) * w)))
        y = max(0, min(h, int(float(el.get("y", 0.1)) * h)))
        ew = max(2, min(w - x, int(float(el.get("w", 0.2)) * w)))
        eh = max(2, min(h - y, int(float(el.get("h", 0.1)) * h)))
        ew -= ew % 2
        eh -= eh % 2

        if et == "box":
            c = _hex(el.get("color"), "facc15")
            out.append(f"drawbox=x={x}:y={y}:w={ew}:h={eh}:color=0x{c}@0.30:t=fill{enable_str}")
            out.append(f"drawbox=x={x}:y={y}:w={ew}:h={eh}:color=0x{c}@0.95:t=3{enable_str}")
        elif et == "image":
            key = str(el.get("media_key") or "")
            path = store.fetch(key) if key else None
            if path is not None:
                image_overlays.append((image_input_start + len(image_inputs), x, y, ew, eh, enable_expr))
                image_inputs.append(path)
        elif et == "text" and font:
            text = str(el.get("text") or "").strip()
            if not text:
                continue
            tf = work / f"el_{tag}_{i}.txt"
            tf.write_text(text)
            c = _hex(el.get("color"), "ffffff")
            size = max(12, int(float(el.get("size", 0.06)) * h))
            text_y = y + max(0, (eh - size) // 2)
            out.append(
                f"drawtext=fontfile={font}:textfile={tf}:fontcolor=0x{c}:fontsize={size}"
                f":x={x}:y={text_y}:shadowcolor=black@0.85:shadowx=2:shadowy=2{enable_str}"
            )
    return out, image_overlays


def _zoom_ease_s(zoom: dict) -> float:
    """Ease-in/out duration for a zoom's `speed` setting (1 slow … 5 snappy)."""
    return {1: 2.0, 2: 1.5, 3: 1.1, 4: 0.7, 5: 0.4}.get(int(zoom.get("speed", 3) or 3), 1.1)


def _render_segment(seg, seg_tl, src_video, dims, captions, font, work: Path,
                    crops=None, elements=None, logo: Path | None = None,
                    logo_pos: str = "Top Right", background: dict | None = None,
                    zooms=None, picture: tuple[int, int] | None = None,
                    logo_size: float = LOGO_SIZE_DEFAULT,
                    logo_at: tuple[float, float] | None = None) -> tuple[Path, bool]:
    """Return (clip_path, rendered_now). Reuses a cached clip when the content hash
    matches — this is what makes regenerate touch only changed segments.

    The clip shows the REAL source footage for the scene's window, retimed to fit
    the narration slot (sped up when the window is longer than the narration;
    played at natural pace + last-frame freeze when shorter). A still is only the
    fallback when there is no usable footage."""
    script = effective_script(seg.get("words", []), seg.get("removed", []))
    tts_path = Path(seg["_audio_path"])  # precomputed in run_render (TTS or original audio)
    dur_s = max(0.3, seg_tl.out_duration_ms / 1000.0)
    src_len_s = max(0.0, (seg_tl.source_end_ms - seg_tl.source_start_ms) / 1000.0)
    use_footage = (
        src_video is not None and src_video.exists() and not seg_tl.hold and src_len_s >= 0.2
    )

    # each crop honours its optional time window, and the zoom center is remapped
    # into the cropped frame so it still points at the same on-screen spot
    crop_eff = _crop_for_segment(crops, seg)
    zoom_eff = _remap_zoom_into_crop(seg.get("zoom"), crop_eff)
    # footage is reframed per crop WINDOW (a crop starts and ends exactly where
    # it was set, mid-scene included); crop_eff still names the scene's first
    # crop for the still fallback and the zoom-centre remap
    crop_windows = _crop_windows_for_segment(crops, seg)

    def _src_to_clip(ms: float) -> float:
        """Source ms -> clip seconds. The clip is retimed: sped up when the
        source window outruns the narration slot; natural pace (+ freeze tail)
        otherwise. Stills map proportionally over the slot."""
        rel = (ms - seg_tl.source_start_ms) / 1000.0
        if src_len_s > 0 and (not use_footage or src_len_s / dur_s >= 1.02):
            rel *= dur_s / src_len_s
        return max(0.0, min(rel, dur_s))

    # every zoom that touches this scene, as clip-time windows for smoothzoom.
    # Standalone timeline zooms (spec.zooms) come FIRST so they win ties over
    # the scene's own zoom where they overlap.
    zoom_windows: list[dict] = []
    for tz in zooms or []:
        t0, t1 = float(tz.get("start_ms") or 0), float(tz.get("end_ms") or 0)
        if t1 <= t0 or t1 <= seg_tl.source_start_ms or t0 >= seg_tl.source_end_ms:
            continue
        tz_eff = _remap_zoom_into_crop({**tz, "enabled": True}, crop_eff) or {}
        zoom_windows.append({
            "start_s": round(_src_to_clip(t0), 3),
            "end_s": round(_src_to_clip(t1), 3),
            "scale": float(tz_eff.get("scale", 1.6)),
            "cx": float(tz_eff.get("cx", 0.5)),
            "cy": float(tz_eff.get("cy", 0.5)),
            "ease_s": _zoom_ease_s(tz_eff),
        })
    if zoom_eff and zoom_eff.get("enabled"):
        # the scene zoom, over its optional window (else the whole clip)
        zs, ze = float(zoom_eff.get("start_ms") or 0), float(zoom_eff.get("end_ms") or 0)
        zoom_windows.append({
            "start_s": round(_src_to_clip(zs), 3) if ze > zs else None,
            "end_s": round(_src_to_clip(ze), 3) if ze > zs else None,
            "scale": float(zoom_eff.get("scale", 1.6)),
            "cx": float(zoom_eff.get("cx", 0.5)),
            "cy": float(zoom_eff.get("cy", 0.5)),
            "ease_s": _zoom_ease_s(zoom_eff),
        })

    logo_h, logo_margin = _logo_box(dims[1], logo_size)
    # bump the version tag whenever the way a clip is composed changes (fit,
    # timing, filters…) — the inputs below can't see code changes
    clip_hash = _sha("v19", seg.get("step_id"), script, tts_path.name, zoom_eff,
                     dims, captions, font, seg.get("screenshot"), seg.get("source_start_ms"),
                     seg.get("source_end_ms"), round(dur_s, 3), use_footage,
                     crop_eff, crop_windows, elements, str(logo), logo_pos, background, zoom_windows,
                     # only when set: a clip that fills its frame keeps its old hash
                     *([list(picture)] if picture else []),
                     *([ROUNDED] if background and background.get("enabled") else []),
                     # only off the old default (1/9 high, 28 px in): those clips keep their hash
                     *([logo_h, logo_margin]
                       if logo is not None and (logo_h, logo_margin) != (int(dims[1] / 9), 28)
                       else []),
                     *([list(logo_at)] if logo is not None and logo_at is not None else []))
    clip = work / f"seg_{seg_tl.index:03d}_{clip_hash}.mp4"
    if clip.exists():
        return clip, False  # reused — unchanged since last render

    # Footage, zoom, captions and elements are all built at the picture's own
    # size, and the space around it is added last. Padding first would zoom the
    # bars along with the picture and carry black onto a backdrop.
    frame = dims
    dims = picture or frame
    w, h = dims
    parts: list[str] = []
    if use_footage:
        # Seeking to the scene start lands on the next source frame, which can
        # be a fraction of a frame late; without this the backdrop overlay
        # (and the clip itself) starts before the footage does and the first
        # frame flashes backdrop-only. Pin the first frame to t=0.
        parts.append(_footage_head())
        # crop the ORIGINAL frame first (the frame the crop was drawn on), then
        # fit it into WxH: a crop region is shown whole (letterboxed), the
        # uncropped source covers the frame. Each crop applies only inside its
        # own time window, so a scene can start uncropped and crop mid-way.
        parts.append(_reframe_graph(crop_windows, src_len_s, w, h))
        speed = src_len_s / dur_s
        if speed >= 1.02:
            parts.append(f"setpts=PTS/{speed:.6f}")  # play faster to fit the slot
        elif dur_s > src_len_s + 0.05:
            # narration outlasts the window: natural pace, then hold the last frame
            parts.append(f"tpad=stop_mode=clone:stop_duration={dur_s - src_len_s:.3f}")
    else:
        still = work / f"still_{clip_hash}.png"
        _make_still(seg, src_video, dims, still, crop=crop_eff)  # crop baked into the still

    # zoom -> captions -> overlay elements -> normalize
    zoom_on = bool(zoom_windows)
    zoomed = work / f"zoomclip_{clip_hash}.mp4"
    if zoom_on:
        # The zoom runs OUTSIDE ffmpeg: zoompan quantizes the camera path to
        # whole pixels (visible jitter), so a flat CFR base clip is rendered
        # first and smoothzoom warps each frame with a float-precision affine
        # instead. Captions/elements are burned afterwards so they stay put.
        base = work / f"zoombase_{clip_hash}.mp4"
        pre = parts + [f"fps={FPS}", "format=yuv420p"]
        if use_footage:
            cmd_a = ["ffmpeg", "-y", "-ss", f"{seg_tl.source_start_ms / 1000.0:.3f}",
                     "-t", f"{src_len_s:.3f}", "-i", str(src_video)]
        else:
            cmd_a = ["ffmpeg", "-y", "-loop", "1", "-t", f"{dur_s:.3f}", "-i", str(still)]
        cmd_a += ["-vf", ",".join(pre), "-an", "-c:v", "libx264", "-preset", "veryfast",
                  "-crf", CRF, "-pix_fmt", "yuv420p", "-t", f"{dur_s:.3f}", str(base)]
        if not _run(cmd_a):
            raise RuntimeError(f"segment {seg_tl.index} zoom base render failed")
        # every window is already in clip time (see zoom_windows above); the
        # scalar args are only fallbacks for keys a window might omit
        apply_zoom(base, zoomed, check_stop=_check_stop, scale=1.6, cx=0.5, cy=0.5,
                   dur_s=dur_s, ease_s=1.1, fps=FPS, crf=CRF,
                   windows=zoom_windows)
        parts = []  # geometry + timing are already baked into the zoomed clip
    else:
        parts.append(f"scale={w}:{h}")  # normalize the still path; no-op for footage
    if captions and script:
        # One sentence at a time, switching as the voice progresses. TTS gives no
        # word timestamps, so each chunk's window is proportional to its share of
        # the script's characters within the voiced part of the slot (the trailing
        # SCENE_GAP_MS breather stays caption-free).
        # A script with pause markers arrives as cues — each spoken stretch with
        # its real start/end — so captions go quiet during a pause instead of
        # drifting across it.
        voiced_s = max(0.3, dur_s - seg.get("_gap_ms", 0) / 1000.0)
        cues = seg.get("_cues") or [(script, 0, voiced_s * 1000)]
        n_cap = 0
        for text, c0, c1 in cues:
            chunks = _caption_chunks(text)
            w0, w1 = c0 / 1000.0, min(dur_s, c1 / 1000.0)
            total_chars = sum(len(c) for c in chunks) or 1
            t0 = w0
            for i, chunk in enumerate(chunks):
                capfile = work / f"cap_{clip_hash}_{n_cap}.txt"
                n_cap += 1
                capfile.write_text(chunk)
                t1 = w1 if i == len(chunks) - 1 else t0 + (w1 - w0) * len(chunk) / total_chars
                dt = _drawtext(font, capfile, size=int(dims[0] / 48), y="h-th-40")
                if dt:
                    parts.append(f"{dt}:enable='between(t,{t0:.3f},{t1:.3f})'")
                t0 = t1
    image_inputs: list[Path] = []
    element_filters, image_overlays = _element_filters(
        elements, dims, font, work, clip_hash, image_inputs, 2,
        seg_tl.source_start_ms, seg_tl.source_end_ms,
        src_to_clip=_src_to_clip, dur_s=dur_s,
    )
    parts.extend(element_filters)
    parts += ["format=yuv420p", f"fps={FPS}", "setsar=1"]
    vf = ",".join(parts)

    if zoom_on:
        cmd = ["ffmpeg", "-y", "-i", str(zoomed), "-i", str(tts_path)]
    elif use_footage:
        ss = seg_tl.source_start_ms / 1000.0
        cmd = ["ffmpeg", "-y", "-ss", f"{ss:.3f}", "-t", f"{src_len_s:.3f}",
               "-i", str(src_video), "-i", str(tts_path)]
    else:
        cmd = ["ffmpeg", "-y", "-loop", "1", "-t", f"{dur_s:.3f}", "-i", str(still), "-i", str(tts_path)]

    # Compose: main video -> (inset on backdrop) -> (logo watermark).
    bg_on = bool(background and background.get("enabled"))
    idx = 2  # next ffmpeg input index (0 = video/still, 1 = narration audio)
    for image_path in image_inputs:
        cmd += ["-loop", "1", "-framerate", str(FPS), "-i", str(image_path)]
        idx += 1
    logo_idx = bg_idx = mask_idx = None
    inset_w, inset_h = int(dims[0] * BG_INSET), int(dims[1] * BG_INSET)
    if logo is not None:
        logo_idx = idx
        idx += 1
        cmd += ["-i", str(logo)]
    if bg_on:
        bg_idx = idx
        idx += 1
        cmd += ["-f", "lavfi", "-i", _bg_source(background, frame)]
        mask_idx = idx
        idx += 1
        cmd += ["-loop", "1", "-framerate", str(FPS), "-i", str(_corner_mask(inset_w, inset_h, work))]

    steps = [f"[0:v]{vf}[main]"]
    last = "main"

    def image_steps(label: str) -> str:
        """Lay the image elements over `label`; returns the resulting label."""
        for item in image_overlays:
            image_idx, image_x, image_y, image_w, image_h = item[:5]
            enable_expr = item[5] if len(item) > 5 else None
            image_label = f"elimg{image_idx}"
            steps.append(
                f"[{image_idx}:v]format=rgba,scale={image_w}:{image_h}:force_original_aspect_ratio=decrease,"
                f"pad={image_w}:{image_h}:(ow-iw)/2:(oh-ih)/2:color=0x00000000[{image_label}]"
            )
            overlay_opt = f"overlay={image_x}:{image_y}:eof_action=repeat:shortest=0"
            if enable_expr:
                overlay_opt += f":enable='{enable_expr}'"
            steps.append(f"[{label}][{image_label}]{overlay_opt}[{image_label}out]")
            label = f"{image_label}out"
        return label

    # Element coordinates are relative to the picture, so with a picture box the
    # images go on before the space around it is added.
    if picture:
        last = image_steps(last)
    if bg_on:
        steps.append(f"[{last}]scale={inset_w}:{inset_h},format=rgba[insetsq]")
        steps.append(f"[{mask_idx}:v]format=gray[corners]")
        steps.append("[insetsq][corners]alphamerge[inset]")
        steps.append(f"[{bg_idx}:v][inset]overlay=(W-w)/2:(H-h)/2[backed]")
        last = "backed"
    elif picture:
        steps.append(f"[{last}]pad={frame[0]}:{frame[1]}:(ow-iw)/2:(oh-ih)/2:color=black[boxed]")
        last = "boxed"
    if logo_idx is not None:
        steps.append(f"[{logo_idx}:v]scale=-1:{logo_h}[lg]")
        steps.append(f"[{last}][lg]overlay={_logo_overlay_at(logo_at, logo_pos, logo_margin, frame)}[branded]")
        last = "branded"
    if not picture:
        last = image_steps(last)
    # The overlays above can change the frame rate (they follow their first
    # input) — re-pin it so every scene clip is FPS regardless of composition.
    steps.append(f"[{last}]fps={FPS}[vout]")
    fc = ";".join(steps)
    cmd += ["-filter_complex", fc, "-map", "[vout]", "-map", "1:a",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", CRF, "-pix_fmt", "yuv420p",
            "-video_track_timescale", str(MP4_TIMESCALE),
            "-c:a", "aac", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS),
            "-shortest", "-t", f"{dur_s:.3f}", str(clip)]
    ok = _run(cmd)
    if not ok:
        raise RuntimeError(f"segment {seg_tl.index} render failed")
    return clip, True


def _brand_logo(brand: dict, work: Path) -> Path | None:
    """The brand's logo as a file ffmpeg can read: the uploaded one (logo_key), else
    the web address (logo_url). None when there is none or ffmpeg can't read it,
    e.g. an SVG on a build without librsvg: a missing logo beats a failed video."""
    key = str(brand.get("logo_key") or "")
    if key:
        path = store.fetch(key)
        # decoded as an image, not just probed: ffprobe "reads" a text file too, as
        # a terminal-text video, and the overlay then fails the whole scene
        if path is not None and cv2.imread(str(path), cv2.IMREAD_UNCHANGED) is not None:
            return path
        png = _svg_to_png(path, work) if path is not None else None
        if png is not None:
            return png
        log.warning("brand logo %s missing or unreadable; rendering without it", key)
        return None
    fetched = _fetch_logo(str(brand.get("logo_url") or ""), work / "brand_logo")
    if fetched is not None and cv2.imread(str(fetched), cv2.IMREAD_UNCHANGED) is None:
        return _svg_to_png(fetched, work)  # an SVG address; None when it isn't one either
    return fetched


SVG_LOGO_HEIGHT = 512  # px; the logo is scaled down from this, so it stays sharp at 4K


def _svg_aspect(text: str) -> float:
    """Width / height of an SVG, from its viewBox, else its width/height attributes.
    Logos often carry only a viewBox; rendered without a size they come out squashed."""
    box = re.search(r'viewBox\s*=\s*["\']\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)', text)
    if box:
        w, h = box.group(1), box.group(2)
    else:
        wm = re.search(r'<svg[^>]*\bwidth\s*=\s*["\']\s*([\d.]+)', text)
        hm = re.search(r'<svg[^>]*\bheight\s*=\s*["\']\s*([\d.]+)', text)
        if not (wm and hm):
            return 1.0
        w, h = wm.group(1), hm.group(1)
    try:
        ratio = float(w) / float(h)
    except (ValueError, ZeroDivisionError):
        return 1.0
    return min(max(ratio, 0.05), 20.0) if ratio > 0 else 1.0


def _svg_to_png(path: Path, work: Path) -> Path | None:
    """An SVG logo as a PNG (transparency kept) via ffmpeg's librsvg decoder. Named by
    the SVG's content, so re-renders reuse it and scene hashes stay put. None when
    it isn't an SVG, or this ffmpeg was built without librsvg (as before: no logo)."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    text = data[:65536].decode("utf-8", "ignore")
    if "<svg" not in text:
        return None
    out = work / f"brand_logo_{_sha(data.hex())[:16]}.png"
    if out.exists() and cv2.imread(str(out), cv2.IMREAD_UNCHANGED) is not None:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    h = SVG_LOGO_HEIGHT
    w = max(2, round(h * _svg_aspect(text)))
    ok = _run(["ffmpeg", "-y", "-v", "error", "-f", "svg_pipe", "-width", str(w), "-height", str(h),
               "-i", str(path), "-frames:v", "1", str(out)])
    if ok and cv2.imread(str(out), cv2.IMREAD_UNCHANGED) is not None:
        return out
    out.unlink(missing_ok=True)
    log.warning("SVG logo %s could not be converted (ffmpeg without librsvg?)", path.name)
    return None


def _fetch_logo(url: str, dest: Path) -> Path | None:
    """Download a brand logo (best-effort) to a local file for ffmpeg overlay."""
    if not url:
        return None
    try:
        import urllib.request

        dest.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": "refract"})
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310
            dest.write_bytes(r.read())
        # verify ffmpeg can read it as an image
        if _run(["ffprobe", "-v", "error", "-i", str(dest)]):
            return dest
    except Exception as e:  # pragma: no cover - network dependent
        log.warning("logo fetch failed (%s)", e)
    return None


def logo_size_pct(brand: dict | None) -> float:
    """The brand logo's height as % of the frame (the editor's size slider),
    clamped so a hand-edited spec can't blow it up or shrink it to nothing."""
    try:
        size = float((brand or {}).get("logo_size") or LOGO_SIZE_DEFAULT)
    except (TypeError, ValueError):
        size = LOGO_SIZE_DEFAULT
    return min(max(size, LOGO_SIZE_RANGE[0]), LOGO_SIZE_RANGE[1])


def logo_xy(brand: dict | None) -> tuple[float, float] | None:
    """Where the user dragged the logo in the editor: its top-left corner as 0..1 of
    the frame's width and height. None = use the named corner (logo_position)."""
    b = brand or {}
    try:
        x, y = float(b["logo_x"]), float(b["logo_y"])
    except (KeyError, TypeError, ValueError):
        return None
    return min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0)


def _logo_overlay_at(xy: tuple[float, float] | None, position: str, margin: int,
                     frame: tuple[int, int]) -> str:
    """The overlay x:y for the logo: the dragged spot (kept inside the frame), else
    the named corner. The logo's size is only known to ffmpeg, hence W-w."""
    if xy is None:
        return _overlay_xy(position, margin)
    x, y = round(xy[0] * frame[0]), round(xy[1] * frame[1])
    return f"'min({x},W-w)':'min({y},H-h)'"


def _logo_box(frame_h: int, size_pct: float) -> tuple[int, int]:
    """(logo height, edge margin) in pixels. The margin is 28 px of a 1080 p frame,
    scaled with the frame like the editor preview, so both agree at any size."""
    # the default keeps the old integer maths exactly (float 100/9 can land on 119.99…)
    h = int(frame_h / 9) if size_pct == LOGO_SIZE_DEFAULT else round(frame_h * size_pct / 100)
    return max(2, h), round(frame_h * 28 / 1080)


def _overlay_xy(position: str, margin: int = 28) -> str:
    p = (position or "Top Right").lower()
    x = f"W-w-{margin}" if "right" in p else f"{margin}"
    y = f"H-h-{margin}" if "bottom" in p else f"{margin}"
    if "center" in p:
        x = "(W-w)/2"
    return f"{x}:{y}"


def _render_titlecard(text, dur_ms, dims, font, work, tag, brand: dict | None = None, logo: Path | None = None) -> Path:
    w, h = dims
    dur_s = max(0.5, dur_ms / 1000.0)
    chash = _sha(tag, text, dur_ms, dims, brand, str(logo))
    clip = work / f"{tag}_{chash}.mp4"
    if clip.exists():
        return clip
    capfile = work / f"{tag}_{chash}.txt"
    capfile.write_text(textwrap.fill(text or "", width=30))
    # a brand card is coloured text straight on the brand gradient; the plain card
    # keeps its white-on-dark-box look
    dt = (_drawtext(font, capfile, size=int(w / 20), y="(h-th)/2",
                    color="0x" + _hex(str(brand.get("text_color") or ""), "ffffff"), box=False)
          if brand else _drawtext(font, capfile, size=int(w / 20), y="(h-th)/2"))

    # background: brand gradient (primary -> accent) or the default dark slate
    inputs = ["-f", "lavfi"]
    if brand:
        c0 = _hex(brand.get("primary_color"), "6d5dfb")
        c1 = _hex(brand.get("accent_color"), "a855f7")
        inputs += ["-i", f"gradients=s={w}x{h}:c0=0x{c0}:c1=0x{c1}:x0=0:y0=0:x1={w}:y1={h}"]
    else:
        inputs += ["-i", f"color=c=0x0b0f1a:s={w}x{h}"]
    inputs += ["-f", "lavfi", "-i", f"anullsrc=r={AUDIO_RATE}:cl=mono"]

    steps = [f"[0:v]scale={w}:{h}[bg]"]
    last = "bg"
    if logo is not None:
        inputs += ["-i", str(logo)]  # index 2
        lh = int(h / 5)
        steps.append(f"[2:v]scale=-1:{lh}[lg]")
        steps.append(f"[{last}][lg]overlay=(W-w)/2:{int(h*0.20)}[bl]")
        last = "bl"
    tail = (dt + ",") if dt else ""
    steps.append(f"[{last}]{tail}format=yuv420p,fps={FPS},setsar=1[v]")
    fc = ";".join(steps)

    _run([
        "ffmpeg", "-y", *inputs,
        "-filter_complex", fc, "-map", "[v]", "-map", "1:a",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", CRF, "-pix_fmt", "yuv420p",
        "-video_track_timescale", str(MP4_TIMESCALE),
        "-c:a", "aac", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS),
        "-t", f"{dur_s:.3f}", str(clip),
    ])
    return clip


def _bold_font(font: str) -> str:
    """The bold face next to the regular one (DejaVuSans.ttf -> DejaVuSans-Bold.ttf,
    Liberation…-Regular -> …-Bold); the regular face when there is none."""
    p = Path(font)
    for cand in (p.with_name(p.stem + "-Bold" + p.suffix),
                 p.with_name(p.name.replace("-Regular", "-Bold"))):
        if cand != p and cand.exists():
            return str(cand)
    return font


def _diagonal_gradient(w: int, h: int, c0: str, c1: str) -> np.ndarray:
    """A BGR image fading evenly from c0 (top-left) to c1 (bottom-right), like the
    editor preview's CSS `linear-gradient(to bottom right, c0, c1)`."""
    t = (np.linspace(0, 1, w)[None, :] + np.linspace(0, 1, h)[:, None]) / 2
    a = np.array([int(c0[i:i + 2], 16) for i in (4, 2, 0)], float)  # BGR
    b = np.array([int(c1[i:i + 2], 16) for i in (4, 2, 0)], float)
    return np.clip(a + (b - a) * t[..., None], 0, 255).astype(np.uint8)


def _render_template_card(item: dict, dur_ms: int, dims: tuple[int, int], font: str | None,
                          work: Path, tag: str, brand: dict | None = None,
                          logo: Path | None = None) -> Path:
    """A designed title card (titlecard.layout) as a clip: background, colour blocks,
    the logo, then each line of text. Without a font (no drawtext) the card still
    plays, without its words, like the plain card."""
    w, h = dims
    dur_s = max(0.5, dur_ms / 1000.0)
    ratio = None
    if logo is not None:
        img = cv2.imread(str(logo), cv2.IMREAD_UNCHANGED)
        ratio = img.shape[1] / img.shape[0] if img is not None and img.shape[0] else None
    card = titlecard_layout(item, dims, brand, logo is not None, ratio)
    chash = _sha("tpl1", card, dur_ms, dims, str(logo), font)
    clip = work / f"{tag}_{chash}.mp4"
    if clip.exists():
        return clip
    work.mkdir(parents=True, exist_ok=True)
    bg = card["bg"]
    if "c0" in bg:
        # drawn here, not with lavfi `gradients`: that source rotates over time and
        # doesn't spread evenly, so the card came out one flat colour
        still = work / f"{tag}_{chash}_bg.png"
        cv2.imwrite(str(still), _diagonal_gradient(w, h, bg["c0"], bg["c1"]))
        src_in = ["-loop", "1", "-framerate", str(FPS), "-i", str(still)]
    else:
        src_in = ["-f", "lavfi", "-i", f"color=c=0x{bg['color']}:s={w}x{h}"]
    inputs = [*src_in, "-f", "lavfi", "-i", f"anullsrc=r={AUDIO_RATE}:cl=mono"]
    steps = [f"[0:v]scale={w}:{h},format=yuv420p" + "".join(
        f",drawbox=x={r['x']}:y={r['y']}:w={r['w']}:h={r['h']}:color=0x{r['color']}"
        f"{'@%.2f' % r['alpha'] if r.get('alpha', 1) < 1 else ''}:t=fill"
        for r in card["rects"]) + "[bg]"]
    last = "bg"
    if logo is not None and card["logo"]:
        lg = card["logo"]
        x = {"left": f"{lg['x']}", "center": f"{lg['x']}-w/2", "right": f"{lg['x']}-w"}[lg["anchor"]]
        inputs += ["-i", str(logo)]  # index 2
        steps.append(f"[2:v]scale=-1:{lg['h']}[lg]")
        steps.append(f"[{last}][lg]overlay=x={x}:y={lg['y']}[bl]")
        last = "bl"
    draws = []
    if font:
        bold = _bold_font(font)
        for i, t in enumerate(card["texts"]):
            tf = work / f"{tag}_{chash}_{i}.txt"
            tf.write_text(t["text"])
            x = f"{t['x']}-text_w/2" if t["align"] == "center" else f"{t['x']}"
            alpha = f"@{t['alpha']:.2f}" if t["alpha"] < 1 else ""
            # expansion=none: a % in a title is text, not a drawtext expression
            draws.append(f"drawtext=fontfile={bold if t['bold'] else font}:textfile={tf}:expansion=none"
                         f":fontcolor=0x{t['color']}{alpha}:fontsize={t['size']}:x={x}:y={t['y']}")
    tail = ",".join([*draws, "format=yuv420p", f"fps={FPS}", "setsar=1"])
    steps.append(f"[{last}]{tail}[v]")
    ok = _run([
        "ffmpeg", "-y", *inputs,
        "-filter_complex", ";".join(steps), "-map", "[v]", "-map", "1:a",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", CRF, "-pix_fmt", "yuv420p",
        "-video_track_timescale", str(MP4_TIMESCALE),
        "-c:a", "aac", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS),
        "-t", f"{dur_s:.3f}", str(clip),
    ])
    if not ok:
        raise RuntimeError(f"title card {tag} render failed")
    return clip


def _has_audio(path: Path) -> bool:
    """True when the file carries at least one audio stream."""
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    return proc.returncode == 0 and bool(proc.stdout.strip())


def insert_fit(item: dict) -> str:
    """How an inserted clip meets the frame: "contain" shows it whole, "cover"
    fills the frame and cuts what doesn't fit. Pure.

    A video shows whole unless the user chose "fill". "cover" is NOT that choice:
    the Media tab saved it on every video without asking, and now that the frame
    follows the recording it would cut a 16:9 intro in a 16:10 video. Images keep
    their own long-standing rule and setting."""
    if item.get("type") == "video":
        return "cover" if item.get("fit") == "fill" else "contain"
    return "contain" if item.get("fit") == "contain" or item.get("nobg") else "cover"


def _render_media_card(media_key: str, media_type: str, duration_ms: int, dims: tuple[int, int], work: Path,
                       tag: str, *, trim_start_ms: int = 0, trim_end_ms: int | None = None,
                       keep_audio: bool = True, fit: str = "cover",
                       background: dict | None = None) -> tuple[Path, int]:
    """Normalize an inserted image or video (intro/outro/between scenes) to a
    concat-ready clip. A video plays its trimmed window with its own sound
    (unless muted); an image holds for `duration_ms`. fit="contain" letterboxes
    onto the dark card colour instead of cropping — for cut-out logos and
    portrait media, where a cover crop would cut the subject off. With a project
    backdrop on, whole media sits on it, inset like the scenes so it shows on all
    four sides. Without one, a whole video goes on black and an image on the card."""
    source = store.fetch(media_key)
    if source is None:
        raise FileNotFoundError(f"inserted media missing: {media_key}")
    t0 = max(0, int(trim_start_ms or 0)) if media_type == "video" else 0
    if media_type == "video":
        actual_ms = _probe_duration_ms(source) or duration_ms
        end_ms = min(int(trim_end_ms), actual_ms) if trim_end_ms else actual_ms
        dur_ms = max(500, end_ms - t0)
    else:
        dur_ms = max(500, int(duration_ms))
    w, h = dims
    # A video card keeps its own soundtrack; an image (or a silent/muted video)
    # gets a silent track so the concat always sees an audio stream. Either way
    # the track is downmixed to the scene clips' layout (see AUDIO_CHANNELS) —
    # "v4" in the hash retires the stereo clips older renders cached.
    keep_audio = bool(keep_audio) and media_type == "video" and _has_audio(source)
    # Only whole media depends on the backdrop, so filled clips and images with
    # no backdrop keep their old hash and re-render nothing.
    whole_video = fit == "contain" and media_type == "video"
    backdrop = background if fit == "contain" and (background or {}).get("enabled") else None
    # Rounded like the scenes, unless the media is see-through (see _is_opaque_image).
    src_dims = _probe_dims(source) if backdrop else None
    rounded = bool(src_dims) and (media_type == "video" or _is_opaque_image(source))
    if backdrop:
        gap = ("inset", _bg_key(backdrop), *([ROUNDED] if rounded else []))
    else:
        gap = ("black",) if whole_video else ()
    chash = _sha("v4", tag, media_key, media_type, dur_ms, t0, dims, keep_audio, fit, *gap)
    clip = work / f"{tag}_{chash}.mp4"
    if clip.exists():
        return clip, dur_ms
    seek = ["-ss", f"{t0 / 1000:.3f}"] if t0 else []
    inputs = (["-loop", "1", "-i", str(source)] if media_type == "image" else [*seek, "-i", str(source)])
    if keep_audio:
        audio_map = ["-map", "0:a:0"]
    else:
        inputs += ["-f", "lavfi", "-i", f"anullsrc=r={AUDIO_RATE}:cl=mono"]
        audio_map = ["-map", "1:a:0"]
    if fit == "contain":
        if backdrop:
            gap_src = _bg_source(backdrop, dims)
        else:
            gap_src = f"color=c={'black' if whole_video else '0x0b0f1a'}:s={w}x{h}:r={FPS}"
        inputs += ["-f", "lavfi", "-i", gap_src]
        bg_idx = 2 if not keep_audio else 1
        box_w, box_h = (int(w * BG_INSET), int(h * BG_INSET)) if backdrop else (w, h)
        if rounded:
            # the exact fitted size, so the mask's corners land on the picture's
            ratio = min(box_w / src_dims[0], box_h / src_dims[1])
            fit_w, fit_h = max(2, int(src_dims[0] * ratio)), max(2, int(src_dims[1] * ratio))
            inputs += ["-loop", "1", "-framerate", str(FPS), "-i", str(_corner_mask(fit_w, fit_h, work))]
            graph = (f"[0:v]scale={fit_w}:{fit_h},format=rgba[sq];[{bg_idx + 1}:v]format=gray[corners];"
                     f"[sq][corners]alphamerge[fg];")
        else:
            graph = f"[0:v]scale={box_w}:{box_h}:force_original_aspect_ratio=decrease,format=rgba[fg];"
        graph += f"[{bg_idx}:v][fg]overlay=(W-w)/2:(H-h)/2:shortest=1,fps={FPS},setsar=1,format=yuv420p[v]"
    else:
        graph = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                 f"fps={FPS},setsar=1,format=yuv420p[v]")
    ok = _run([
        "ffmpeg", "-y", *inputs, "-filter_complex", graph, "-map", "[v]", *audio_map,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", CRF, "-pix_fmt", "yuv420p",
        "-video_track_timescale", str(MP4_TIMESCALE),
        "-c:a", "aac", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS),
        "-t", f"{dur_ms / 1000:.3f}", str(clip),
    ])
    if not ok:
        raise RuntimeError(f"media card render failed: {media_key}")
    return clip, dur_ms


def _render_insert(item: dict, dims: tuple[int, int], font: str | None, work: Path,
                   brand: dict | None, logo: Path | None,
                   background: dict | None = None) -> tuple[Path, int] | None:
    """One inserted clip (editspec.effective_inserts item) -> (clip, duration).
    Missing media (a deleted library asset) is skipped with a warning instead
    of failing the whole export."""
    tag = f"ins_{_sha(item.get('id'))[:8]}"
    if item.get("type") == "title":
        dur = max(500, int(item.get("duration_ms") or 2000))
        if template_of(item):
            return _render_template_card(item, dur, dims, font, work, tag, brand=brand, logo=logo), dur
        return _render_titlecard(str(item.get("title") or ""), dur, dims, font, work, tag,
                                 brand=brand, logo=logo), dur
    try:
        return _render_media_card(
            str(item["media_key"]), str(item.get("type") or "image"), int(item.get("duration_ms") or 2000),
            dims, work, tag, trim_start_ms=int(item.get("trim_start_ms") or 0),
            trim_end_ms=int(item["trim_end_ms"]) if item.get("trim_end_ms") else None,
            keep_audio=item.get("keep_audio", True) is not False,
            fit=insert_fit(item), background=background,
        )
    except FileNotFoundError as e:
        log.warning("%s — skipping that insert", e)
        return None


def _overlay_graph(overlays: list[dict], placed: list[Placed], dims: tuple[int, int]) -> tuple[list[str], str]:
    """Extra ffmpeg inputs + a filter graph ending in [vout] that composites the
    Media-tab overlays (logos, picture-in-picture) over the concatenated video,
    each only inside its output windows. ("", "") when there is nothing to draw.
    Input 0 is the concat; overlays are inputs 1..n in list order."""
    inputs: list[str] = []
    steps: list[str] = []
    last = "0:v"
    n = 0
    for ov in overlays:
        wins = overlay_windows(placed, ov.get("range", "all"))
        if not wins:
            continue
        src = store.fetch(str(ov["media_key"]))
        if src is None:
            log.warning("overlay media missing: %s — skipped", ov.get("media_key"))
            continue
        is_video = ov.get("type") == "video"
        if is_video:
            inputs += (["-stream_loop", "-1"] if ov.get("loop", True) else []) + ["-i", str(src)]
        else:
            inputs += ["-loop", "1", "-i", str(src)]
        n += 1
        x, y, bw, bh = overlay_box(ov, dims)
        try:
            op = min(1.0, max(0.05, float(ov.get("opacity", 1.0))))
        except (TypeError, ValueError):
            op = 1.0
        start = wins[0][0] / 1000
        chain = f"[{n}:v]"
        if is_video:  # start playing where it first appears, not at t=0
            chain += f"setpts=PTS-STARTPTS+{start:.3f}/TB,"
        chain += (f"scale={bw}:{bh}:force_original_aspect_ratio=decrease,format=rgba,"
                  f"colorchannelmixer=aa={op:.2f}[ov{n}]")
        steps.append(chain)
        out = f"v{n}"
        steps.append(f"[{last}][ov{n}]overlay=x={x}+({bw}-w)/2:y={y}+({bh}-h)/2:"
                     f"enable='{enable_expr(wins)}':eof_action=pass:shortest=0[{out}]")
        last = out
    if not n:
        return [], ""
    steps.append(f"[{last}]format=yuv420p[vout]")
    return inputs, ";".join(steps)


def _exact_audio(clip: Path, slot_ms: int) -> Path:
    """The clip's soundtrack as PCM of exactly `slot_ms`, cached next to the clip.

    The concat's audio clock is built from these, not from the clips' AAC
    tracks. AAC frames are 1024 samples, so a clip's decoded audio runs up to
    one frame past its slot (or a little short of it), and the join — which
    appends decoded samples, timestamps ignored — slid the narration ~30 ms
    later at every seam: 0.2 s behind the picture by the eighth scene, with
    click-zooms and captions landing before the words they belong to. PCM has
    no frame padding, so the sum of these tracks is the timeline total by
    construction, exactly as `build_timeline` promises."""
    wav = clip.with_suffix(".wav")
    if wav.exists():
        return wav
    part = clip.with_suffix(".part.wav")
    ok = _run(["ffmpeg", "-y", "-i", str(clip), "-vn", "-af", "apad", "-t", f"{slot_ms / 1000:.3f}",
               "-c:a", "pcm_s16le", "-ar", str(AUDIO_RATE), "-ac", str(AUDIO_CHANNELS), str(part)])
    if not ok or not part.exists():
        raise RuntimeError(f"audio extract failed: {clip.name}")
    part.replace(wav)
    return wav


def _join_cmd(video_list: Path, audio_list: Path, ov_inputs: list[str], ov_graph: str,
              total_ms: int, out: Path, crf: str = CRF, preset: str = "veryfast",
              post: str = "") -> list[str]:
    """ffmpeg command for the final join: video from the clip concat (input 0),
    Media-tab overlays composited in the same encode (inputs 1..n, see
    _overlay_graph), and audio from the exact-length PCM concat — appended
    LAST so the overlay input indices hold. `post` is a filter chain run on the
    finished picture (the transitions), after the overlays so they fade too."""
    a_idx = 1 + sum(1 for x in ov_inputs if x == "-i")
    graph = ov_graph
    if post:
        graph = (ov_graph.replace("[vout]", "[pre]") + f";[pre]{post}[vout]") if ov_graph \
            else f"[0:v]{post}[vout]"
    video_map = ["-filter_complex", graph, "-map", "[vout]"] if graph else ["-map", "0:v"]
    return ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(video_list), *ov_inputs,
            "-f", "concat", "-safe", "0", "-i", str(audio_list),
            *video_map, "-map", f"{a_idx}:a",
            "-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-t", f"{total_ms / 1000:.3f}", str(out)]


def _music_mix_cmd(video: Path, music_src: Path, music: dict, total_ms: int, out: Path) -> list[str]:
    """ffmpeg command mixing a looped music bed under the narration: gain, a
    start offset into the track, fade in/out, and (by default) ducking — the
    music dips while someone is speaking (sidechain on the narration) and comes
    back up in the pauses, so a loud track never buries the voice."""
    gain = float(music.get("gain_db") if music.get("gain_db") is not None else -18)
    fi = max(0, int(music.get("fade_in_ms") if music.get("fade_in_ms") is not None else 1000)) / 1000
    fo = max(0, int(music.get("fade_out_ms") if music.get("fade_out_ms") is not None else 2000)) / 1000
    offset = max(0, int(music.get("start_ms") or 0)) / 1000
    total = max(0.5, total_ms / 1000)
    fo = min(fo, total / 2)
    bed = f"[1:a]volume={gain:.1f}dB"
    if fi:
        bed += f",afade=t=in:d={fi:.2f}"
    if fo:
        bed += f",afade=t=out:st={max(0.0, total - fo):.2f}:d={fo:.2f}"
    if music.get("duck", True):
        graph = (f"[0:a]asplit=2[voice][sc];{bed}[bed];"
                 f"[bed][sc]sidechaincompress=threshold=0.02:ratio=6:attack=15:release=450[duck];"
                 f"[voice][duck]amix=inputs=2:duration=first:normalize=0:dropout_transition=3,"
                 f"alimiter=limit=0.95[a]")
    else:
        graph = (f"{bed}[bed];[0:a][bed]amix=inputs=2:duration=first:normalize=0:dropout_transition=3,"
                 f"alimiter=limit=0.95[a]")
    return ["ffmpeg", "-y", "-i", str(video), "-stream_loop", "-1",
            *(["-ss", f"{offset:.3f}"] if offset else []), "-i", str(music_src),
            "-filter_complex", graph, "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac",
            "-ar", "24000", "-shortest", str(out)]


def _music_source(music: dict | None, work: Path) -> Path | None:
    """The background-music file to loop under the narration: the user's library
    track, or nothing. There used to be a synthesized fallback pad (eight sine
    waves seesawing between two chords, on a 48 s loop whose baked-in fades
    dipped to silence at every wrap) — it sounded like a test tone under the
    voice, so "music on, no track chosen" now means no music, and the Media tab
    says so instead of quietly substituting."""
    if not music or not music.get("enabled"):
        return None
    key = music.get("storage_key")
    if not key:
        return None
    p = store.fetch(key)
    if p is None:
        log.warning("music track %s missing; delivering the video without music", key)
    return p


def _extract_audio(src_video: Path, start_ms: int, end_ms: int, out: Path, tempo: float = 1.0) -> int:
    """Extract the original narration for a step's source window, optionally
    time-compressed (atempo) for pacing. Returns the OUTPUT duration ms."""
    dur_ms = max(300, end_ms - start_ms)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-ss", f"{start_ms / 1000:.3f}", "-t", f"{dur_ms / 1000:.3f}",
           "-i", str(src_video), "-vn", "-ac", "1", "-ar", "24000"]
    if tempo > 1.001:
        cmd += ["-af", f"atempo={min(2.0, tempo):.3f}"]
        dur_ms = int(dur_ms / min(2.0, tempo))
    cmd += ["-c:a", "pcm_s16le", str(out)]
    _run(cmd)
    return max(300, dur_ms)


def _pad_audio(src: Path, out: Path, pad_ms: int) -> None:
    """Append pad_ms of silence to a narration clip (the inter-scene breather)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    _run(["ffmpeg", "-y", "-i", str(src), "-af", f"apad=pad_dur={pad_ms / 1000:.3f}",
          "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(out)])


@dataclass
class StepAudio:
    path: str
    duration_ms: int
    cached: bool
    gap_ms: int  # SCENE_GAP_MS if this is a narrated (TTS) clip, else 0
    # Only for a script with pause markers: (spoken text, start_ms, end_ms) per
    # voiced stretch, on the clip's clock — what captions are timed against.
    cues: list[tuple[str, int, int]] | None = None


def _paused_step_audio(
    parts: list[str | float], *, work: Path, voice: dict[str, Any], pace: float
) -> StepAudio | None:
    """Voice a script that contains pause markers: each spoken stretch is
    synthesised on its own (so it shares the TTS cache with any other scene
    saying the same words, and editing one pause re-synthesises nothing), then
    joined with silences of the marked lengths plus the usual scene breather.
    None when the join fails — the caller then voices the text without pauses."""
    inputs: list[Path] = []
    names: list[str] = []
    cues: list[tuple[str, int, int]] = []
    cached = True
    t = 0
    for p in parts:
        if isinstance(p, float):
            ms = int(round(p * 1000))
            sil = work / f"pause_{ms}.wav"
            if not sil.exists():
                _silent_wav(sil, ms)
            inputs.append(sil)
            names.append(f"p{ms}")
            t += ms
        else:
            r = _synth(p, voice, pace)
            local = store.local_path(r.storage_key)
            inputs.append(local)
            names.append(local.stem)
            cues.append((p, t, t + r.duration_ms))
            t += r.duration_ms
            cached = cached and r.cached
    out = work / f"pad{SCENE_GAP_MS}_pz{_sha(names)}.wav"
    if not out.exists():
        cmd = ["ffmpeg", "-y"]
        for p in inputs:
            cmd += ["-i", str(p)]
        chain = "".join(f"[{i}:a]" for i in range(len(inputs)))
        cmd += ["-filter_complex",
                f"{chain}concat=n={len(inputs)}:v=0:a=1,apad=pad_dur={SCENE_GAP_MS / 1000:.3f}[a]",
                "-map", "[a]", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(out)]
        if not _run(cmd) or not out.exists():
            return None
    return StepAudio(str(out), t + SCENE_GAP_MS, cached, SCENE_GAP_MS, cues)


def compute_step_audio(
    s: dict[str, Any], *, work: Path, src_video: Path | None, pace: float,
    voice: dict[str, Any], use_original: bool,
) -> StepAudio:
    """Resolve one segment's audio clip + its output-clock duration: the single
    source of truth for scene pacing, shared by the render and the editor's
    live-preview so the two can never drift apart. A silent scene keeps its
    full source length (scaled only by `pace`); a narrated scene takes its
    real TTS length plus the SCENE_GAP_MS breather every narrated scene gets
    in the render."""
    script = effective_script(s.get("words", []), s.get("removed", []))
    src_ms = max(0, s.get("source_end_ms", 0) - s.get("source_start_ms", 0))
    if not spoken_text(script):  # nothing to say (a lone pause marker counts as nothing)
        dur_ms = max(300, int(src_ms / pace))
        apath = work / f"sil_{s['step_id']}_{dur_ms}.wav"
        if not apath.exists():
            _silent_wav(apath, dur_ms)
        return StepAudio(str(apath), dur_ms, False, 0)
    if use_original and src_video is not None:
        apath = work / f"orig_{s['step_id']}_{pace:.2f}.wav"
        dur_ms = _extract_audio(
            src_video, s.get("source_start_ms", 0), s.get("source_end_ms", 0), apath, tempo=pace,
        )
        return StepAudio(str(apath), dur_ms, False, 0)
    # Pause markers take their own path; a script without one must stay on the
    # exact path below, or every existing clip's hash (via the audio file name)
    # would change and nothing would be reused.
    parts = split_pauses(script)
    if any(isinstance(p, float) for p in parts):
        paused = _paused_step_audio(parts, work=work, voice=voice, pace=pace)
        if paused is not None:
            return paused
        script = spoken_text(script)
    r = _synth(script, voice, pace)
    tts_local = store.local_path(r.storage_key)
    padded = work / f"pad{SCENE_GAP_MS}_{tts_local.stem}.wav"
    if not padded.exists():
        _pad_audio(tts_local, padded, SCENE_GAP_MS)
    dur_ms = r.duration_ms + SCENE_GAP_MS
    path = str(padded if padded.exists() else tts_local)
    return StepAudio(path, dur_ms, r.cached, SCENE_GAP_MS)


def run_render(render_job_id: str) -> dict:
    db = SessionLocal()
    watch = work = existing = None
    try:
        job = db.get(RenderJob, render_job_id)
        if job is None:
            log.warning("render job %s not found; skipping", render_job_id)
            return {"render_job_id": render_job_id, "skipped": "render job not found"}
        if job.status == "stopped" or job.stop_requested:  # stopped while still queued
            job.status = "stopped"
            db.commit()
            return {"render_job_id": render_job_id, "stopped": True}
        global _tts_made
        _stop_event.clear()
        _tts_made = []
        from worker.pipeline.progress import StopWatch

        watch = StopWatch(RenderJob, job.id, _stop_event).__enter__()
        job.status = "running"
        job.progress = 0.0
        job.message = "Preparing render…"
        db.commit()
        from worker.pipeline.progress import Heartbeat, Reporter

        report = Reporter(RenderJob, job.id)
        heartbeat = Heartbeat(RenderJob, job.id).__enter__()

        vp = db.get(VideoProject, job.video_project_id)
        spec = vp.edit_spec_json
        captions = bool(spec.get("captions", {}).get("enabled", True))
        voice = spec.get("voice", {"voice_id": "alloy", "speed": 1.0})
        font = _font()

        # source video (if any) for still extraction — from the latest session's asset
        graph = db.scalar(
            select(WorkflowGraphRow)
            .where(WorkflowGraphRow.project_id == vp.project_id)
            .order_by(WorkflowGraphRow.version.desc())
        )
        src_video, src_session_id = _find_source_video(db, vp.project_id)
        src_dims = _probe_dims(src_video) if src_video else None
        dims = export_dims(spec, src_dims)
        picture = picture_box(spec, src_dims, dims)
        quality, final_crf, final_preset = export_quality(spec)

        segs = spec.get("segments", [])
        # skip: scenes flagged "skipped" are dropped from the render entirely.
        segs = [s for s in segs if not s.get("skipped")]
        # multi-range crops; a spec saved before `crops` existed falls back to the
        # legacy single crop. An explicit empty list means "no crops" (do NOT
        # resurrect the legacy one — the user removed them all).
        crops = spec.get("crops")
        if crops is None:
            crops = [spec["crop"]] if spec.get("crop") else []
        elements = spec.get("elements")
        # standalone timeline zooms (independent of scenes; win over scene zooms)
        tl_zooms = spec.get("zooms") or []
        # trim: keep only scenes whose source start falls inside [start, end].
        trim = spec.get("trim") or {}
        if trim.get("enabled") and trim.get("end_ms", 0) > trim.get("start_ms", 0):
            t0, t1 = trim["start_ms"], trim["end_ms"]
            kept = [s for s in segs if t0 <= s.get("source_start_ms", 0) <= t1]
            if kept:
                segs = kept
        use_original = bool(voice.get("use_original")) and src_video is not None
        work = store.local_path(f"renders/{vp.id}")
        work.mkdir(parents=True, exist_ok=True)
        existing = {p.name for p in work.iterdir()}

        # Click/motion auto-zoom, for scenes without an explicit (bbox/user) zoom:
        # 1) recorded click telemetry — zoom EXACTLY where the mouse clicked;
        # 2) else frame-diff motion centroid (visual approximation of the click).
        # Density is throttled: an auto zoom on every scene reads as continuous
        # zooming, so keep at least ZOOM_COOLDOWN_MS between zoom-ins (user-set
        # zooms are always honoured and reset the cooldown). Auto zooms already
        # in the spec that violate the cooldown are thinned out here too, so an
        # over-zoomed older project calms down on its next render.
        zoomed_click = zoomed_motion = zoomed_thinned = 0
        if spec.get("motion_zoom", True) and src_video is not None:
            from worker.pipeline.autoedit import _motion_centroid, probe_dims

            clicks = _click_points(db, src_session_id)
            vdims = probe_dims(src_video)
            last_zoom_ms = -ZOOM_COOLDOWN_MS
            for s in segs:
                z = s.get("zoom") or {}
                t0ms = s.get("source_start_ms", 0)
                t1ms = max(s.get("source_end_ms", 0), t0ms + 600)
                if z.get("enabled") and not z.get("auto"):
                    last_zoom_ms = t0ms  # user zoom: always keep, resets the cooldown
                    continue
                due = t0ms - last_zoom_ms >= ZOOM_COOLDOWN_MS and t1ms - t0ms >= ZOOM_MIN_SCENE_MS
                if z.get("enabled"):  # auto zoom already in the spec
                    if due:
                        last_zoom_ms = t0ms
                    else:
                        z["enabled"] = False  # too soon after the last one — thin it
                        zoomed_thinned += 1
                    continue
                if z.get("auto") is False:
                    continue  # user explicitly turned zoom OFF for this scene
                if not due:
                    continue
                # the click that opens the scene (scene windows start at click time)
                hit = next((c for c in clicks if t0ms - 250 <= c[0] <= t1ms), None)
                if hit:
                    cx, cy, scale = hit[1], hit[2], 1.6
                    zoomed_click += 1
                else:
                    cx, cy, scale = _motion_centroid(src_video, t0ms / 1000.0, t1ms / 1000.0, vdims)
                    zoomed_motion += int(scale > 1.0)
                if scale > 1.0:
                    last_zoom_ms = t0ms
                    s["zoom"] = {
                        "enabled": True,
                        "scale": round(min(1.8, scale), 3),
                        "cx": cx,
                        "cy": cy,
                        "speed": 3,
                        "auto": True,  # added by the renderer; user-tweakable in the Zoom tab
                    }
            log.info("auto-zoom: %d click-centered, %d motion-centered, %d thinned of %d scenes",
                     zoomed_click, zoomed_motion, zoomed_thinned, len(segs))
            # Persist the auto-added (and thinned) zooms into the edit spec so they
            # show up in the editor's Zoom tab, where the user can tweak them.
            if zoomed_click or zoomed_motion or zoomed_thinned:
                from sqlalchemy.orm.attributes import flag_modified

                flag_modified(vp, "edit_spec_json")
                db.commit()

        # Pacing: every scene — narrated or silent — runs at the same `pace`
        # tempo (1.0 = original speed, full source length kept either way).
        pace = min(1.5, max(1.0, float(spec.get("pace") or DEFAULT_PACE)))

        # per-step audio (TTS, or the original narration if "use original voice") -> timeline
        step_inputs = []
        tts_synth = tts_cached = 0
        for vi, s in enumerate(segs):
            _check_stop()
            report(0.15 * vi / max(1, len(segs)), f"Generating voiceover {vi + 1} of {len(segs)}…")
            audio = compute_step_audio(
                s, work=work, src_video=src_video, pace=pace, voice=scene_voice(voice, s),
                use_original=use_original,
            )
            s["_audio_path"] = audio.path
            if audio.gap_ms:
                s["_gap_ms"] = audio.gap_ms  # captions stop before the breather
            if audio.cues:
                s["_cues"] = audio.cues
                tts_cached += int(audio.cached)
                tts_synth += int(not audio.cached)
            z = s.get("zoom") or {}
            step_inputs.append(
                StepInput(
                    step_id=s["step_id"],
                    tts_duration_ms=audio.duration_ms,
                    source_start_ms=s.get("source_start_ms", 0),
                    source_end_ms=s.get("source_end_ms", 0),
                    click_x=z.get("cx") if z.get("enabled") else None,
                    click_y=z.get("cy") if z.get("enabled") else None,
                    viewport_w=1, viewport_h=1,  # cx/cy already normalized
                    zoom_enabled=bool(z.get("enabled")),
                    zoom_scale=float(z.get("scale", 1.6)),
                )
            )
        timeline = build_timeline(step_inputs)

        # Brand package: gradient intro/outro cards + a logo watermark on scenes.
        brand = spec.get("brand") or None
        logo = None
        logo_pos = "Top Right"
        logo_size = LOGO_SIZE_DEFAULT
        logo_at = None
        if brand:
            logo = _brand_logo(brand, work)
            logo_pos = str(brand.get("logo_position") or "Top Right")
            logo_size = logo_size_pct(brand)
            logo_at = logo_xy(brand)
        background = resolve_background(spec)

        clips: list[Path] = []
        slot_ms: list[int] = []  # each clip's length on the output clock (see _exact_audio)
        rendered = reused = 0
        # Media tab: full-screen inserts spliced between scene clips (outside the
        # scene timeline — see placement.py) and overlays composited at concat.
        all_ids = [str(x.get("step_id")) for x in spec.get("segments", [])]
        slots = insert_slots(effective_inserts(spec), all_ids, [str(x.get("step_id")) for x in segs])
        placed: list[Placed] = []
        clock = 0
        inserts_done = 0

        def add_inserts(slot: int) -> None:
            nonlocal clock, inserts_done
            for sl, item in slots:
                if sl != slot:
                    continue
                got = _render_insert(item, dims, font, work, brand, logo, background)
                if got is None:
                    continue
                clip_path, dur = got
                clips.append(clip_path)
                slot_ms.append(dur)
                placed.append(Placed("insert", clock, clock + dur))
                clock += dur
                inserts_done += 1

        add_inserts(-1)
        n_segs = max(1, len(segs))
        for i, (s, seg_tl) in enumerate(zip(segs, timeline.segments)):
            _check_stop()
            report(0.15 + 0.7 * i / n_segs, f"Rendering scene {i + 1} of {len(segs)}…")
            clip, did = _render_segment(s, seg_tl, src_video, dims, captions, font, work,
                                        crops=crops, elements=elements, logo=logo, logo_pos=logo_pos,
                                        background=background, zooms=tl_zooms,
                                        picture=picture, logo_size=logo_size, logo_at=logo_at)
            clips.append(clip)
            slot_ms.append(seg_tl.out_duration_ms)
            placed.append(Placed("scene", clock, clock + seg_tl.out_duration_ms,
                                 int(s.get("source_start_ms", 0)), int(s.get("source_end_ms", 0))))
            clock += seg_tl.out_duration_ms
            rendered += int(did)
            reused += int(not did)
            add_inserts(i)
        if not segs:
            add_inserts(0)

        # concat (re-encode for safe, uniform output); overlays ride the same encode.
        # Video comes from the clips; audio from exact-length PCM per clip so the
        # narration cannot slide against the picture at the seams (_exact_audio).
        report(0.87, "Joining scenes into the final video…")
        list_file = work / "concat.txt"
        list_file.write_text("".join(f"file '{c}'\n" for c in clips))
        audio_list = work / "concat_audio.txt"
        audio_list.write_text("".join(f"file '{_exact_audio(c, ms)}'\n" for c, ms in zip(clips, slot_ms)))
        music = spec.get("music") or {}
        music_src = _music_source(music, work)
        overlays = [o for o in spec.get("overlays") or [] if isinstance(o, dict) and o.get("media_key")]
        transition = transition_of(spec)
        post = transition_chain(transition, slot_ms, dims[1])
        # only when set: a video without a transition keeps its old name (no re-join)
        overall = _sha([c.name for c in clips], music, overlays, quality,
                       *([transition] if transition else []))
        out_key = f"renders/{vp.id}/final_{overall}.mp4"
        out_path = store.local_path(out_key)
        # Unchanged content means the same name as the last finished video, so build
        # beside it and swap in only when complete: stopping or failing part way must
        # not leave a damaged file where a good one was.
        part_path = work / f"part_{overall}.mp4"
        ov_inputs, ov_graph = _overlay_graph(overlays, placed, dims)
        ok = _run(_join_cmd(list_file, audio_list, ov_inputs, ov_graph, clock, part_path,
                            crf=final_crf, preset=final_preset, post=post))
        if not ok and ov_graph:
            log.warning("overlay pass failed; exporting without overlays")
            ok = _run(_join_cmd(list_file, audio_list, [], "", clock, part_path,
                                crf=final_crf, preset=final_preset, post=post))
        if not ok and post:
            log.warning("transition pass failed; exporting without transitions")
            ok = _run(_join_cmd(list_file, audio_list, [], "", clock, part_path,
                                crf=final_crf, preset=final_preset))
        if not ok:
            raise RuntimeError("concat failed")

        # background music under the narration (video stream copied — only the
        # audio is remixed). Best-effort: a mix failure still delivers the video.
        if music_src is not None:
            mixed = work / f"final_{overall}_music.mp4"
            ok = _run(_music_mix_cmd(part_path, music_src, music, clock, mixed))
            if ok and mixed.exists():
                mixed.replace(part_path)
            else:
                log.warning("music mix failed; delivering the video without music")

        stats = {
            "segments_total": len(segs),
            "segments_rendered": rendered,
            "segments_reused": reused,
            "tts_synth": tts_synth,
            "tts_cached": tts_cached,
            "expected_body_ms": timeline.total_duration_ms,
            "pace": pace,
            "zoom_click": zoomed_click,
            "zoom_motion": zoomed_motion,
            "zoom_thinned": zoomed_thinned,
            "music": music_src is not None,
            "inserts": inserts_done,
            "overlays": len(overlays),
            "aspect": spec.get("aspect"),
            "video_shape": "recording" if matches_recording(spec) else spec.get("video_shape"),
            "quality": quality,
            "transition": transition,
            "dims": list(dims),
        }
        report(0.96, "Saving the video…")
        # the last chance to stop, and read directly: the watcher can be a second behind
        if db.scalar(select(RenderJob.stop_requested).where(RenderJob.id == job.id)):
            raise RenderStopped()
        part_path.replace(out_path)
        store.commit(out_key)
        heartbeat.__exit__(None, None, None)
        job.output_key = out_key
        job.stats_json = stats
        job.status = "done"
        job.progress = 1.0
        job.message = f"Rendered {rendered} scenes, reused {reused}"
        db.commit()
        project = db.get(Project, vp.project_id)
        record_event(
            "video",
            project.user_id if project else None,
            _probe_duration_ms(out_path) or None,
        )
        log.info("render done: %s", stats)
        return {"render_job_id": render_job_id, **stats}
    except Exception as e:
        if "heartbeat" in locals():
            heartbeat.__exit__(None, None, None)
        # A killed ffmpeg can surface as any failure, so the event decides, not the type.
        if isinstance(e, RenderStopped) or _stop_event.is_set():
            db.rollback()
            _discard_run(work, existing)
            job.status = "stopped"
            job.progress = None
            job.message = "Stopped"
            db.commit()
            log.info("render %s stopped", render_job_id)
            return {"render_job_id": render_job_id, "stopped": True}
        log.exception("render failed")
        if "job" in dir() and job is not None:
            job.status = "error"
            job.error_json = {"error": str(e)}
            db.commit()
        raise
    finally:
        if watch is not None:
            watch.__exit__(None, None, None)
            _stop_event.clear()
            _tts_made = None
        db.close()


def _find_source_video(db, project_id: str) -> tuple[Path | None, str | None]:
    """Locate the raw source video and the capture session it belongs to (the
    session carries the click telemetry + viewport used for click-centered zoom)."""
    from app.models import CaptureSession

    sess_ids = [
        s.id for s in db.scalars(
            select(CaptureSession).where(CaptureSession.project_id == project_id)
        )
    ]
    for sid in sess_ids:
        asset = db.scalar(
            select(MediaAsset).where(MediaAsset.session_id == sid, MediaAsset.kind == "raw_video")
        )
        if asset:
            p = store.fetch(asset.storage_key)
            if p is not None:
                return p, sid
    return None, None


def _click_points(db, session_id: str | None) -> list[tuple[int, float, float]]:
    """Recorded click positions as [(t_ms, cx, cy)] normalized to the viewport —
    the ground truth for where to center a zoom. Empty when the session has no
    telemetry (plain recorder / upload)."""
    if not session_id:
        return []
    from app.models import CaptureSession, Event

    sess = db.get(CaptureSession, session_id)
    vp = (sess.viewport_json or {}) if sess else {}
    vw, vh = vp.get("w") or 0, vp.get("h") or 0
    if not vw or not vh:
        return []
    out: list[tuple[int, float, float]] = []
    for e in db.scalars(select(Event).where(Event.session_id == session_id, Event.type == "click")):
        b = e.bbox_json
        if isinstance(b, (list, tuple)) and len(b) == 4:
            cx = min(1.0, max(0.0, (float(b[0]) + float(b[2]) / 2) / vw))
            cy = min(1.0, max(0.0, (float(b[1]) + float(b[3]) / 2) / vh))
            out.append((int(e.t_ms), round(cx, 4), round(cy, 4)))
    out.sort()
    return out
