"use client";

import { useEffect, useRef } from "react";
import { mediaUrl, sceneOverrun, type EditSegment, type EditSpec, type PreviewTimeline } from "@/lib/api";
import type { Frame } from "@/lib/media";
import { Menu } from "./Menu";
import { mmssPad, sceneRange, sceneThumb, sceneTitle } from "./scene";

/** The Scenes tab: one card per scene with its thumbnail, name and place in the
 *  video. Clicking a card selects it (the inspector on the right edits it) and
 *  jumps the preview there; ⋮ holds the per-scene actions that used to appear
 *  only on hover in the Script tab. */
export function SceneList({
  spec,
  frames,
  timeline,
  selIdx,
  playingIdx,
  totalSec,
  onSelect,
  onAdd,
  onEditScript,
  onDuplicate,
  onSkip,
  onMerge,
  onDelete,
}: {
  spec: EditSpec;
  frames: Frame[];
  timeline: PreviewTimeline | null;
  selIdx: number;
  playingIdx: number;
  totalSec: number;
  onSelect: (i: number) => void;
  onAdd: () => void;
  onEditScript: (i: number) => void;
  onDuplicate: (i: number) => void;
  onSkip: (i: number) => void;
  onMerge: (i: number) => void; // merge scene i into the one before it
  onDelete: (i: number) => void;
}) {
  const selRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    selRef.current?.scrollIntoView({ block: "nearest" });
  }, [selIdx]);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center justify-between px-4 py-2.5 text-xs text-[var(--text-2)]">
        <span>
          {spec.segments.length} scene{spec.segments.length === 1 ? "" : "s"} · {mmssPad(totalSec)} total
        </span>
        <button
          onClick={onAdd}
          title="Add a scene"
          aria-label="Add a scene"
          className="flex h-7 w-7 items-center justify-center rounded-lg border border-[var(--border)] text-base leading-none text-[var(--text-2)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
        >
          +
        </button>
      </div>
      <div className="min-h-0 flex-1 space-y-1.5 overflow-y-auto px-3 pb-4">
        {spec.segments.map((seg, i) => (
          <SceneCard
            key={seg.step_id}
            refEl={i === selIdx ? selRef : undefined}
            seg={seg}
            i={i}
            spec={spec}
            thumb={sceneThumb(frames, seg) ?? (seg.screenshot ? mediaUrl(seg.screenshot) : null)}
            timeline={timeline}
            selected={i === selIdx}
            live={i === playingIdx}
            onSelect={() => onSelect(i)}
            onEditScript={() => onEditScript(i)}
            onDuplicate={() => onDuplicate(i)}
            onSkip={() => onSkip(i)}
            onMerge={i > 0 ? () => onMerge(i) : undefined}
            onDelete={() => onDelete(i)}
          />
        ))}
        {!spec.segments.length && (
          <p className="px-2 py-8 text-center text-sm text-[var(--text-3)]">No scenes yet — add one with +.</p>
        )}
      </div>
    </div>
  );
}

function SceneCard({
  refEl,
  seg,
  i,
  spec,
  thumb,
  timeline,
  selected,
  live,
  onSelect,
  onEditScript,
  onDuplicate,
  onSkip,
  onMerge,
  onDelete,
}: {
  refEl?: React.RefObject<HTMLDivElement>;
  seg: EditSegment;
  i: number;
  spec: EditSpec;
  thumb: string | null;
  timeline: PreviewTimeline | null;
  selected: boolean;
  live: boolean;
  onSelect: () => void;
  onEditScript: () => void;
  onDuplicate: () => void;
  onSkip: () => void;
  onMerge?: () => void;
  onDelete: () => void;
}) {
  const r = sceneRange(seg, timeline);
  const over = sceneOverrun(seg, spec);
  return (
    <div
      ref={refEl}
      role="button"
      tabIndex={0}
      onClick={onSelect}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onSelect();
        }
      }}
      className={`group flex cursor-pointer items-center gap-3 rounded-xl border p-2 outline-none transition-colors focus-visible:ring-2 focus-visible:ring-[var(--brand)] ${selected
        ? "border-[var(--brand)] bg-[var(--brand-soft)]"
        : "border-transparent hover:bg-[var(--hover)]"
        } ${seg.skipped ? "opacity-55" : ""}`}
    >
      <div className="relative h-[54px] w-[96px] shrink-0 overflow-hidden rounded-lg border border-[var(--border)] bg-black">
        {thumb ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={thumb} alt="" className="h-full w-full object-cover" />
        ) : (
          <div className="flex h-full w-full items-center justify-center text-[10px] text-white/50">{i + 1}</div>
        )}
        {live && <span className="absolute left-1 top-1 h-2 w-2 rounded-full bg-[var(--brand)] ring-2 ring-black/40" />}
        {seg.skipped && (
          <span className="absolute inset-x-0 bottom-0 bg-black/60 text-center text-[9px] text-white">skipped</span>
        )}
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1.5">
          <span className="truncate text-[13px] font-medium text-[var(--text)]">
            {i + 1}. {sceneTitle(seg, i)}
          </span>
          {over && (
            <span
              className="shrink-0 cursor-help text-xs text-red-500"
              title={`Script too long: ${over.words} words, but the footage carries about ${over.budget} — the last frame freezes while the voice finishes.`}
            >
              ⚠
            </span>
          )}
        </div>
        <div
          className="mt-0.5 font-mono text-[11px] text-[var(--text-3)]"
          title={r.onOutput ? "Place in the finished video" : "Place in the recording (the voice timing isn't built yet)"}
        >
          {mmssPad(r.start)} – {mmssPad(r.end)} ({mmssPad(r.end - r.start)})
        </div>
        {seg.dirty && <span className="mt-1 inline-block text-[10px] font-medium text-amber-600">edited</span>}
      </div>
      <Menu
        align="right"
        title="Scene actions"
        className="flex h-7 w-7 items-center justify-center rounded-lg text-[var(--text-3)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
        trigger={<span className="text-lg leading-none">⋮</span>}
        items={[
          { label: "Edit narration", icon: "✏", onClick: onEditScript },
          { label: "Duplicate", icon: "⧉", onClick: onDuplicate },
          {
            label: seg.skipped ? "Include again" : "Skip scene",
            hint: seg.skipped ? undefined : "Kept on the timeline, left out of the video",
            icon: "⤼",
            onClick: onSkip,
          },
          { label: "Merge into previous", icon: "⤒", onClick: () => onMerge?.(), disabled: !onMerge },
          "divider",
          { label: "Delete scene", icon: "🗑", onClick: onDelete, danger: true },
        ]}
      />
    </div>
  );
}
