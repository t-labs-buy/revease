"""AI Video's look from a reference: a picture, or a YouTube link's stills.

Only the **colours** are taken (no layout, fonts or motion): they are measured here
with Pillow, so a reference costs no AI tokens. A YouTube video is never
downloaded; its public thumbnail and the three stills YouTube makes from it are
enough for a palette.

A palette's strings end up inside the scene page's CSS, so `clean_palette` lets
nothing but hex colours through.
"""

from __future__ import annotations

import colorsys
import io
import re
from typing import Any

import httpx
from PIL import Image

_HEX = re.compile(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?")
_COLOURS = ("ink", "mid", "acc", "cta", "ctaInk")
_YOUTUBE = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?(?:youtube\.com/(?:watch\?(?:[^\s#]*&)?v=|shorts/|embed/|live/)|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})[^\s<>\"'`]*", re.IGNORECASE)


def youtube_ids(text: str) -> list[str]:
    return list(dict.fromkeys(_YOUTUBE.findall(text or "")))


def without_youtube(text: str) -> str:
    return _YOUTUBE.sub(" ", text or "")


def clean_palette(raw: Any) -> dict[str, Any] | None:
    def ok(v: Any) -> bool:
        return isinstance(v, str) and _HEX.fullmatch(v) is not None

    if not isinstance(raw, dict) or not all(ok(raw.get(k)) for k in _COLOURS):
        return None
    if not all(isinstance(raw.get(k), list) and len(raw[k]) == 4 and all(map(ok, raw[k])) for k in ("d", "l")):
        return None
    return {k: raw[k] for k in (*_COLOURS, "d", "l")}


def _hex(h: float, light: float, sat: float) -> str:
    return "#" + "".join(f"{round(c * 255):02x}" for c in colorsys.hls_to_rgb(h, light, sat))


def _wide(img: Image.Image) -> Image.Image:
    """Cut the black bars YouTube adds above and below its 4:3 stills."""
    h = round(img.width * 9 / 16)
    return img.crop((0, (img.height - h) // 2, img.width, (img.height + h) // 2)) if h < img.height else img


def _accents(img: Image.Image) -> list[tuple[float, float, float]]:
    """Up to two (hue, lightness, saturation) that stand out. Found pixel by pixel:
    a brand's accents are often a few words on a dark frame, and averaging the
    picture into a handful of colours turns them grey."""
    bins: dict[int, list[tuple[float, float, float, float]]] = {}
    for count, rgb in img.getcolors(img.width * img.height):
        r, g, b = (v / 255 for v in rgb)
        chroma = max(r, g, b) - min(r, g, b)
        h, light, sat = colorsys.rgb_to_hls(r, g, b)
        if chroma > .14 and .2 < light < .92:  # pastel accents count too
            bins.setdefault(int(h * 18) % 18, []).append((count * chroma, h, light, sat))
    ranked = sorted(bins.values(), key=lambda v: -sum(x[0] for x in v))
    out: list[tuple[float, float, float]] = []
    for group in ranked:
        weight = sum(x[0] for x in group)
        if weight < .00025 * img.width * img.height:  # stray pixels, not a colour of the design
            break
        h, light, sat = (sum(x[0] * x[i] for x in group) / weight for i in (1, 2, 3))
        if all(min(abs(h - o[0]), 1 - abs(h - o[0])) > .12 for o in out):
            out.append((h, light, sat))
    return out[:2]


def palette_from_images(images: list[bytes], *, stills: bool = False) -> dict[str, Any] | None:
    """A theme in the pictures' colours, or None when none can be read."""
    # 480x270 each: shrunk further, thin coloured lettering blends into the background
    strip = Image.new("RGB", (480 * max(1, len(images)), 270))
    n = 0
    for data in images:
        try:
            img = Image.open(io.BytesIO(data))
            if img.width * img.height > 40_000_000:
                continue
            img = img.convert("RGB")
        except Exception:  # not a picture Pillow can read
            continue
        strip.paste((_wide(img) if stills else img).resize((480, 270)), (480 * n, 0))
        n += 1
    if not n:
        return None
    used = strip.crop((0, 0, 480 * n, 270))
    accents = _accents(used)
    if accents:
        h, light, sat = accents[0]
        # a pastel stays soft: at full saturation lavender turns into electric blue
        sat = .5 if light > .75 else min(.85, max(.45, sat))
    else:  # black-and-white reference
        h, light, sat = 0.0, .45, 0.0
    h2, sat2 = (accents[1][0], min(.85, max(.45, accents[1][2]))) if len(accents) > 1 else (h, sat)
    # the background's tint comes from the darkest colour that covers some area
    q = used.quantize(8)
    rgb = q.getpalette()
    darks = [colorsys.rgb_to_hls(*(v / 255 for v in rgb[3 * i: 3 * i + 3]))
             for count, i in q.getcolors() if count > .04 * used.width * used.height]
    hd, dl, ds = min(darks, key=lambda c: c[1], default=(h, .2, 0.0))
    # a charcoal reference stays charcoal instead of being tinted with the accent
    satd = 0.0 if ds * (1 - abs(2 * dl - 1)) < .05 else min(.6, ds)
    acc = _hex(h, min(.5, max(.36, light)), sat)  # white text must read on it
    mid, ink = _hex(h, .30, sat), _hex(hd, .16, satd)
    cta = _hex(h2, .62, sat2)
    return {
        "ink": ink, "mid": mid, "acc": acc, "cta": cta, "ctaInk": _hex(hd, .10, satd),
        "d": [_hex(hd, .12, satd), mid + "cc", acc + "99", _hex(h2, .35, sat2) + "77"],
        "l": [_hex(h, .97, sat * .5), _hex(h, .74, sat) + "cc", _hex(h2, .82, sat2) + "cc", _hex(h, .86, sat) + "88"],
    }


_PICTURE_WORDS = re.compile(r"screen ?shots?|images?|pictures?|photos?|attach\w*|reference|like (?:this|these|that)", re.I)


def mentions_picture(text: str) -> bool:
    return bool(_PICTURE_WORDS.search(without_youtube(text or "")))


def wants_design_of_picture(text: str) -> bool:
    """"Slides like the screenshot": its design is wanted, not the picture on screen."""
    return mentions_picture(text) and bool(re.search(r"\b(like|same|similar|style|theme|design|match)\b", text or "", re.I))


def design_intent(text: str) -> bool:
    """Whether the user asks for the reference's *design*, not only its colours:
    "slides like this image", "same layout and animation as this video". Adding a
    picture to the video ("add this screenshot to slide 3") is not that."""
    t = without_youtube(text or "").lower().strip()
    if re.match(r"(please |can you )?(add|insert|include|put)\b", t):
        return False
    ref = mentions_picture(text) or bool(youtube_ids(text))
    like = bool(re.search(r"\b(like|same|similar|match|as per)\b", t))
    if re.search(r"des[ig]{2}n|desing|layout|animation|template|format", t):
        return ref or like
    if re.search(r"theme|colou?r|palette", t):
        return False
    return like and (ref or "slide" in t)


def contact_sheet(images: list[bytes]) -> bytes:
    """The stills of a video side by side (2x2), so its design can be looked at."""
    sheet = Image.new("RGB", (960, 540))
    for i, data in enumerate(images[:4]):
        try:
            sheet.paste(_wide(Image.open(io.BytesIO(data)).convert("RGB")).resize((480, 270)),
                        (480 * (i % 2), 270 * (i // 2)))
        except Exception:
            continue
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=85)
    return out.getvalue()


def reference_pictures(media: list[dict[str, Any]], text: str, fetch: Any, limit: int = 3) -> list[bytes]:
    """The attached pictures a message talks about, newest last, as small JPEGs the
    model can look at. [] when the message doesn't mention one: pictures cost tokens."""
    if not (mentions_picture(text) or design_intent(text)):
        return []
    usable = [m for m in media if m.get("key") and not m.get("video_key") and m["kind"] in ("picture", "style")]
    # the colour/design references are what is being talked about; else any picture
    styles = [m for m in usable if m["kind"] == "style"]
    keys = list(dict.fromkeys(m["key"] for m in (styles if design_intent(text) and styles else usable)))
    if design_intent(text):
        limit = 1 if styles else limit  # the newest reference only: mixed designs match neither
    out = []
    for key in keys[-limit:]:
        path = fetch(key)
        try:
            img = Image.open(path).convert("RGB")
        except Exception:
            continue
        img.thumbnail((1024, 1024))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80)
        out.append(buf.getvalue())
    return out


def youtube_stills(video_id: str) -> list[bytes]:
    """The thumbnail and three stills of a public video ([] when there are none)."""
    out = []
    for name in ("hqdefault", "1", "2", "3"):
        try:  # fixed host, id limited by the pattern above
            r = httpx.get(f"https://img.youtube.com/vi/{video_id}/{name}.jpg", timeout=8)
        except httpx.HTTPError:
            continue
        if r.status_code == 200 and len(r.content) < 2_000_000:
            out.append(r.content)
    return out
