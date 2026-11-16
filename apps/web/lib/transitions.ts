/**
 * Transitions between clips — the editor preview's port of
 * apps/workers/worker/pipeline/transitions.py (cut_windows). Change both together.
 */

export const TRANSITIONS = ["fade", "blur"] as const;
export type Transition = (typeof TRANSITIONS)[number];
export const HALF_MS = 400;
export const BLUR_SIGMA_1080 = 22;

/** [cut time, half-window] in ms for every cut between consecutive clips. */
export function cutWindows(slotMs: number[], halfMs = HALF_MS): [number, number][] {
  const out: [number, number][] = [];
  let t = 0;
  for (let i = 0; i < slotMs.length - 1; i++) {
    t += slotMs[i];
    const d = Math.min(halfMs, Math.floor(slotMs[i] / 2), Math.floor(slotMs[i + 1] / 2));
    if (d > 0) out.push([t, d]);
  }
  return out;
}

/** How strong the transition is at `tMs`: 0 away from cuts, 1 exactly on one. */
export function transitionLevel(windows: [number, number][], tMs: number): number {
  let level = 0;
  for (const [t, d] of windows) {
    const dist = Math.abs(tMs - t);
    if (dist < d) level = Math.max(level, 1 - dist / d);
  }
  return level;
}
