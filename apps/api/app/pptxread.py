"""Read the words and pictures out of a .pptx, with nothing but the standard library.

A .pptx is a zip of XML, and AI Video only needs each slide's title, body text,
speaker notes and embedded photos, so a dependency (and its lxml build) isn't
worth it. Shapes, charts and SmartArt are not rendered: their text is read, their
drawing is not.

The file is user-supplied, so every read is bounded: the number of slides and
pictures, the size of any one part *as it is decompressed* (the size in a zip's
directory is whatever the author wrote there), and any XML carrying a DTD is
refused (entity-expansion bombs; PowerPoint never writes one).
"""

from __future__ import annotations

import posixpath
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO
from xml.etree import ElementTree as ET

MAX_SLIDES = 60
MAX_IMAGES = 40
MAX_XML_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MIN_IMAGE_BYTES = 6 * 1024  # smaller is a bullet or an icon, not a picture

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class BadPptx(ValueError):
    """Not a readable PowerPoint file. The message is safe to show the user."""


@dataclass
class Slide:
    n: int
    title: str = ""
    lines: list[str] = field(default_factory=list)
    notes: str = ""
    images: list[bytes] = field(default_factory=list)


def image_ext(data: bytes) -> str | None:
    """The type of a picture by its first bytes (never by its name): the only
    formats AI Video shows. SVG is left out on purpose — it can carry script."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _read(z: zipfile.ZipFile, name: str, limit: int) -> bytes | None:
    try:
        with z.open(name) as f:
            data = f.read(limit + 1)
    except KeyError:
        return None
    return None if len(data) > limit else data


def _xml(z: zipfile.ZipFile, name: str) -> ET.Element | None:
    data = _read(z, name, MAX_XML_BYTES)
    if data is None:
        return None
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise BadPptx("This presentation contains unsupported XML.")
    return ET.fromstring(data)


def _rels(z: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    """Relationship id -> (type suffix, resolved part name), internal ones only."""
    folder, name = posixpath.split(part)
    root = _xml(z, f"{folder}/_rels/{name}.rels")
    out: dict[str, tuple[str, str]] = {}
    for rel in root.iter(f"{_REL}Relationship") if root is not None else ():
        if rel.get("TargetMode") == "External":
            continue
        target = rel.get("Target", "")
        path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(f"{folder}/{target}")
        out[rel.get("Id", "")] = (rel.get("Type", "").rsplit("/", 1)[-1], path)
    return out


def _paragraphs(el: ET.Element) -> list[str]:
    out = []
    for p in el.iter(f"{_A}p"):
        text = " ".join("".join(t.text or "" for t in p.iter(f"{_A}t")).split())
        if text:
            out.append(text)
    return out


def read_pptx(src: Path | IO[bytes]) -> list[Slide]:
    try:
        with zipfile.ZipFile(src) as z:
            return _slides(z)
    except BadPptx:
        raise
    except (zipfile.BadZipFile, ET.ParseError, NotImplementedError, RuntimeError, OSError, EOFError) as e:
        raise BadPptx("This file could not be read as a PowerPoint (.pptx) presentation.") from e


def _slides(z: zipfile.ZipFile) -> list[Slide]:
    main = "ppt/presentation.xml"
    pres = _xml(z, main)
    if pres is None:
        raise BadPptx("This file is not a PowerPoint (.pptx) presentation.")
    rels = _rels(z, main)
    slides: list[Slide] = []
    seen: set[str] = set()  # a logo on every slide is one picture
    for sid in list(pres.iter(f"{_P}sldId"))[:MAX_SLIDES]:
        part = rels.get(sid.get(f"{_R}id", ""), ("", ""))[1]
        root = _xml(z, part) if part else None
        if root is None or root.get("show") == "0":  # hidden slide
            continue
        s = Slide(n=len(slides) + 1)
        for sp in root.iter(f"{_P}sp"):
            ph = sp.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
            kind = ph.get("type", "") if ph is not None else ""
            if kind in ("sldNum", "ftr", "dt"):
                continue
            lines = _paragraphs(sp)
            if kind in ("title", "ctrTitle") and not s.title:
                s.title = " ".join(lines)
            else:
                s.lines += lines
        for frame in root.iter(f"{_P}graphicFrame"):  # table cells
            s.lines += _paragraphs(frame)
        if not s.title and s.lines:
            s.title = s.lines.pop(0)
        for kind, target in _rels(z, part).values():
            if kind == "notesSlide":
                notes = _xml(z, target)
                for sp in notes.iter(f"{_P}sp") if notes is not None else ():
                    ph = sp.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
                    if ph is not None and ph.get("type") == "body":
                        s.notes = " ".join(_paragraphs(sp))
            elif kind == "image" and target not in seen and len(seen) < MAX_IMAGES:
                data = _read(z, target, MAX_IMAGE_BYTES)
                if data and len(data) >= MIN_IMAGE_BYTES and image_ext(data):
                    seen.add(target)
                    s.images.append(data)
        slides.append(s)
    return slides
