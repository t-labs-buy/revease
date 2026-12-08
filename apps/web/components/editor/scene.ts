import type { EditSegment, PreviewTimeline } from "@/lib/api";
import type { Frame } from "@/lib/media";

/** "00:14" — minutes:seconds, zero-padded, for scene ranges. */
export const mmssPad = (sec: number) => {
  const s = Math.max(0, Math.round(sec));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
};

/** A scene's display name: the step it was cut from (e.g. "Map Coverage"), else "Scene N". */
export function sceneTitle(seg: EditSegment, i: number): string {
  const t = (seg.target || "").trim();
  return t && t !== "Added line" ? t : `Scene ${i + 1}`;
}

/** The filmstrip frame nearest a scene's first source moment — its thumbnail. */
export function sceneThumb(frames: Frame[], seg: EditSegment): string | null {
  if (!frames.length) return null;
  const at = seg.source_start_ms + Math.min(400, (seg.source_end_ms - seg.source_start_ms) / 2);
  let best = frames[0];
  for (const f of frames) if (Math.abs(f.t - at) < Math.abs(best.t - at)) best = f;
  return best.url;
}

/** Where a scene sits in the FINISHED video (the AI voice's clock) when the
 *  voice timeline is built, else on the recording's own clock. */
export function sceneRange(
  seg: EditSegment,
  timeline: PreviewTimeline | null,
): { start: number; end: number; onOutput: boolean } {
  const t = timeline?.segments.find((s) => s.step_id === seg.step_id);
  if (t) return { start: t.out_start_ms / 1000, end: t.out_end_ms / 1000, onOutput: true };
  return { start: seg.source_start_ms / 1000, end: seg.source_end_ms / 1000, onOutput: false };
}
