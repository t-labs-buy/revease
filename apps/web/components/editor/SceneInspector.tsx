"use client";

import { useEffect, useState } from "react";
import {
  SCENE_HOLD_MAX_MS,
  SCENE_SPEED_MAX,
  SCENE_SPEED_MIN,
  sceneOverrun,
  sceneTiming,
  type EditSegment,
  type EditSpec,
  type PreviewTimeline,
} from "@/lib/api";
import { Spinner } from "@/components/ui";
import { Menu } from "./Menu";
import { mmssPad, sceneRange, sceneTitle } from "./scene";

/** "01:05.40" ⇄ ms. Accepts "65.4", "1:05.4" or "0:01:05.4". */
const fmtTime = (ms: number) => {
  const cs = Math.round(Math.max(0, ms) / 10);
  const m = Math.floor(cs / 6000);
  const s = Math.floor((cs % 6000) / 100);
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(cs % 100).padStart(2, "0")}`;
};
function parseTime(text: string): number | null {
  const parts = text.trim().split(":").map(Number);
  if (!parts.length || parts.some((n) => !Number.isFinite(n) || n < 0)) return null;
  const sec = parts.reduce((t, n) => t * 60 + n, 0);
  return Math.round(sec * 1000);
}

/** The Scene tab of the right-hand inspector: everything about the selected
 *  scene in one place — its exact in/out on the recording (typed, nudged or
 *  dragged on the timeline), its own speed, how long to hold its last frame,
 *  and the actions that used to hide behind hover icons. Speed and hold change
 *  only this scene's audio, so only this scene re-renders on export. */
export function SceneInspector({
  spec,
  idx,
  frameUrl,
  timeline,
  curMs,
  sourceMs,
  voiceStale,
  voiceLoading,
  rewriting,
  rewriteOptions,
  onPatch,
  onStart,
  onEnd,
  onSeek,
  onSplit,
  onSkip,
  onDuplicate,
  onMerge,
  onDelete,
  onEditScript,
  onRewrite,
  onRefreshVoice,
}: {
  spec: EditSpec;
  idx: number;
  frameUrl: string | null;
  timeline: PreviewTimeline | null;
  curMs: number;
  sourceMs: number; // length of the recording, the upper bound for End
  voiceStale: boolean;
  voiceLoading: boolean;
  rewriting: boolean;
  rewriteOptions: { label: string; instruction: string }[];
  onPatch: (patch: Partial<EditSegment>) => void;
  onStart: (ms: number) => void;
  onEnd: (ms: number) => void;
  onSeek: (ms: number) => void;
  onSplit: () => void;
  onSkip: () => void;
  onDuplicate: () => void;
  onMerge?: () => void;
  onDelete: () => void;
  onEditScript: () => void;
  onRewrite: (instruction: string) => void;
  onRefreshVoice: () => void;
}) {
  const seg = spec.segments[idx];
  if (!seg) {
    return (
      <p className="px-4 py-10 text-center text-sm text-[var(--text-3)]">
        Select a scene on the left or on the timeline to edit it here.
      </p>
    );
  }
  const r = sceneRange(seg, timeline);
  const { speed, holdMs } = sceneTiming(seg);
  const srcLen = seg.source_end_ms - seg.source_start_ms;
  const over = sceneOverrun(seg, spec);
  const narration = seg.words.filter((_, i) => !seg.removed.includes(i)).join(" ");
  const playheadInside = curMs > seg.source_start_ms + 150 && curMs < seg.source_end_ms - 150;
  const useOriginal = !!spec.voice.use_original;

  return (
    <div className="space-y-5 p-4">
      {/* header */}
      <div className="flex gap-3">
        <button
          onClick={() => onSeek(seg.source_start_ms)}
          title="Play from this scene"
          className="h-[62px] w-[110px] shrink-0 overflow-hidden rounded-lg border border-[var(--border)] bg-black"
        >
          {frameUrl && (
            // eslint-disable-next-line @next/next/no-img-element
            <img src={frameUrl} alt="" className="h-full w-full object-cover" />
          )}
        </button>
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold text-[var(--text)]">
            {idx + 1}. {sceneTitle(seg, idx)}
          </div>
          <div className="mt-0.5 font-mono text-xs text-[var(--text-2)]">
            {mmssPad(r.start)} – {mmssPad(r.end)} ({mmssPad(r.end - r.start)})
          </div>
          <div className="mt-1 flex flex-wrap gap-1">
            {seg.skipped && <span className="badge bg-[var(--hover)] text-[var(--text-2)]">skipped</span>}
            {seg.dirty && <span className="badge bg-amber-500/10 text-amber-600">edited</span>}
          </div>
        </div>
      </div>

      {/* in / out */}
      <section className="space-y-2">
        <Label>Footage</Label>
        <TimeRow
          label="Start time"
          ms={seg.source_start_ms}
          onChange={(ms) => onStart(Math.max(0, Math.min(ms, seg.source_end_ms - 300)))}
          onNudge={(d) => onStart(Math.max(0, Math.min(seg.source_start_ms + d, seg.source_end_ms - 300)))}
          onSetHere={() => onStart(Math.max(0, Math.min(curMs, seg.source_end_ms - 300)))}
        />
        <TimeRow
          label="End time"
          ms={seg.source_end_ms}
          onChange={(ms) => onEnd(Math.min(sourceMs || Infinity, Math.max(ms, seg.source_start_ms + 300)))}
          onNudge={(d) => onEnd(Math.min(sourceMs || Infinity, Math.max(seg.source_end_ms + d, seg.source_start_ms + 300)))}
          onSetHere={() => onEnd(Math.min(sourceMs || Infinity, Math.max(curMs, seg.source_start_ms + 300)))}
        />
        <Row label="Duration">
          <span className="font-mono text-sm text-[var(--text)]">{fmtTime(srcLen)}</span>
          {r.onOutput && (
            <span className="ml-2 text-[11px] text-[var(--text-3)]" title="Length in the finished video, with the voice">
              → {(Math.round((r.end - r.start) * 10) / 10).toFixed(1)}s in video
            </span>
          )}
        </Row>
      </section>

      {/* timing */}
      <section className="space-y-3">
        <Label>Timing</Label>
        <div>
          <div className="mb-1 flex items-center justify-between">
            <span className="text-sm text-[var(--text-2)]">Speed</span>
            <span className="flex items-center gap-2">
              {speed !== 1 && (
                <button onClick={() => onPatch({ speed: undefined })} className="text-[11px] text-[var(--brand)] hover:underline">
                  Reset
                </button>
              )}
              <span className="w-12 rounded-md border border-[var(--border)] px-1.5 py-0.5 text-center font-mono text-xs">
                {speed.toFixed(2)}×
              </span>
            </span>
          </div>
          <input
            type="range"
            min={SCENE_SPEED_MIN}
            max={SCENE_SPEED_MAX}
            step={0.05}
            value={speed}
            onChange={(e) => {
              const v = Number(e.target.value);
              onPatch({ speed: Math.abs(v - 1) < 0.001 ? undefined : v });
            }}
            className="w-full accent-[var(--brand)]"
            aria-label="Scene speed"
          />
          <p className="mt-0.5 text-[11px] text-[var(--text-3)]">
            {useOriginal ? "Plays this scene's footage faster or slower." : "Speeds up or slows down this scene's voice; the footage follows it."}
          </p>
        </div>

        <div>
          <div className="flex items-center justify-between">
            <span className="text-sm text-[var(--text-2)]" title="Keep the last frame on screen a little longer before the next scene">
              Hold at end
            </span>
            <Toggle
              on={holdMs > 0}
              onChange={(on) => onPatch({ hold_ms: on ? 1000 : undefined })}
              label="Hold at end"
            />
          </div>
          {holdMs > 0 && (
            <div className="mt-1.5 flex items-center gap-2">
              <input
                type="range"
                min={250}
                max={SCENE_HOLD_MAX_MS}
                step={250}
                value={holdMs}
                onChange={(e) => onPatch({ hold_ms: Number(e.target.value) })}
                className="flex-1 accent-[var(--brand)]"
                aria-label="Hold length"
              />
              <span className="w-10 text-right font-mono text-xs">{(holdMs / 1000).toFixed(holdMs % 1000 ? 2 : 0)}s</span>
            </div>
          )}
          {holdMs > 0 && useOriginal && (
            <p className="mt-0.5 text-[11px] text-amber-600">Hold applies to AI-voice videos only.</p>
          )}
        </div>
        {voiceStale && !useOriginal && (
          <button onClick={onRefreshVoice} disabled={voiceLoading} className="btn btn-secondary btn-sm w-full">
            {voiceLoading ? (
              <>
                <Spinner /> Updating preview…
              </>
            ) : (
              "↻ Update preview timing"
            )}
          </button>
        )}
      </section>

      {/* narration */}
      <section className="space-y-2">
        <div className="flex items-center justify-between">
          <Label>Narration</Label>
          <button onClick={onEditScript} className="text-xs font-medium text-[var(--brand)] hover:underline">
            Edit
          </button>
        </div>
        <p
          onClick={onEditScript}
          className={`line-clamp-4 cursor-text rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2 text-[13px] leading-relaxed ${narration ? "text-[var(--text)]" : "italic text-[var(--text-3)]"}`}
        >
          {narration || "No narration — this scene plays silently."}
        </p>
        {over && (
          <p className="text-[11px] text-red-500">
            ⚠ {over.words} words, but the footage carries about {over.budget}. Shorten the line, lengthen the scene, or
            raise its speed.
          </p>
        )}
        <Menu
          className="btn btn-sm w-full justify-center border border-[var(--brand)]/40 bg-[var(--brand-soft)] text-[var(--brand)] hover:bg-[var(--brand)]/15"
          disabled={!narration.trim() || rewriting}
          title={narration.trim() ? "Rewrite this scene's line with AI" : "Write a line first"}
          trigger={
            <span className="flex items-center gap-2">
              {rewriting ? <Spinner /> : "✨"} AI Enhance <span className="text-xs">▾</span>
            </span>
          }
          items={rewriteOptions.map((o) => ({ label: o.label, onClick: () => onRewrite(o.instruction) }))}
        />
      </section>

      {/* actions */}
      <section className="space-y-2">
        <Label>Scene</Label>
        <div className="grid grid-cols-2 gap-1.5">
          <Act
            onClick={onSplit}
            disabled={!playheadInside}
            title={playheadInside ? "Cut this scene in two at the playhead (S)" : "Move the playhead inside this scene to split it"}
          >
            ✂ Split here
          </Act>
          <Act onClick={onSkip} title="Kept on the timeline but left out of the video">
            {seg.skipped ? "↩ Include" : "⤼ Skip"}
          </Act>
          <Act onClick={onDuplicate}>⧉ Duplicate</Act>
          <Act onClick={() => onMerge?.()} disabled={!onMerge} title="Join with the scene before">
            ⤒ Merge up
          </Act>
        </div>
        <button onClick={onDelete} className="btn btn-ghost btn-sm w-full text-red-500 hover:bg-red-500/10">
          🗑 Delete scene
        </button>
      </section>
    </div>
  );
}

function Label({ children }: { children: React.ReactNode }) {
  return <div className="text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--text-3)]">{children}</div>;
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <span className="text-sm text-[var(--text-2)]">{label}</span>
      <span className="flex items-center">{children}</span>
    </div>
  );
}

function TimeRow({
  label,
  ms,
  onChange,
  onNudge,
  onSetHere,
}: {
  label: string;
  ms: number;
  onChange: (ms: number) => void;
  onNudge: (deltaMs: number) => void;
  onSetHere: () => void;
}) {
  const [draft, setDraft] = useState(fmtTime(ms));
  const [focused, setFocused] = useState(false);
  useEffect(() => {
    if (!focused) setDraft(fmtTime(ms));
  }, [ms, focused]);
  const commit = () => {
    const v = parseTime(draft);
    if (v !== null && v !== ms) onChange(v);
    else setDraft(fmtTime(ms));
  };
  const nudge = "flex h-6 w-6 items-center justify-center rounded-md text-xs text-[var(--text-2)] hover:bg-[var(--hover)] hover:text-[var(--text)]";
  return (
    <Row label={label}>
      <button onClick={onSetHere} title="Set to the playhead" className={`${nudge} mr-0.5 w-auto px-1 text-[10px]`}>
        ⌖
      </button>
      <button onClick={() => onNudge(-100)} title="−0.1s" className={nudge}>
        −
      </button>
      <input
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onFocus={() => setFocused(true)}
        onBlur={() => {
          setFocused(false);
          commit();
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") (e.target as HTMLInputElement).blur();
          if (e.key === "Escape") {
            setDraft(fmtTime(ms));
            (e.target as HTMLInputElement).blur();
          }
        }}
        aria-label={label}
        className="w-[92px] rounded-md border border-[var(--border)] bg-[var(--input-bg,var(--card))] px-2 py-1 text-center font-mono text-xs text-[var(--text)] outline-none focus:border-[var(--brand)]"
      />
      <button onClick={() => onNudge(100)} title="+0.1s" className={nudge}>
        +
      </button>
    </Row>
  );
}

function Toggle({ on, onChange, label }: { on: boolean; onChange: (on: boolean) => void; label: string }) {
  return (
    <button
      role="switch"
      aria-checked={on}
      aria-label={label}
      onClick={() => onChange(!on)}
      className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${on ? "bg-[var(--brand)]" : "bg-[var(--border-strong)]"}`}
    >
      <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${on ? "left-[18px]" : "left-0.5"}`} />
    </button>
  );
}

function Act({
  children,
  onClick,
  disabled,
  title,
}: {
  children: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  title?: string;
}) {
  return (
    <button onClick={onClick} disabled={disabled} title={title} className="btn btn-secondary btn-sm justify-center disabled:opacity-40">
      {children}
    </button>
  );
}
