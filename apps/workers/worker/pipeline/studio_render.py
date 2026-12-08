"""Draw AI Video scenes: storyboard scene -> silent 1080p clip.

A headless Chrome page (studio_assets/scene.html) draws each frame from the time
it is given, and the screenshots are piped straight into ffmpeg. A browser is the
one renderer that gives real type, glass blur, gradients and 3D at no licence or
API cost. No AI is involved here.

Two properties matter:

- **Only changed scenes are drawn.** A clip is named by the hash of everything that
  can change its pixels, so editing one line of a 30-scene video redraws one scene.
- **The page cannot reach anything.** It shows text from users and a model, so it
  runs with no network and no file access: every request is answered from `_serve`
  below (the page, the logos, this scene's pictures) or aborted.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import get_settings
from worker.pipeline.media import FFmpegError
from worker.pipeline.progress import check_cancelled

ASSETS = Path(__file__).parent / "studio_assets"
FPS = 30
CLIP_FPS = 15  # frames kept from a screen recording
ORIGIN = "http://studio.local"
DARK = {"hook", "title", "points", "compare", "cards", "media", "outro", "layout"}
LOGOS = ("logo-dark.svg", "logo-light.svg")


@dataclass
class SceneJob:
    index: int
    scene: dict[str, Any]
    theme: str | dict[str, Any]  # a preset's name, or a reference palette
    frames_n: int  # length of the clip, in video frames
    speech_s: float
    dark: bool
    prev_dark: bool
    last: bool
    pictures: list[Path] = field(default_factory=list)  # what the window shows, in order
    media_tag: str = ""  # identifies the pictures' content
    design: str = "glass"

    @property
    def dur(self) -> float:
        return self.frames_n / FPS

    def clip_name(self) -> str:
        sc = {k: v for k, v in self.scene.items() if k not in ("id", "narration")}
        engine = hashlib.sha1((ASSETS / "scene.html").read_bytes()).hexdigest()[:8]
        key = [engine, sc, self.theme, self.frames_n, round(self.speech_s, 2), self.dark, self.prev_dark,
               self.last, self.media_tag, self.design, self.index % 2 if self.scene["type"] == "media" else 0]
        return hashlib.sha1(json.dumps(key, sort_keys=True).encode()).hexdigest()[:20] + ".mp4"


def is_dark(scene: dict[str, Any], index: int) -> bool:
    """The opening words and the diagrams are on white, everything else on colour."""
    return scene["type"] in DARK and not (index == 0 and scene["type"] == "hook")


def extract_clip(src: Path, t0: float, t1: float, out_dir: Path) -> list[Path]:
    """A recording's frames between two times, as JPEGs (at most 60 seconds)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = sorted(out_dir.glob("*.jpg"))
    if not frames:
        proc = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{t0:.3f}", "-t", f"{min(60.0, t1 - t0):.3f}", "-i", str(src),
             "-vf", f"fps={CLIP_FPS},scale='min(1728,iw)':-2", "-q:v", "3", str(out_dir / "%05d.jpg")],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise FFmpegError((proc.stderr.strip().splitlines() or ["ffmpeg failed"])[-1])
        frames = sorted(out_dir.glob("*.jpg"))
    return frames


async def _launch(pw: Any, *, extra_args: list[str] | None = None, **kw: Any) -> Any:
    path = get_settings().chrome_path
    args = ["--force-color-profile=srgb", "--disable-dev-shm-usage", *(extra_args or [])]
    if path:
        return await pw.chromium.launch(executable_path=path, args=args, **kw)
    try:
        return await pw.chromium.launch(channel="chrome", args=args, **kw)
    except Exception:  # no Google Chrome: the browser `playwright install chromium` fetched
        return await pw.chromium.launch(args=args, **kw)


def _serve(current: dict[str, SceneJob | None]) -> Callable:
    async def handle(route: Any) -> None:
        path = route.request.url.removeprefix(ORIGIN + "/").split("?")[0]
        job = current["job"]
        if not route.request.url.startswith(ORIGIN + "/"):
            await route.abort()
        elif path == "":
            await route.fulfill(path=ASSETS / "scene.html", content_type="text/html; charset=utf-8")
        elif path in LOGOS:
            await route.fulfill(path=ASSETS / path)
        elif job and path.startswith("pic/") and path.rsplit("/", 1)[-1].isdigit() \
                and int(path.rsplit("/", 1)[-1]) < len(job.pictures):
            await route.fulfill(path=job.pictures[int(path.rsplit("/", 1)[-1])])
        else:
            await route.abort()

    return handle


async def _draw(page: Any, job: SceneJob, out: Path, on_frame: Callable[[], None]) -> None:
    await page.evaluate("d => load(d)", {
        "scene": job.scene, "theme": job.theme, "design": job.design, "index": job.index, "dur": job.dur, "speech": job.speech_s,
        "dark": job.dark, "prevDark": job.prev_dark, "last": job.last,
        # the index keeps one scene's pictures from being served from another's cache
        "frames": [f"/pic/{job.index}/{i}" for i in range(len(job.pictures))] or None,
    })
    tmp = out.with_name(f"{out.stem}.part.mp4")
    enc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "mjpeg", "-i", "-",
        # the screenshots are full-range JPEG; say so, or players show washed-out colour
        "-vf", "scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-g", str(FPS * 2),
        "-threads", str(get_settings().media_threads), "-video_track_timescale", "30000", str(tmp),
        stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        for i in range(job.frames_n):
            check_cancelled()
            await page.evaluate("u => render(u)", i / FPS)
            enc.stdin.write(await page.screenshot(type="jpeg", quality=94))
            await enc.stdin.drain()
            on_frame()
        _, err = await enc.communicate()
    except (BrokenPipeError, ConnectionResetError) as e:
        raise FFmpegError((await enc.stderr.read()).decode(errors="replace")[-300:] or "ffmpeg stopped") from e
    finally:
        if enc.returncode is None:
            enc.kill()
            await enc.wait()
    if enc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise FFmpegError(err.decode(errors="replace").strip()[-300:] or "ffmpeg failed")
    tmp.replace(out)


async def _draw_all(jobs: list[SceneJob], clips: Path, on_progress: Callable[[float], None]) -> None:
    from playwright.async_api import async_playwright

    total, done = sum(j.frames_n for j in jobs), 0
    todo = sorted(jobs, key=lambda j: -j.frames_n)  # longest first keeps the pages evenly busy

    def tick() -> None:
        nonlocal done
        done += 1
        if done % 15 == 0:
            on_progress(done / total)

    async with async_playwright() as pw:
        browser = await _launch(pw)
        try:
            async def run_page() -> None:
                current: dict[str, SceneJob | None] = {"job": None}
                ctx = await browser.new_context(viewport={"width": 1920, "height": 1080})
                await ctx.route("**/*", _serve(current))
                page = await ctx.new_page()
                await page.goto(ORIGIN + "/")
                while todo:
                    current["job"] = job = todo.pop(0)
                    out = clips / job.clip_name()
                    if not out.exists():  # two identical scenes share one clip
                        await _draw(page, job, out, tick)

            pages = max(1, min(get_settings().studio_render_pages, len(jobs)))
            async with asyncio.TaskGroup() as tg:  # one failure stops the others
                for _ in range(pages):
                    tg.create_task(run_page())
        finally:
            await browser.close()


def draw_scenes(jobs: list[SceneJob], clips: Path, on_progress: Callable[[float], None]) -> tuple[list[Path], int]:
    """Every scene's clip, in order, and how many had to be drawn."""
    clips.mkdir(parents=True, exist_ok=True)
    missing = {j.clip_name(): j for j in jobs if not (clips / j.clip_name()).exists()}
    if missing:
        try:
            asyncio.run(_draw_all(list(missing.values()), clips, on_progress))
        except BaseExceptionGroup as eg:  # TaskGroup wraps; callers want the cause
            raise eg.exceptions[0] from None
    return [clips / j.clip_name() for j in jobs], len(missing)


def join_clips(clips: list[Path], out: Path) -> None:
    """Concatenate without re-encoding (all clips share one encoder setup)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    listing = out.with_suffix(".txt")
    listing.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    tmp = out.with_name(f"{out.stem}.part.mp4")
    proc = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                           "-c", "copy", "-movflags", "+faststart", str(tmp)], capture_output=True, text=True)
    listing.unlink(missing_ok=True)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise FFmpegError((proc.stderr.strip().splitlines() or ["ffmpeg failed"])[-1])
    tmp.replace(out)
