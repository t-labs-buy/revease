"""Transitions between clips: one choice for the whole video (`spec.transition`).

Applied in the final join only, as filters switched on around each cut, so:
- no scene clip changes (no re-render, the scene hashes are untouched);
- nothing overlaps or moves: the output clock, and so the narration, stay exactly
  as build_timeline made them. That is why there is no dissolve here — a dissolve
  overlaps two clips and would slide the voice against the picture.

Each cut gets a window of HALF_MS on each side: the outgoing clip fades/blurs out
in its last HALF_MS, the incoming one back in over its first HALF_MS. A short clip
shrinks its windows to half its length, so two cuts never overlap.

Pure (no I/O); the editor's preview ports cut_windows to lib/transitions.ts.
"""

from __future__ import annotations

from typing import Any

KINDS = ("fade", "blur")
HALF_MS = 400  # 0.8 s per cut: at 0.5 s it read as a flicker, not a transition
_N = 6
# share of the full blur in each sixth of a window, eased (smoothstep) so it starts
# and lands softly; six steps of ~2 frames each read as one smooth blur
BLUR_STEPS = tuple(round(x * x * (3 - 2 * x), 3) for x in ((k + 1) / _N for k in range(_N)))
BLUR_SIGMA_1080 = 22.0  # full blur strength on a 1080 p frame


def transition_of(spec: dict[str, Any]) -> str | None:
    t = spec.get("transition")
    return t if t in KINDS else None


def cut_windows(slot_ms: list[int], half_ms: int = HALF_MS) -> list[tuple[int, int]]:
    """(cut time, half-window) in ms for every cut between consecutive clips.
    Zero-length windows (a clip under 2 ms) are dropped."""
    out: list[tuple[int, int]] = []
    t = 0
    for i in range(len(slot_ms) - 1):
        t += slot_ms[i]
        d = min(half_ms, slot_ms[i] // 2, slot_ms[i + 1] // 2)
        if d > 0:
            out.append((t, d))
    return out


def _s(ms: float) -> str:
    return f"{ms / 1000:.3f}"


def transition_chain(kind: str | None, slot_ms: list[int], height: int) -> str:
    """A comma-joined ffmpeg video filter chain doing `kind` at every cut, or ""
    for none. Every filter is limited to its window with `enable`, so frames
    outside the windows pass through untouched."""
    if kind not in KINDS:
        return ""
    steps: list[str] = []
    for t, d in cut_windows(slot_ms):
        a, b = t - d, t + d
        if kind == "fade":
            steps.append(f"fade=t=out:st={_s(a)}:d={_s(d)}:enable='between(t,{_s(a)},{_s(t)})'")
            steps.append(f"fade=t=in:st={_s(t)}:d={_s(d)}:enable='between(t,{_s(t)},{_s(b)})'")
        else:
            # gblur's strength can't follow time, so step it: weaker to stronger up to
            # the cut, and back down after
            full = BLUR_SIGMA_1080 * height / 1080
            n = len(BLUR_STEPS)
            for k, share in enumerate(BLUR_STEPS):
                s0, s1 = a + d * k / n, a + d * (k + 1) / n  # rising, before the cut
                steps.append(f"gblur=sigma={full * share:.1f}:enable='between(t,{_s(s0)},{_s(s1)})'")
            for k, share in enumerate(reversed(BLUR_STEPS)):
                s0, s1 = t + d * k / n, t + d * (k + 1) / n  # falling, after it
                steps.append(f"gblur=sigma={full * share:.1f}:enable='between(t,{_s(s0)},{_s(s1)})'")
    return ",".join(steps)
