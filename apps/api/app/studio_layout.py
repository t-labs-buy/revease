"""Free-form AI Video slides, for "make it look like this reference".

The fixed layouts can only be recoloured, so no reference ever looked matched. A
`layout` scene instead lists positioned blocks on the 1920x1080 frame, which the
model writes while looking at the user's picture. It is still only data: every
number is clamped, every colour is a hex or a theme token and every other value
comes from a fixed set, because it all ends up in the scene page's styles. Text is
escaped there.
"""

from __future__ import annotations

import re
from typing import Any

KINDS = ("panel", "text", "pill", "circle", "image", "icon", "line")
ICONS = ("check", "bolt", "arrow-up-right", "arrow-down-right", "lock", "pin", "play", "chart", "user", "bell",
         "menu", "star", "mail", "file", "shield", "clock")
ENTRANCES = ("rise", "fall", "left", "right", "pop", "fade", "wipe", "none")
TOKENS = ("ink", "mid", "acc", "cta", "white", "black")
MAX_BLOCKS = 28
_HEX = re.compile(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?")

SPEC = f"""layout {{"type":"layout","title":short name,"bg":[2-3 hex colours of the backdrop],"blocks":[8-20 blocks]}}
A slide composed freely on a 1920x1080 frame, to match the reference picture. Blocks are drawn in order
(later ones on top). Block = {{"k": {"|".join(KINDS)}, "x","y","w","h" in pixels, "fill": hex (8 digits for
see-through) or {"|".join(TOKENS)}, "color": text/icon colour, "r": corner radius, "glass": true for
frosted translucent panels, "border": true for a thin light edge, "text", "size": font px, "weight": 300-800,
"align": left|center|right, "valign": top|center|bottom, "icon": {"|".join(ICONS)}, "media": a MEDIA id to
show in an image block, "in": entrance {"|".join(ENTRANCES)}, "at": 0-0.8 when it enters, as a share of the scene}}.
Copy the reference's composition closely: the same grid, panel sizes and corner radii, nav bar, pill-highlighted
words (a pill block behind one word, with the headline as separate text blocks), round icon buttons, stat
cards, colours and type sizes. Fill it with THIS video's content, never the reference's words, brand or
numbers. Stagger "at" so panels build up in reading order. Keep 40px from the frame edges, never overlap two
text blocks, and make each text box tall and wide enough for its words. Vary the arrangement between slides
while keeping one visual system."""


def _num(v: Any, low: float, high: float, default: float) -> float:
    return round(min(high, max(low, float(v))), 3) if isinstance(v, (int, float)) and v == v else default


def _colour(v: Any) -> str | None:
    return v if isinstance(v, str) and (v in TOKENS or _HEX.fullmatch(v)) else None


def backdrop(v: Any) -> list[str]:
    return [c for c in v if isinstance(c, str) and _HEX.fullmatch(c)][:3] if isinstance(v, list) else []


def clean_blocks(raw: Any, media_ids: set[str]) -> list[dict[str, Any]]:
    out = []
    for b in (raw if isinstance(raw, list) else [])[:MAX_BLOCKS]:
        if not isinstance(b, dict) or b.get("k") not in KINDS:
            continue
        block: dict[str, Any] = {
            "k": b["k"],
            "x": _num(b.get("x"), -200, 1920, 0), "y": _num(b.get("y"), -200, 1080, 0),
            "w": _num(b.get("w"), 2, 2200, 200), "h": _num(b.get("h"), 2, 1300, 100),
            "r": _num(b.get("r"), 0, 600, 0), "at": _num(b.get("at"), 0, .8, 0),
            "in": b.get("in") if b.get("in") in ENTRANCES else "rise",
        }
        for key in ("fill", "color"):
            if _colour(b.get(key)):
                block[key] = b[key]
        for key in ("glass", "border"):
            if b.get(key) is True:
                block[key] = True
        text = " ".join(str(b.get("text") or "").split())[:160]
        if text:
            block.update(text=text, size=_num(b.get("size"), 12, 260, 36), weight=_num(b.get("weight"), 300, 800, 500),
                         align=b.get("align") if b.get("align") in ("left", "center", "right") else "left",
                         valign=b.get("valign") if b.get("valign") in ("top", "center", "bottom") else "center")
        if b.get("icon") in ICONS:
            block["icon"] = b["icon"]
        if str(b.get("media") or "") in media_ids:
            block["media"] = str(b["media"])
        out.append(block)
    return out
