"""Title card templates (Media tab): where each piece of a designed title card goes.

Pure: the render draws this layout with ffmpeg, and the editor's Media tab draws a
port of it (apps/web/lib/titleCard.ts) as its small preview, so the two agree.
Change both together.

A card with no `template` is the original plain card, drawn by
render._render_titlecard exactly as before (brand intro/outro cards are those), so
saved videos neither change nor re-render.

Every size is in u = 1% of the frame's width, so a card looks the same at 720p and
4K. Text is wrapped here, one drawtext per line: a multi-line drawtext can't centre
its lines, and the editor has to break the lines in the same places anyway.
"""

from __future__ import annotations

import re
import textwrap
from typing import Any

TEMPLATES = ("classic", "split", "bold")

PRIMARY = "1E8F8E"  # the product's default teal / navy when no brand is applied
ACCENT = "16283C"
NAVY = "16283C"
LIGHT_BG = "F7F8F6"
GREY = "4B5D6C"
LINE = 1.2  # line height, x font size

# average glyph width / font size for DejaVu Sans, used to wrap by characters;
# a little generous so a line never runs past its box
_GLYPH = {"regular": 0.56, "bold": 0.63, "caps": 0.74}


def template_of(item: dict[str, Any]) -> str | None:
    t = item.get("template")
    return t if t in TEMPLATES else None


def _hex6(color: Any, default: str) -> str:
    c = str(color or "").lstrip("#")
    return c.upper() if re.fullmatch(r"[0-9a-fA-F]{6}", c) else default


def luminance(hex6: str) -> float:
    r, g, b = (int(hex6[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def dark_ink(color: str) -> str:
    """The brand colour for text on a light card, or navy when it's too pale to read."""
    return color if luminance(color) < 0.45 else NAVY


def ink_on(bg: str) -> str:
    """White or navy text, whichever reads on `bg`."""
    return "FFFFFF" if luminance(bg) < 0.6 else NAVY


def wrap(text: str, size: float, avail_w: float, style: str, max_lines: int) -> list[str]:
    """Break `text` into lines that fit `avail_w`, at most `max_lines` (the last one
    ends in … when cut)."""
    text = " ".join(str(text or "").split())
    if style == "caps":
        text = text.upper()
    chars = max(4, int(avail_w / (size * _GLYPH[style])))
    lines = textwrap.wrap(text, chars) if text else []
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        lines[-1] = (last if len(last) < chars else last[: chars - 1]).rstrip() + "…"
    return lines


def _block(lines: list[str], size: float) -> float:
    return len(lines) * size * LINE


def layout(item: dict[str, Any], dims: tuple[int, int], brand: dict[str, Any] | None,
           has_logo: bool, logo_ratio: float | None = None) -> dict[str, Any]:
    """The card as plain shapes, in pixels of `dims`:
    bg     {"c0", "c1"} gradient corner to corner, or {"color"}
    rects  [{x, y, w, h, color, alpha?}]  (alpha only when below 1)
    texts  [{text, x, y, size, color, alpha, bold, align}]  y = top of the line box;
           x = left edge ("left") or centre ("center")
    logo   {x, y, h, anchor} or None; anchor says which point of the logo x is
           ("left" | "center" | "right")
    """
    w, h = dims
    u = w / 100
    b = brand or {}
    primary = _hex6(b.get("primary_color"), PRIMARY)
    accent = _hex6(b.get("accent_color"), ACCENT)
    heading = str(item.get("title") or "")
    subtitle = str(item.get("subtitle") or "")
    label = str(item.get("label") or "")
    t = template_of(item) or "classic"
    # the card's own background colour (the Media tab's picker); unset = the design's
    picked = _hex6(item.get("bg_color"), "") or None
    rects: list[dict[str, Any]] = []
    texts: list[dict[str, Any]] = []
    logo: dict[str, Any] | None = None

    def plate(x: float, y: float, lh: float, anchor: str) -> None:
        """A light plate behind the logo: most logos are dark ink made for white
        paper and vanish on a dark card (the Tarento wordmark did)."""
        if not logo_ratio:
            return
        pad = 1.2 * u
        lw = lh * logo_ratio
        left = {"left": x, "center": x - lw / 2, "right": x - lw}[anchor]
        rects.append({"x": max(0, round(left - pad)), "y": max(0, round(y - pad)),
                      "w": round(lw + 2 * pad), "h": round(lh + 2 * pad),
                      "color": "FFFFFF", "alpha": 0.92})

    def light_inks(bg_hex: str) -> tuple[str, str]:
        """(heading, subtitle) colours for a light design on `bg_hex`."""
        if luminance(bg_hex) >= 0.6:
            return dark_ink(accent), GREY
        return "FFFFFF", "D5DEE5"

    def put(lines: list[str], x: float, y: float, size: float, color: str, *, bold: bool,
            align: str, alpha: float = 1.0) -> float:
        for i, line in enumerate(lines):
            texts.append({"text": line, "x": round(x), "y": round(y + i * size * LINE),
                          "size": round(size), "color": color, "alpha": alpha,
                          "bold": bold, "align": align})
        return y + _block(lines, size)

    if t == "classic":
        bg: dict[str, Any] = {"color": picked} if picked else {"c0": primary, "c1": accent}
        ink = _hex6(b.get("text_color"), "FFFFFF")
        if picked and abs(luminance(ink) - luminance(picked)) < 0.4:
            ink = ink_on(picked)  # the brand text colour doesn't read on the picked one
        hs, ss, lh = 5.6 * u, 2.6 * u, 5.5 * u
        hl = wrap(heading, hs, 0.84 * w, "bold", 3)
        sl = wrap(subtitle, ss, 0.84 * w, "regular", 2)
        parts = [_block(hl, hs)]
        if sl:
            parts += [1.6 * u, _block(sl, ss)]
        if has_logo:
            parts += [3 * u, lh]
        y = (h - sum(parts)) / 2
        y = put(hl, w / 2, y, hs, ink, bold=True, align="center")
        if sl:
            y = put(sl, w / 2, y + 1.6 * u, ss, ink, bold=False, align="center", alpha=0.85)
        if has_logo:
            ly = y + 3 * u
            logo = {"x": round(w / 2), "y": round(ly), "h": round(lh), "anchor": "center"}
            if not picked or luminance(picked) < 0.6:
                plate(w / 2, ly, lh, "center")

    elif t == "split":
        side = picked or LIGHT_BG
        bg = {"color": side}
        head_ink, sub_ink = light_inks(side)
        block = _hex6(item.get("block_color"), "") or primary  # the left block's own colour
        pw = round(0.38 * w)
        rects.append({"x": 0, "y": 0, "w": pw, "h": h, "color": block})
        if label:
            ls = 7 * u
            ll = wrap(label, ls, pw - 8 * u, "bold", 2)
            put(ll, 4 * u, (h - _block(ll, ls)) / 2, ls, ink_on(block), bold=True, align="left")
        x0 = pw + 5 * u
        avail = w - x0 - 5 * u
        hs, ss = 5 * u, 2.3 * u
        hl = wrap(heading, hs, avail, "bold", 3)
        sl = wrap(subtitle, ss, avail, "regular", 2)
        bar_h, bar_gap = 0.8 * u, 2 * u
        total = bar_h + bar_gap + _block(hl, hs) + ((1.4 * u + _block(sl, ss)) if sl else 0)
        y = (h - total) / 2
        rects.append({"x": round(x0), "y": round(y), "w": round(8 * u), "h": max(2, round(bar_h)),
                      "color": block})
        y = put(hl, x0, y + bar_h + bar_gap, hs, head_ink, bold=True, align="left")
        if sl:
            put(sl, x0, y + 1.4 * u, ss, sub_ink, bold=False, align="left")
        if has_logo:
            lh = 4.5 * u
            logo = {"x": round(w - 4 * u), "y": round(h - 4 * u - lh), "h": round(lh), "anchor": "right"}
            if luminance(side) < 0.6:
                plate(w - 4 * u, h - 4 * u - lh, lh, "right")

    else:  # bold
        side = picked or LIGHT_BG
        bg = {"color": side}
        head_ink, sub_ink = light_inks(side)
        m, foot = 7 * u, 5 * u
        rects.append({"x": round(m), "y": round(m), "w": round(10 * u), "h": max(2, round(u)),
                      "color": primary})
        ss, lh = 2.3 * u, 4.5 * u
        sl = wrap(subtitle, ss, (w - 2 * m) * (0.6 if has_logo else 1), "regular", 2)
        foot_h = max(_block(sl, ss), lh if has_logo else 0)
        foot_top = h - foot - foot_h
        if sl:
            put(sl, m, h - foot - _block(sl, ss), ss, sub_ink, bold=False, align="left")
        if has_logo:
            logo = {"x": round(w - m), "y": round(h - foot - lh), "h": round(lh), "anchor": "right"}
            if luminance(side) < 0.6:
                plate(w - m, h - foot - lh, lh, "right")
        hs = 8.4 * u
        hl = wrap(heading, hs, w - 2 * m, "caps", 3)
        top, bottom = m + u + 2 * u, foot_top - 2 * u
        y = max(top, top + (bottom - top - _block(hl, hs)) / 2)
        put(hl, m, y, hs, head_ink, bold=True, align="left")

    return {"bg": bg, "rects": rects, "texts": texts, "logo": logo}
