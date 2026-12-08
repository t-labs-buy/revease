"use client";

import { hasStudio } from "@/lib/studio";
import { use, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  activeCrop,
  activeTimelineZoom,
  cropActive,
  cropList,
  type ZoomRegion,
  downloadMedia,
  estimateOutputMs,
  fetchPreviewTimeline,
  getRender,
  getSessionDetail,
  getSessionStatus,
  setSessionScript,
  getTranscript,
  getVideo,
  pauseSeconds,
  pauseToken,
  sceneOverrun,
  scriptFit,
  mediaUrl,
  patchVideo,
  generateScript,
  type ScriptMode,
  pollVoiceTrack,
  renderVideo,
  cancelRender,
  renameProject,
  rewriteLines,
  sceneWordBudget,
  startVoiceTrack,
  suggestZooms,
  uploadMedia,
  type CropRegion,
  type EditElement,
  type EditSegment,
  type EditSpec,
  EXPORT_ASPECTS,
  EXPORT_RESOLUTIONS,
  type ExportAspect,
  type ExportResolution,
  type PreviewTimeline,
  type PreviewTimelineSegment,
  type RenderJob,
  type TranscriptWord,
} from "@/lib/api";
import {
  mergeWithNext,
  packSegments,
  packedToSource,
  proportionalWordIndex,
  sourceToPacked,
  splitAt,
  wordSourceMs,
  type PackedItem,
} from "@/lib/segments";
import { ProgressBar } from "@/components/ProgressBar";
import { Spinner } from "@/components/ui";
import { IconChevronLeft, IconChevronRight } from "@/components/icons";
import { VoicePanel } from "@/components/VoicePanel";
import { ProjectAccess } from "@/components/ProjectAccess";
import { ShareButton } from "@/components/ShareButton";
import { PreviewOverlay } from "@/components/PreviewOverlay";
import { ApplyScriptModal } from "@/components/ApplyScriptModal";
import { GenerateScriptModal } from "@/components/GenerateScriptModal";
import { MediaPanel } from "@/components/media/MediaPanel";
import { MediaOverlayLayer, MusicPreview } from "@/components/media/MediaOverlayLayer";
import { TlMediaTrack } from "@/components/media/TlMediaTrack";
import { resolveDuration } from "@/components/EditModals";
import { EditableTitle } from "@/components/EditableTitle";
import { Menu } from "@/components/editor/Menu";
import { SceneInspector } from "@/components/editor/SceneInspector";
import { SceneList } from "@/components/editor/SceneList";
import { sceneThumb } from "@/components/editor/scene";
import { useLeaveGuard } from "@/components/useLeaveGuard";
import { UnsavedChangesDialog } from "@/components/UnsavedChangesDialog";
import {
  Filmstrip,
  Waveform,
  useFilmstrip,
  useWaveform,
  type Frame,
} from "@/lib/media";

type Tone = "Professional" | "Casual" | "Energetic" | "Concise";
const TONES: Tone[] = ["Professional", "Casual", "Energetic", "Concise"];
const TONE_INSTR: Record<Tone, string> = {
  Professional: "Use a polished, professional, confident tone.",
  Casual: "Use a friendly, casual, conversational tone.",
  Energetic: "Use an upbeat, energetic, enthusiastic tone.",
  Concise: "Make each line as concise as possible while keeping the meaning.",
};
const DEFAULT_CROP: CropRegion = {
  enabled: true,
  x: 0.12,
  y: 0.12,
  w: 0.76,
  h: 0.76,
  start_ms: 0,
  end_ms: 0,
};
const ENHANCE_INSTR =
  "Tighten every line: remove filler, redundancy and hedging, fix awkward phrasing, and " +
  "make it crisp, natural to speak, and demo-ready. Keep all product and feature names.";

// Left panel: what the video is made of. Right inspector: how the selected
// thing looks and sounds. (One row of nine tabs used to hold both.)
type Tab = "Scenes" | "Script" | "Media";
const SIDE_TABS: Tab[] = ["Scenes", "Script", "Media"];
type Insp = "Scene" | "Voice" | "Effects" | "Text";
const INSP_TABS: Insp[] = ["Scene", "Voice", "Effects", "Text"];

// The script panel's dragged width: never so narrow its tabs wrap, never so wide
// the preview is squeezed out (at least ~40% of the window stays for it).
const PANEL_W_KEY = "revease:editorPanelW";
const clampPanelW = (w: number) =>
  Math.round(Math.max(240, Math.min(w, (typeof window === "undefined" ? 1600 : window.innerWidth) * 0.6)));

// Backdrop presets shared with the renderer (same ids in worker render.py).
const BG_PRESETS: { id: string; label: string; css: string }[] = [
  {
    id: "slate",
    label: "Slate",
    css: "linear-gradient(135deg,#0b0f1a,#1e2637)",
  },
  {
    id: "indigo",
    label: "Indigo",
    css: "linear-gradient(135deg,#1E8F8E,#16283C)",
  },
  {
    id: "ocean",
    label: "Ocean",
    css: "linear-gradient(135deg,#0ea5e9,#6366f1)",
  },
  {
    id: "sunset",
    label: "Sunset",
    css: "linear-gradient(135deg,#f97316,#16283C)",
  },
  {
    id: "forest",
    label: "Forest",
    css: "linear-gradient(135deg,#10b981,#0d9488)",
  },
  {
    id: "light",
    label: "Light",
    css: "linear-gradient(135deg,#e2e8f0,#f8fafc)",
  },
];

const eff = (s: EditSegment) =>
  s.words.filter((_, i) => !s.removed.includes(i)).join(" ");
const tokenize = (text: string) => text.trim().split(/\s+/).filter(Boolean);
// Maps between raw SOURCE time (the recording's own clock — what the Script
// tab and source_start_ms/end_ms use) and the render's OUTPUT clock (what the
// AI-voice track is actually placed on, since the render retimes each scene to
// fill its narration's real length). Both directions are needed so the live
// preview can retime video playback the same way the render does: outToSrcMs
// drives continuous playback (audio's position -> where video should be),
// srcToOutMs re-anchors audio after a manual seek (clicking a step, dragging
// the scrubber) expressed in source time.
/** The render's actual pacing rule for one segment (render.py's _render_segment):
 * speed up when the window is longer than the narration; otherwise ALWAYS
 * natural pace (1x) — never slow motion, even when speed works out to, say,
 * 0.35 because the narration badly outlasts a short window. The remainder in
 * that case is a freeze on the last frame, handled by the caller, not by
 * crawling through the window in slow motion. */
function scenePlaybackRate(seg: PreviewTimelineSegment): number {
  return seg.speed >= 1.02 ? seg.speed : 1;
}
function outToSrcMs(outMs: number, tl: PreviewTimeline): number {
  const segs = tl.segments;
  if (!segs.length) return outMs;
  for (const seg of segs) {
    if (outMs < seg.out_start_ms) return seg.source_start_ms;
    if (outMs < seg.out_end_ms) {
      const srcLen = seg.source_end_ms - seg.source_start_ms;
      if (srcLen <= 0) return seg.source_start_ms;
      const elapsedOut = outMs - seg.out_start_ms;
      return seg.source_start_ms + Math.min(srcLen, elapsedOut * scenePlaybackRate(seg));
    }
  }
  return segs[segs.length - 1].source_end_ms;
}
function srcToOutMs(srcMs: number, tl: PreviewTimeline): number {
  const segs = tl.segments;
  if (!segs.length) return srcMs;
  for (const seg of segs) {
    if (srcMs < seg.source_start_ms) return seg.out_start_ms;
    if (srcMs < seg.source_end_ms) {
      const elapsedOut = (srcMs - seg.source_start_ms) / scenePlaybackRate(seg);
      return seg.out_start_ms + Math.min(seg.out_duration_ms, elapsedOut);
    }
  }
  return segs[segs.length - 1].out_end_ms;
}
/** Which segment owns this position on the output clock — or, if outMs falls in
 * a gap (a segment was filtered out from under a stale timeline, see
 * liveTimeline below), the NEXT segment after the gap, so playback skips
 * straight over it instead of misreading the final segment as current. */
function segmentAtOutMs(outMs: number, tl: PreviewTimeline) {
  const segs = tl.segments;
  if (!segs.length) return null;
  return segs.find((sg) => outMs < sg.out_end_ms) ?? segs[segs.length - 1];
}

/** Focus is in something that takes typing — editor shortcuts stand aside. */
const isTyping = (t: EventTarget | null) =>
  t instanceof HTMLElement &&
  (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));
const mmss = (t: number) =>
  `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
/** Size a textarea to its content so the whole text is visible without scrolling. */
function fitTextarea(el: HTMLTextAreaElement | null) {
  if (!el) return;
  el.style.height = "auto";
  el.style.height = `${el.scrollHeight + 2}px`;
}

// Voice-track polls at 1.5s. Local CPU TTS runs near real-time, so this ceiling
// (~20 min) covers even a very long narration's first build; every later build
// hits the per-line cache and returns immediately.
const MAX_VOICE_POLLS = 800;
// Quiet time after a block is split/deleted/skipped before the voice rebuilds,
// so a burst of edits costs one rebuild.
const VOICE_REBUILD_DELAY_MS = 2000;
const blocksSigOf = (s: EditSpec) =>
  JSON.stringify(s.segments.map((g) => [g.step_id, !!g.skipped]));
const clock = (t: number) => {
  if (!Number.isFinite(t) || t < 0) return "00:00.00";
  const cs = Math.round(t * 100);
  const m = Math.floor(cs / 6000);
  const s = Math.floor((cs % 6000) / 100);
  const remCs = cs % 100;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(remCs).padStart(2, "0")}`;
};
// Slice the full-source waveform peaks down to the portion covering [a, b] source-ms.
const peaksInRange = (
  peaks: number[],
  durSec: number,
  a: number,
  b: number,
): number[] => {
  const total = durSec * 1000;
  if (!peaks.length || total <= 0) return [];
  const i0 = Math.max(0, Math.floor((a / total) * peaks.length));
  const i1 = Math.min(peaks.length, Math.ceil((b / total) * peaks.length));
  return peaks.slice(i0, i1);
};
// Real frames that fall inside [a, b] source-ms; a short block with no sampled
// frame gets its nearest neighbour so every block shows real footage.
const framesInRange = (frames: Frame[], a: number, b: number): Frame[] => {
  const inR = frames.filter((f) => f.t >= a - 1 && f.t <= b + 1);
  if (inR.length) return inR;
  const mid = (a + b) / 2;
  let nearest: Frame | null = null;
  for (const f of frames)
    if (!nearest || Math.abs(f.t - mid) < Math.abs(nearest.t - mid))
      nearest = f;
  return nearest ? [nearest] : [];
};

export default function VideoEditor({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const [spec, setSpec] = useState<EditSpec | null>(null);
  const [savedSpec, setSavedSpec] = useState<EditSpec | null>(null);
  // Whisper's word timings (raw-recording clock). Empty for speechless captures;
  // then word clicks and word splits fall back to a proportional estimate.
  const [transcriptWords, setTranscriptWords] = useState<TranscriptWord[]>([]);
  // The capture behind this project (for "Apply script"); null until known.
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [showApplyScript, setShowApplyScript] = useState(false);
  // An uploaded script's scenes were cut for its lines, so Remove script must
  // rebuild them on the server; AI-written or typed narration sits on the
  // recording's own scenes and is just emptied locally.
  const [hasUploadedScript, setHasUploadedScript] = useState(false);
  // Shown when the project opened with every scene empty; dismissed by hand
  // or as soon as any scene has narration.
  const [narrationPrompt, setNarrationPrompt] = useState(false);
  // Generate first asks for a brief (mandatory); this holds the pending call.
  const [genAsk, setGenAsk] = useState<{ fillEmptyOnly: boolean } | null>(null);
  const [source, setSource] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("Scenes");
  const [insp, setInsp] = useState<Insp>("Scene");
  // The scene the inspector edits. Follows the playhead (see below) and a
  // click on a scene card or timeline block.
  const [selIdx, setSelIdx] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [voiceNonce, setVoiceNonce] = useState(0);
  const [render, setRender] = useState<RenderJob | null>(null);
  const [rendering, setRendering] = useState(false);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const [q, setQ] = useState("");
  const [editIdx, setEditIdx] = useState<number | null>(null);
  const [selEl, setSelEl] = useState<string | null>(null);
  const [rate, setRate] = useState(1);
  const [tlZoom, setTlZoom] = useState(1);
  const [rewriting, setRewriting] = useState<
    null | "all" | "enhance" | "gen" | "remove" | number
  >(null);
  const [tone, setTone] = useState<Tone>("Professional");
  const [zoomBusy, setZoomBusy] = useState(false);
  const [zoomNote, setZoomNote] = useState<string | null>(null);
  const [activeTool, setActiveTool] = useState<null | "trim" | "crop">(null); // inline preview tools
  const [cropSel, setCropSel] = useState(0); // which crop region is being edited
  const timelineRef = useRef<HTMLElement>(null);

  // Overview timeline height. It used to be a fixed cap with an inner
  // scrollbar, which hid the last rows on a small screen. A grip on the top
  // edge of the tool-chip row drags it: up for more rows, down to give the
  // preview more room. Persisted per browser as a convenience (guarded reads
  // and writes — storage can be blocked).
  const TL_DEFAULT = 148; // four 36px rows, so the preview gets the height; drag the grip for more
  // made with AI Video? then offer the way back to its chat
  const [aiVideo, setAiVideo] = useState(false);
  useEffect(() => {
    hasStudio(id).then(setAiVideo).catch(() => {});
  }, [id]);
  const TL_MIN = 0; // all the way down: the tracks fold away, the chip row stays
  const [tlHeight, setTlHeight] = useState<number>(() => {
    try {
      const raw = localStorage.getItem("tl.height");
      const v = raw === null ? NaN : Number(raw);
      return Number.isFinite(v) && v >= TL_MIN ? v : TL_DEFAULT;
    } catch {
      return TL_DEFAULT;
    }
  });
  const tlDrag = useRef<{ y0: number; h0: number } | null>(null);
  const onTlHandleDown = (e: React.PointerEvent<HTMLDivElement>) => {
    tlDrag.current = { y0: e.clientY, h0: tlHeight };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onTlHandleMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = tlDrag.current;
    if (!d) return;
    // the grip is above the tracks, so dragging UP makes the panel taller
    const max = Math.max(TL_MIN, Math.round(window.innerHeight * 0.7));
    setTlHeight(Math.max(TL_MIN, Math.min(max, d.h0 + (d.y0 - e.clientY))));
  };
  const onTlHandleUp = () => {
    if (!tlDrag.current) return;
    tlDrag.current = null;
    try {
      localStorage.setItem("tl.height", String(tlHeight));
    } catch {
      /* private window / storage blocked — the size just won't persist */
    }
  };
  const resetTlHeight = () => {
    setTlHeight(TL_DEFAULT);
    try {
      localStorage.removeItem("tl.height");
    } catch {
      /* ignore */
    }
  };

  // undo / redo history (coalesced snapshots of the whole edit-spec)
  const past = useRef<EditSpec[]>([]);
  const future = useRef<EditSpec[]>([]);
  const baseline = useRef<EditSpec | null>(null);
  const skipHist = useRef(false);
  const [histState, setHistState] = useState({
    canUndo: false,
    canRedo: false,
  });
  const refreshHist = useCallback(
    () =>
      setHistState({
        canUndo: past.current.length > 0,
        canRedo: future.current.length > 0,
      }),
    [],
  );

  const videoRef = useRef<HTMLVideoElement>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  // Set right before the conductor effect calls video.pause() to hold a scene's
  // last frame — lets the real onPause handler tell "we froze it" apart from
  // "the user hit pause" so a hold doesn't stop the whole player.
  const conductorFreezingRef = useRef(false);
  // Set right before the conductor effect calls video.play() to resume from a
  // hold — video's native 'play' event fires either way, and onPlay normally
  // force-resyncs audio to video's position on every play event. Audio is
  // supposed to be the untouched master clock during active conductor
  // playback; resyncing it on every hold-resume was making it jump/glitch
  // audibly right at every freeze -> resume transition.
  const conductorResumingRef = useRef(false);
  const activeRef = useRef<HTMLDivElement>(null);
  const frameRef = useRef<HTMLDivElement>(null); // whole preview (fullscreen target)
  // The space the preview may occupy. The video box is sized in JS to fit it at
  // the source's aspect ratio (minus the backdrop margin), so the box the crop /
  // element overlay measures against is EXACTLY the box the video fills. CSS
  // alone let the video overflow a short preview area (clipped top and bottom),
  // which silently skewed every crop and element coordinate against the render.
  const stageRef = useRef<HTMLDivElement>(null);
  const [stageSize, setStageSize] = useState({ w: 0, h: 0 });
  const [videoAspect, setVideoAspect] = useState(16 / 9);
  const [cur, setCur] = useState(0);
  // Scene the AI voice is currently speaking, set by the conductor from the
  // voice's own clock. The Script highlight follows this while the voice plays:
  // the video's clock (`cur`) only updates a few times a second and stalls
  // while a scene holds its last frame, so it visibly trails the narration.
  const [voiceSegId, setVoiceSegId] = useState<string | null>(null);
  const [dur, setDur] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [selOverlay, setSelOverlay] = useState<string | null>(null);
  const [showRender, setShowRender] = useState(false);
  // the full-screen generate view: progress, then the finished video (see doRender)
  const [genView, setGenView] = useState(false);
  // left script/tools panel; collapsing it gives the preview the full width
  const [panelOpen, setPanelOpen] = useState(true);
  useEffect(() => setPanelOpen(true), [tab]);
  // its dragged width in px (null = the default 35%), remembered per browser
  const [panelW, setPanelW] = useState<number | null>(null);
  useEffect(() => {
    try {
      const v = Number(localStorage.getItem(PANEL_W_KEY));
      if (v > 0) setPanelW(clampPanelW(v));
    } catch {
      /* storage blocked — keep the default */
    }
  }, []);
  const savePanelW = useCallback((w: number | null) => {
    setPanelW(w);
    try {
      if (w == null) localStorage.removeItem(PANEL_W_KEY);
      else localStorage.setItem(PANEL_W_KEY, String(Math.round(w)));
    } catch {
      /* not remembered — fine */
    }
  }, []);
  const startPanelResize = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      e.preventDefault();
      const aside = e.currentTarget.parentElement!;
      const left = aside.getBoundingClientRect().left;
      let last = aside.getBoundingClientRect().width;
      const move = (ev: PointerEvent) => {
        last = clampPanelW(ev.clientX - left);
        setPanelW(last);
      };
      const up = () => {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", up);
        document.body.style.cursor = "";
        document.body.style.userSelect = "";
        savePanelW(last);
      };
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
    },
    [savePanelW],
  );
  const [voiceUrl, setVoiceUrl] = useState<string | null>(null);
  const [voiceLoading, setVoiceLoading] = useState(false);
  // How long the current voice build has been running, so a long first build
  // reads as progress rather than a frozen spinner.
  const [voiceWaitedMs, setVoiceWaitedMs] = useState(0);
  // null = fine. "slow" = the worker is still synthesizing (not a failure, just
  // longer than we waited). Any other string is a real error worth showing.
  const [voiceError, setVoiceError] = useState<null | "slow" | string>(null);
  // The render retimes each scene to fill its narration's real length (speed up
  // when the source window is longer, hold the last frame when the voice runs
  // longer). This is that same pacing, fetched so the live preview can mirror
  // it instead of just playing raw footage at 1x underneath a shorter/longer
  // voice track. Null while loading or when there's nothing to retime against
  // (useOriginal voice) — playback then falls back to plain 1x sync.
  const [previewTimeline, setPreviewTimeline] = useState<PreviewTimeline | null>(null);
  // previewTimeline is a snapshot from whenever the voice track was last built
  // (only rebuilt on a manual "Refresh voice", to avoid re-synthesizing on
  // every keystroke) — so it goes stale the moment you delete/skip a scene or
  // drag a boundary to trim one. Re-deriving it against the CURRENT spec on
  // every render (cheap — id lookups) means playback immediately reflects
  // that: a deleted/skipped step's slot is dropped entirely, and a trimmed
  // step's source_start_ms/source_end_ms are swapped for its live values (with
  // speed recomputed so it still lands its audio slot's real end) — so a
  // shortened clip is capped at its NEW edge, not the stale wider one. Only
  // the narration audio itself stays stale until refresh: its bytes are
  // already baked into the built wav and can't be un-played without a rebuild.
  const liveTimeline = useMemo<PreviewTimeline | null>(() => {
    if (!previewTimeline || !spec) return null;
    const byId = new Map(spec.segments.map((s) => [s.step_id, s]));
    const segments: PreviewTimelineSegment[] = [];
    for (const sg of previewTimeline.segments) {
      const live = byId.get(sg.step_id);
      if (!live || live.skipped) continue; // deleted or skipped -> drop its slot
      const srcLen = live.source_end_ms - live.source_start_ms;
      segments.push({
        ...sg,
        source_start_ms: live.source_start_ms,
        source_end_ms: live.source_end_ms,
        speed: srcLen > 0 ? srcLen / Math.max(1, sg.out_duration_ms) : 1,
      });
    }
    return segments.length ? { ...previewTimeline, segments } : null;
  }, [previewTimeline, spec]);

  const voiceKey = spec?.voice.voice_id;
  const voiceSpeed = spec?.voice.speed;
  const useOriginal = spec?.voice.use_original;
  const wantAiVoice = !!spec && !useOriginal;
  const aiVoiceActive = !!voiceUrl && wantAiVoice;
  const dirty =
    !!spec && !!savedSpec && JSON.stringify(spec) !== JSON.stringify(savedSpec);
  const [savedAt, setSavedAt] = useState<Date | null>(null);
  const leaveGuard = useLeaveGuard(dirty);
  // Only the fields the narration audio actually depends on. Visual edits —
  // zoom, crop, elements, captions, background… — must NOT prompt a voice
  // refresh: the voice track never hears them.
  const voiceSigOf = (s: EditSpec) =>
    JSON.stringify({
      voice: s.voice,
      pace: s.pace ?? null,
      segs: s.segments.map((g) => [
        g.step_id,
        g.words,
        g.removed,
        g.skipped ?? false,
        g.source_start_ms,
        g.source_end_ms,
        g.speed ?? 1,
        g.hold_ms ?? 0,
      ]),
    });
  // signature of the spec the CURRENT voice track was built from
  const [voiceBuiltSig, setVoiceBuiltSig] = useState<string | null>(null);
  // which blocks (id, skipped) that build had — see the auto-rebuild below
  const builtBlocksRef = useRef<string | null>(null);
  // Play is off while the voice rebuilds after a block change
  const [holdPlay, setHoldPlay] = useState(false);
  const voiceStale =
    wantAiVoice &&
    !!spec &&
    !!voiceBuiltSig &&
    voiceSigOf(spec) !== voiceBuiltSig;

  useEffect(() => {
    if (!spec || useOriginal) {
      setVoiceUrl(null);
      setPreviewTimeline(null);
      setVoiceError(null);
      return;
    }
    let cancelled = false;
    setVoiceLoading(true);
    setVoiceError(null);
    setVoiceUrl(null);
    setVoiceWaitedMs(0);
    setPreviewTimeline(null);
    // this build bakes in the CURRENT voice-relevant spec — record it so only
    // later voice-relevant edits mark the track stale
    setVoiceBuiltSig(voiceSigOf(spec));
    builtBlocksRef.current = blocksSigOf(spec);
    const applyReady = async (url: string, timelineUrl: string | null) => {
      if (cancelled) return;
      setVoiceUrl(url);
      setVoiceLoading(false);
      if (timelineUrl) {
        try {
          setPreviewTimeline(await fetchPreviewTimeline(timelineUrl));
        } catch {
          setPreviewTimeline(null); // preview still works, just without retiming
        }
      }
    };
    (async () => {
      try {
        await patchVideo(id, spec);
        const started = await startVoiceTrack(id, voiceKey!, voiceSpeed!);
        if (started.ready) {
          await applyReady(started.url, started.timelineUrl);
          return;
        }
        // Local CPU TTS runs at roughly 0.75x real-time, so the FIRST build of a
        // long narration legitimately takes minutes (5 min of script ≈ 4 min of
        // synthesis). Every line is cached afterwards, which is why re-opening
        // the same project is instant — and why only the first visit ever waits.
        // Poll generously and show elapsed time rather than guessing a deadline.
        const startedAtMs = Date.now();
        for (let i = 0; i < MAX_VOICE_POLLS && !cancelled; i++) {
          await new Promise((r) => setTimeout(r, 1500));
          const { url, ready, timelineUrl } = await pollVoiceTrack(
            id,
            voiceKey!,
            voiceSpeed!,
          );
          if (ready) {
            await applyReady(url, timelineUrl);
            return;
          }
          if (!cancelled) setVoiceWaitedMs(Date.now() - startedAtMs);
        }
        // Not an error: nothing failed, we just stopped waiting.
        if (!cancelled) setVoiceError("slow");
      } catch (e) {
        // A real failure (request rejected, server error) — say what it was
        // instead of blaming the worker for every possible cause.
        if (!cancelled) setVoiceError(e instanceof Error ? e.message : String(e));
      } finally {
        if (!cancelled) setVoiceLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, voiceKey, voiceSpeed, useOriginal, voiceNonce]);

  // Split / delete / skip / duplicate / merge (and their undo) change which
  // blocks exist. The built voice's timeline is keyed by block id, so a stale
  // one can't place a new block and still speaks a removed one — playback then
  // froze at a split or jumped into cut footage. So the old voice is dropped
  // at once (the video plays on its own meanwhile) and rebuilt once the edits
  // settle; only changed lines are re-synthesised. Word edits and edge drags
  // keep the manual Refresh: liveTimeline already follows a drag, and
  // rebuilding on every keystroke would be wasteful.
  const blocksSig = spec ? blocksSigOf(spec) : null;
  useEffect(() => {
    if (!blocksSig || !wantAiVoice) return;
    if (builtBlocksRef.current === null || blocksSig === builtBlocksRef.current) return;
    // stop playback and keep Play off until the new voice is in: playing on
    // without the voice the user expects reads as a broken preview
    pausePlayback();
    setHoldPlay(true);
    setVoiceUrl(null);
    setPreviewTimeline(null);
    setVoiceLoading(true);
    const t = setTimeout(() => setVoiceNonce((n) => n + 1), VOICE_REBUILD_DELAY_MS);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [blocksSig, wantAiVoice]);
  // the rebuild finished (or failed — then Play comes back without the voice)
  useEffect(() => {
    if (!voiceLoading || !wantAiVoice) setHoldPlay(false);
  }, [voiceLoading, wantAiVoice]);

  useEffect(() => {
    if (videoRef.current) videoRef.current.muted = wantAiVoice;
  }, [wantAiVoice, source, showRender, voiceUrl]);

  useEffect(() => {
    const a = audioRef.current;
    const v = videoRef.current;
    if (!a) return;
    if (playing && aiVoiceActive) {
      const sync = () => {
        if (v)
          a.currentTime = liveTimeline
            ? srcToOutMs(v.currentTime * 1000, liveTimeline) / 1000
            : v.currentTime;
        void a.play().catch(() => { });
      };
      // A fresh voiceUrl (e.g. after "Refresh voice") reloads the <audio>
      // element from scratch — reset to position 0, paused, with no metadata
      // yet. Seeking/playing before it's actually ready can silently drop the
      // seek and start from 0 instead, which sounds like a garbled jump right
      // around the rebuild point. Wait for real metadata first.
      if (a.readyState >= 1) {
        sync();
      } else {
        a.addEventListener("loadedmetadata", sync, { once: true });
        return () => a.removeEventListener("loadedmetadata", sync);
      }
    } else {
      a.pause();
    }
  }, [playing, aiVoiceActive, voiceUrl, liveTimeline]);

  // keep playback rate in sync
  useEffect(() => {
    if (videoRef.current) videoRef.current.playbackRate = rate;
    if (audioRef.current) audioRef.current.playbackRate = rate;
  }, [rate, voiceUrl, source]);

  // Conductor: while the AI voice is driving playback and a pacing timeline is
  // loaded, continuously retime the (muted) video against the voice's own
  // clock every frame — speed up a scene shorter than its narration, hold its
  // last frame on a scene longer than its narration — the same rule the
  // render applies with ffmpeg setpts/tpad. Audio is the master clock here and
  // its own rate is never touched by this (only by the user's manual `rate`
  // control), so the voice always sounds natural; only the video's pace bends
  // to match it.
  useEffect(() => {
    if (!playing || !aiVoiceActive || !liveTimeline?.segments.length) return;
    const video = videoRef.current;
    const audio = audioRef.current;
    if (!video || !audio) return;
    let raf = 0;
    let frozenAt = -1; // index of the segment currently holding its last frame
    // True only while THIS effect has paused the video to hold a frame. The
    // conductor may only resume a video it froze itself — never one the user
    // (or the trim-edge check) paused, which it would otherwise undo on the
    // next frame because the 'pause' event that tears this effect down is
    // delivered asynchronously.
    let held = false;
    let spokenId: string | null = null;

    const tick = () => {
      const seg = segmentAtOutMs(audio.currentTime * 1000, liveTimeline);
      if (seg && seg.step_id !== spokenId) {
        spokenId = seg.step_id;
        setVoiceSegId(spokenId);
      }
      if (seg) {
        const srcLen = seg.source_end_ms - seg.source_start_ms;
        const segRate = scenePlaybackRate(seg); // clamped: never below 1x, see scenePlaybackRate
        const elapsedOut = audio.currentTime * 1000 - seg.out_start_ms;
        const atEnd = srcLen <= 0 || elapsedOut * segRate >= srcLen;
        const targetSrcMs =
          srcLen > 0
            ? seg.source_start_ms + Math.min(srcLen, elapsedOut * segRate)
            : seg.source_start_ms;

        if (atEnd) {
          if (frozenAt !== seg.index) {
            video.currentTime = targetSrcMs / 1000;
            frozenAt = seg.index;
          }
          if (!video.paused) {
            conductorFreezingRef.current = true;
            held = true;
            video.pause();
          }
        } else {
          frozenAt = -1;
          if (held || Math.abs(video.currentTime * 1000 - targetSrcMs) > 180) {
            video.currentTime = targetSrcMs / 1000;
          }
          if (held && video.paused) {
            held = false;
            conductorResumingRef.current = true;
            void video.play().catch(() => { });
          }
          const wantRate = Math.min(8, Math.max(0.1, segRate)) * rate;
          if (Math.abs(video.playbackRate - wantRate) > 0.01) video.playbackRate = wantRate;
        }
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(raf);
      setVoiceSegId(null); // paused/stopped: the highlight follows the playhead again
    };
  }, [playing, aiVoiceActive, liveTimeline, rate]);

  useEffect(() => {
    setSpec(null);
    setSavedSpec(null);
    setSource(null);
    setVoiceUrl(null);
    setVoiceError(null);
    setRender(null);
    setShowRender(false);
    // reset undo history for the new project
    past.current = [];
    future.current = [];
    baseline.current = null;
    setHistState({ canUndo: false, canRedo: false });
    setTranscriptWords([]);
    // Non-fatal: the editor works without timings, just less precisely. The
    // same call names the capture, which "Apply script" needs.
    getTranscript(id)
      .then(({ sessionId, words }) => {
        setTranscriptWords(words);
        setSessionId(sessionId);
        if (sessionId) {
          getSessionDetail(sessionId)
            .then((d) => setHasUploadedScript(!!d.script))
            .catch(() => setHasUploadedScript(false));
        }
      })
      .catch(() => setTranscriptWords([]));
    getVideo(id)
      .then((v) => {
        setSpec(v?.edit_spec ?? null);
        setSavedSpec(v?.edit_spec ?? null);
        // No narration at all (a recording without a voice): ask how to get one.
        const segs = v?.edit_spec?.segments ?? [];
        setNarrationPrompt(segs.length > 0 && segs.every((s) => !eff(s).trim()));
        // Preview + filmstrip + waveform use the light 540p proxy when it exists;
        // renders always read the full-quality source server-side.
        setSource(v?.source_proxy ?? v?.source_video ?? null);
        baseline.current = v?.edit_spec ?? null;
        // remember the last generated video (the header button opens it) but
        // always open on the live preview so editing starts immediately
        const last = v?.latest_render ?? null;
        setRender(last);
        setShowRender(false);
      })
      .catch((e) => setError(String(e)));
  }, [id]);

  // Record a history snapshot once edits settle (coalesces drags/typing into one step).
  useEffect(() => {
    if (!spec) return;
    if (skipHist.current) {
      skipHist.current = false;
      baseline.current = spec;
      return;
    }
    if (baseline.current === null) {
      baseline.current = spec;
      return;
    }
    const t = setTimeout(() => {
      if (
        baseline.current &&
        JSON.stringify(baseline.current) !== JSON.stringify(spec)
      ) {
        past.current.push(baseline.current);
        if (past.current.length > 80) past.current.shift();
        future.current = [];
        baseline.current = spec;
        refreshHist();
      }
    }, 450);
    return () => clearTimeout(t);
  }, [spec, refreshHist]);

  useEffect(() => {
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, []);

  const mutateSeg = useCallback((idx: number, patch: Partial<EditSegment>) => {
    setSpec((s) =>
      s
        ? {
          ...s,
          segments: s.segments.map((seg, i) =>
            i === idx ? { ...seg, ...patch } : seg,
          ),
        }
        : s,
    );
  }, []);

  const patchSpec = useCallback((patch: Partial<EditSpec>) => {
    setSpec((s) => (s ? { ...s, ...patch } : s));
  }, []);

  const setSegText = useCallback(
    (idx: number, text: string) =>
      mutateSeg(idx, { words: tokenize(text), removed: [] }),
    [mutateSeg],
  );

  // The scene textarea being edited, so "Pause" can insert at its cursor. The
  // token is committed with the rest of the text on blur / Done.
  const editRef = useRef<HTMLTextAreaElement | null>(null);
  const insertPause = useCallback((seconds: number) => {
    const el = editRef.current;
    if (!el) return;
    const a = el.selectionStart ?? el.value.length;
    const b = el.selectionEnd ?? a;
    const before = el.value.slice(0, a);
    const after = el.value.slice(b);
    const tok = `${before && !/\s$/.test(before) ? " " : ""}${pauseToken(seconds)}${after && !/^\s/.test(after) ? " " : ""}`;
    el.value = before + tok + after;
    const at = before.length + tok.length;
    el.focus();
    el.setSelectionRange(at, at);
    fitTextarea(el);
  }, []);

  const addSegment = useCallback(() => {
    setSpec((s) => {
      if (!s) return s;
      const last = s.segments[s.segments.length - 1];
      const start = last ? last.source_start_ms : 0;
      const end = last ? last.source_end_ms : 3000;
      const seg: EditSegment = {
        step_id: `manual_${Date.now()}`,
        action: "note",
        target: "Added line",
        words: [],
        removed: [],
        zoom: { enabled: false, scale: 1.6, cx: 0.5, cy: 0.5 },
        source_start_ms: start,
        source_end_ms: end,
      };
      setEditIdx(s.segments.length);
      return { ...s, segments: [...s.segments, seg] };
    });
  }, []);

  const deleteSegment = useCallback((idx: number) => {
    setEditIdx(null);
    setSpec((s) =>
      s ? { ...s, segments: s.segments.filter((_, i) => i !== idx) } : s,
    );
  }, []);

  // Skip a scene: it stays in place on the timeline (greyed) but is jumped over
  // on playback and excluded from the render — distinct from deleting it.
  const toggleSkip = useCallback((idx: number) => {
    setSpec((s) =>
      s
        ? {
          ...s,
          segments: s.segments.map((seg, i) =>
            i === idx ? { ...seg, skipped: !seg.skipped } : seg,
          ),
        }
        : s,
    );
  }, []);

  const duplicateSegment = useCallback((idx: number) => {
    setSpec((s) => {
      if (!s || !s.segments[idx]) return s;
      const copy = { ...s.segments[idx], step_id: `dup_${Date.now()}` };
      const arr = [...s.segments];
      arr.splice(idx + 1, 0, copy);
      return { ...s, segments: arr };
    });
  }, []);

  // Drag a scene along the timeline (move its source window) / resize its length.
  const moveSegment = useCallback((idx: number, startMs: number) => {
    setSpec((s) => {
      if (!s || !s.segments[idx]) return s;
      const seg = s.segments[idx];
      const len = Math.max(300, seg.source_end_ms - seg.source_start_ms);
      const start = Math.round(Math.max(0, startMs));
      return {
        ...s,
        segments: s.segments.map((g, i) =>
          i === idx
            ? { ...g, source_start_ms: start, source_end_ms: start + len }
            : g,
        ),
      };
    });
  }, []);
  const resizeSegment = useCallback((idx: number, endMs: number) => {
    setSpec((s) => {
      if (!s || !s.segments[idx]) return s;
      const seg = s.segments[idx];
      const end = Math.round(Math.max(seg.source_start_ms + 300, endMs));
      return {
        ...s,
        segments: s.segments.map((g, i) =>
          i === idx ? { ...g, source_end_ms: end } : g,
        ),
      };
    });
  }, []);
  const resizeSegmentStart = useCallback((idx: number, startMs: number) => {
    setSpec((s) => {
      if (!s || !s.segments[idx]) return s;
      const seg = s.segments[idx];
      const start = Math.round(
        Math.max(0, Math.min(startMs, seg.source_end_ms - 300)),
      );
      return {
        ...s,
        segments: s.segments.map((g, i) =>
          i === idx ? { ...g, source_start_ms: start } : g,
        ),
      };
    });
  }, []);

  // Trim mode (compressed, gap-free timeline): a boundary sits between two
  // time-adjacent clips (or at the very start/end, where one side is absent).
  // Dragging it moves both sides together so clips always stay touching —
  // matching the old Trim popup's "coupled" edge-drag behavior.
  const moveBoundary = useCallback(
    (leftIdx: number | null, rightIdx: number | null, ms: number) => {
      setSpec((s) => {
        if (!s) return s;
        const MIN = 120;
        const segs = [...s.segments];
        const left = leftIdx != null ? segs[leftIdx] : null;
        const right = rightIdx != null ? segs[rightIdx] : null;
        const lo = left ? left.source_start_ms + MIN : 0;
        const hi = right ? right.source_end_ms - MIN : Infinity;
        const at = Math.round(Math.max(lo, Math.min(ms, hi)));
        if (left && leftIdx != null)
          segs[leftIdx] = { ...left, source_end_ms: at };
        if (right && rightIdx != null)
          segs[rightIdx] = { ...right, source_start_ms: at };
        return { ...s, segments: segs };
      });
    },
    [],
  );

  // On drag release, re-split the two clips' words proportionally to their new
  // durations so captions/voice stay aligned with the moved boundary.
  const finalizeBoundary = useCallback(
    (leftIdx: number | null, rightIdx: number | null) => {
      if (leftIdx == null || rightIdx == null) return;
      setSpec((s) => {
        if (!s) return s;
        const A = s.segments[leftIdx];
        const B = s.segments[rightIdx];
        if (!A || !B) return s;
        const words = [...A.words, ...B.words];
        const removed = [
          ...A.removed,
          ...B.removed.map((r) => r + A.words.length),
        ];
        const durA = Math.max(0, A.source_end_ms - A.source_start_ms);
        const durB = Math.max(0, B.source_end_ms - B.source_start_ms);
        const frac = durA / Math.max(1, durA + durB);
        const wi = Math.round(words.length * frac);
        const segs = [...s.segments];
        segs[leftIdx] = {
          ...A,
          words: words.slice(0, wi),
          removed: removed.filter((r) => r < wi),
        };
        segs[rightIdx] = {
          ...B,
          words: words.slice(wi),
          removed: removed.filter((r) => r >= wi).map((r) => r - wi),
        };
        return { ...s, segments: segs };
      });
    },
    [],
  );

  // Crop regions: a list of normalized boxes, each optionally scoped to a time
  // window (multi-range crops). Edited live on the same timeline as Trim —
  // no separate popup/draft state, changes land straight on spec.crops.
  const patchCrop = useCallback((idx: number, patch: Partial<CropRegion>) => {
    setSpec((s) => {
      if (!s) return s;
      const list = cropList(s).map((c, i) =>
        i === idx ? { ...c, ...patch } : c,
      );
      return {
        ...s,
        crops: list,
        crop: { enabled: false, x: 0, y: 0, w: 1, h: 1 },
      };
    });
  }, []);
  const addCrop = useCallback(() => {
    setSpec((s) => {
      if (!s) return s;
      const list = cropList(s);
      const start = Math.round(cur * 1000);
      const end = Math.max(Math.round((dur || cur + 10) * 1000), start + 500);
      setCropSel(list.length);
      return {
        ...s,
        crops: [...list, { ...DEFAULT_CROP, start_ms: start, end_ms: end }],
        crop: { enabled: false, x: 0, y: 0, w: 1, h: 1 },
      };
    });
  }, [cur, dur]);
  const removeCrop = useCallback((idx: number) => {
    setSpec((s) => {
      if (!s) return s;
      const list = cropList(s).filter((_, i) => i !== idx);
      setCropSel((sel) =>
        Math.max(0, Math.min(sel > idx ? sel - 1 : sel, list.length - 1)),
      );
      return {
        ...s,
        crops: list,
        crop: { enabled: false, x: 0, y: 0, w: 1, h: 1 },
      };
    });
  }, []);
  const removeAllCrops = useCallback(() => {
    setCropSel(0);
    setSpec((s) =>
      s
        ? { ...s, crops: [], crop: { enabled: false, x: 0, y: 0, w: 1, h: 1 } }
        : s,
    );
  }, []);

  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const update = () =>
      setStageSize({ w: el.clientWidth, h: el.clientHeight });
    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, [source, showRender]);

  // How much of the recording a fixed export shape cuts away (cover-crop in the
  // worker's _fit_filter). The preview always shows the whole recording, so say it.
  const aspectCropPct = useMemo(() => {
    const ratio = EXPORT_ASPECTS.find((a) => a.value === spec?.aspect)?.ratio;
    if (!ratio || !videoAspect) return 0;
    return Math.round((1 - Math.min(ratio, videoAspect) / Math.max(ratio, videoAspect)) * 100);
  }, [spec?.aspect, videoAspect]);

  // Largest box of the video's aspect that fits the stage. With a backdrop on,
  // the outer frame pads 1.3% / 2.6% — percentage padding is relative to the
  // containing block's WIDTH, i.e. the stage width — so reserve that first.
  const frameSize = useMemo(() => {
    let { w, h } = stageSize;
    if (!w || !h) return { w: 0, h: 0 };
    if (spec?.background?.enabled) {
      w -= 2 * 0.026 * stageSize.w;
      h -= 2 * 0.013 * stageSize.w;
    }
    const fitW = Math.max(0, Math.min(w, h * videoAspect));
    return { w: Math.floor(fitW), h: Math.floor(fitW / videoAspect) };
  }, [stageSize, videoAspect, spec?.background?.enabled]);
  // the whole frame's width (video + backdrop padding) — the playback bar matches it
  const frameOuterW = frameSize.w
    ? Math.round(frameSize.w + (spec?.background?.enabled ? 2 * 0.026 * stageSize.w : 0))
    : 0;

  const addElement = useCallback(
    (type: EditElement["type"], mediaKey?: string) => {
      const el: EditElement =
        type === "text"
          ? {
            id: `el_${Date.now()}`,
            type,
            x: 0.1,
            y: 0.08,
            w: 0.5,
            h: 0.12,
            text: "Your text",
            color: "#111827",
            size: 0.07,
          }
          : type === "box"
            ? {
              id: `el_${Date.now()}`,
              type,
              x: 0.35,
              y: 0.35,
              w: 0.3,
              h: 0.2,
              color: "#1E8F8E",
            }
            : {
              id: `el_${Date.now()}`,
              type,
              x: 0.35,
              y: 0.35,
              w: 0.25,
              h: 0.25,
              media_key: mediaKey,
            };
      setSpec((s) => (s ? { ...s, elements: [...(s.elements ?? []), el] } : s));
      setSelEl(el.id);
    },
    [],
  );
  const updateElement = useCallback(
    (elId: string, patch: Partial<EditElement>) =>
      setSpec((s) =>
        s
          ? {
            ...s,
            elements: (s.elements ?? []).map((e) =>
              e.id === elId ? { ...e, ...patch } : e,
            ),
          }
          : s,
      ),
    [],
  );
  const deleteElement = useCallback((elId: string) => {
    setSelEl(null);
    setSpec((s) =>
      s
        ? { ...s, elements: (s.elements ?? []).filter((e) => e.id !== elId) }
        : s,
    );
  }, []);

  const undo = useCallback(() => {
    if (!past.current.length) return;
    const prev = past.current.pop()!;
    if (baseline.current) future.current.push(baseline.current);
    skipHist.current = true;
    baseline.current = prev;
    setSpec(prev);
    setEditIdx(null);
    refreshHist();
  }, [refreshHist]);

  const redo = useCallback(() => {
    if (!future.current.length) return;
    const next = future.current.pop()!;
    if (baseline.current) past.current.push(baseline.current);
    skipHist.current = true;
    baseline.current = next;
    setSpec(next);
    setEditIdx(null);
    refreshHist();
  }, [refreshHist]);

  // keyboard: ⌘/Ctrl+Z undo, ⌘/Ctrl+Shift+Z or Ctrl+Y redo
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      if (!mod) return;
      // inside a text field ⌘Z is the browser's own text undo, not the editor's
      if (isTyping(e.target)) return;
      const k = e.key.toLowerCase();
      if (k === "z" && !e.shiftKey) {
        e.preventDefault();
        undo();
      } else if ((k === "z" && e.shiftKey) || k === "y") {
        e.preventDefault();
        redo();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [undo, redo]);

  // Source time (seconds) where word `wi` of a scene is spoken — exact when the
  // script is still verbatim, else estimated by position within the window.
  const wordSec = useCallback(
    (seg: EditSegment, wi: number) => wordSourceMs(seg, wi, transcriptWords) / 1000,
    [transcriptWords],
  );

  // Split a scene at the playhead into two scenes. The words are divided by
  // where the playhead sits in the window; the exact variant is splitAtWord.
  const splitSegment = useCallback((idx: number, atMs: number) => {
    setSpec((s) => {
      if (!s || !s.segments[idx]) return s;
      return splitAt(s, idx, atMs, proportionalWordIndex(s.segments[idx], atMs));
    });
  }, []);

  // Split a scene right before word `wi`: the tail of the script moves to a new
  // scene whose footage starts where that word was spoken, so voice and video
  // line up on both sides instead of by estimate.
  const splitAtWord = useCallback(
    (idx: number, wi: number) => {
      setSpec((s) => {
        if (!s || !s.segments[idx]) return s;
        const seg = s.segments[idx];
        if (wi <= 0 || wi >= seg.words.length) return s;
        return splitAt(s, idx, wordSourceMs(seg, wi, transcriptWords), wi);
      });
    },
    [transcriptWords],
  );

  // Merge scene `idx` with the one after it — the repair for a sentence the
  // pipeline cut in two at a click or a pause. Keeps the first scene's id, so
  // only the merged clip re-renders. The only UI entry point is the ⤒ button
  // on a script row, which calls this with `i - 1`: "merge this scene into the
  // previous one". (A Trim-toolbar Merge was removed — two buttons with
  // different directions confused people.)
  const mergeSegment = useCallback((idx: number) => {
    setEditIdx(null);
    setSpec((s) => (s ? mergeWithNext(s, idx) : s));
  }, []);

  // AI rewrite: polish one line, or the whole script, via Claude.
  async function rewriteAll(
    instruction?: string,
    mode: "all" | "enhance" = "all",
  ) {
    if (!spec || rewriting !== null) return;
    setRewriting(mode);
    setError(null);
    try {
      const targets = spec.segments
        .map((s, i) => ({ i, t: eff(s) }))
        .filter((x) => x.t.trim());
      if (!targets.length) return;
      const { lines: out, unchanged } = await rewriteLines(
        id,
        targets.map((x) => x.t),
        instruction ?? TONE_INSTR[tone],
      );
      if (unchanged > 0)
        setError(
          `Rewrote ${targets.length - unchanged} of ${targets.length} lines — the AI was busy, ` +
            `so ${unchanged} kept their old text. Run it again to finish them.`,
        );
      setSpec((s) => {
        if (!s) return s;
        const segs = [...s.segments];
        targets.forEach((x, k) => {
          segs[x.i] = {
            ...segs[x.i],
            words: tokenize(out[k] || x.t),
            removed: [],
          };
        });
        return { ...s, segments: segs };
      });
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    } finally {
      setRewriting(null);
    }
  }

  // One-click enhance: tighten the whole script + turn on captions. Left
  // unsaved on purpose — the Discard / Keep changes bar is the way out of it,
  // Remove an uploaded (or generated) script with no confirmation: clear it on
  // the server, wait for the re-analysis it triggers to publish a newer graph
  // version, then reload so the editor picks up the rebuilt scenes.
  async function removeUploadedScript() {
    if (!sessionId || rewriting !== null) return;
    setRewriting("remove");
    setError(null);
    try {
      const before = (await getSessionStatus(sessionId)).latest_version ?? 0;
      await setSessionScript(sessionId, "");
      for (;;) {
        await new Promise((r) => setTimeout(r, 2500));
        const s = await getSessionStatus(sessionId).catch(() => null);
        if (!s || (s.latest_version ?? 0) <= before) continue;
        if (s.status === "ready") {
          window.location.reload();
          return;
        }
        if (s.status === "error") throw new Error("Processing failed — the previous scenes are unchanged.");
      }
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
      setRewriting(null);
    }
  }

  // so the voice is only rebuilt when you accept the rewrite.
  async function enhance() {
    if (!spec) return;
    setSpec((s) => (s ? { ...s, captions: { enabled: true } } : s));
    await rewriteAll(ENHANCE_INSTR, "enhance");
  }

  // Generate narration for scenes with none (using scene targets + the rest as
  // context) — the per-scene path. The whole-recording path lives in
  // GenerateScriptModal (a server job that rebuilds the scenes).
  async function genScript(fillEmptyOnly: boolean, brief: string, mode: ScriptMode = "fit") {
    if (!spec || rewriting !== null) return;
    setRewriting("gen");
    setError(null);
    try {
      // A voiced recording keeps the text-only Generate it always had. Only a
      // recording with no narration at all sends its frames, so the model can
      // narrate what is on screen instead of a "Screen 3" placeholder label.
      const silent = spec.segments.every((s) => !eff(s).trim());
      // A skipped block is cut from the video: the model is not shown it and
      // writes nothing for it (its narration, if any, stays as it was).
      const kept = spec.segments.filter((s) => !s.skipped);
      if (kept.length === 0) return;
      const scenes = kept.map((s) => ({
        target: s.target ?? "",
        action: s.action ?? "",
        narration: eff(s),
        screenshot: silent ? s.screenshot ?? null : null,
        // "fit": on-screen duration, and the hard word cap it allows at this
        // project's voice speed × pace — a longer line would freeze the last
        // frame while the voice finishes (the API enforces the cap).
        // "free": no cap; the API then leaves the lines as written.
        ...(mode === "fit"
          ? {
              seconds: Math.max(1, Math.round((s.source_end_ms - s.source_start_ms) / 1000)),
              max_words: sceneWordBudget(
                (s.source_end_ms - s.source_start_ms) / 1000,
                (spec.voice.speed || 1) * Math.min(1.5, Math.max(1, spec.pace ?? 1)),
              ),
            }
          : {}),
      }));
      const lines = await generateScript(
        id,
        scenes,
        spec.title,
        // the author's brief gives the model the why and the audience; the
        // scenes only say what happens on screen
        `${TONE_INSTR[tone]}\n\nAbout this video (from the author — follow it): ${brief}`,
      );
      // every line came back empty: the scenes are too short to carry a word
      // (the API trims to each scene's budget) — say so rather than fill nothing
      if (lines.every((l) => !l.trim())) {
        setError(
          "These scenes are too short to narrate — each needs at least ~1.5 s on screen. Merge scenes, or re-analyse the recording.",
        );
        return;
      }
      const lineFor = new Map(kept.map((s, i) => [s.step_id, lines[i] ?? ""]));
      setSpec((s) => {
        if (!s) return s;
        const segs = s.segments.map((seg) => {
          if (!lineFor.has(seg.step_id)) return seg; // skipped: not sent
          if (fillEmptyOnly && eff(seg).trim()) return seg; // keep existing narration
          return { ...seg, words: tokenize(lineFor.get(seg.step_id) || eff(seg)), removed: [] };
        });
        return { ...s, segments: segs };
      });
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    } finally {
      setRewriting(null);
    }
  }

  // AI zoom: Claude picks which scenes to zoom and how much (keeps position).
  async function aiZooms() {
    if (!spec || zoomBusy) return;
    setZoomBusy(true);
    setError(null);
    try {
      const scenes = spec.segments.map((s) => ({
        target: s.target ?? "",
        action: s.action ?? "",
        narration: eff(s),
      }));
      const { zooms: zs, source } = await suggestZooms(id, scenes);
      setZoomNote(
        source === "rules"
          ? "Zooms suggested by rules (clicks and typing on specific elements) — the AI was unavailable or too slow."
          : source === "mixed"
            ? "Most zooms are AI-picked; a few scenes the AI didn't answer in time use rule-based picks."
            : null,
      );
      setSpec((s) => {
        if (!s) return s;
        const segs = s.segments.map((seg, i) =>
          zs[i]
            ? {
              ...seg,
              zoom: { ...seg.zoom, enabled: zs[i].zoom, scale: zs[i].scale },
            }
            : seg,
        );
        return { ...s, segments: segs };
      });
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    } finally {
      setZoomBusy(false);
    }
  }

  async function rewriteOne(i: number, instruction?: string) {
    if (!spec || rewriting !== null) return;
    const t = eff(spec.segments[i]);
    if (!t.trim()) return;
    setRewriting(i);
    setError(null);
    try {
      const { lines: out } = await rewriteLines(id, [t], instruction ?? TONE_INSTR[tone]);
      setSegText(i, out[0] || t);
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    } finally {
      setRewriting(null);
    }
  }

  /** Returns whether the save went through, so "Save and leave" can wait on it. */
  async function save(): Promise<boolean> {
    if (!spec) return false;
    setSaving(true);
    try {
      const v = await patchVideo(id, spec);
      setSpec(v.edit_spec);
      setSavedSpec(v.edit_spec);
      setSavedAt(new Date());
      setError(null);
      return true;
    } catch (e) {
      setError(String(e));
      return false;
    } finally {
      setSaving(false);
    }
  }

  async function saveAndLeave() {
    if (await save()) leaveGuard.leave();
    else leaveGuard.stay(); // keep the user here so they can see the error banner
  }

  async function discardAndLeave() {
    await discard();
    leaveGuard.leave();
  }

  async function discard() {
    if (!savedSpec) return;
    setSpec(savedSpec);
    setEditIdx(null);
    try {
      await patchVideo(id, savedSpec);
    } catch {
      /* non-fatal */
    }
    if (!savedSpec.voice.use_original) setVoiceNonce((n) => n + 1);
  }

  async function refreshVoice() {
    if (!spec) return;
    await save();
    setVoiceNonce((n) => n + 1);
  }

  async function doRender() {
    if (!spec) return;
    setRendering(true);
    setRender(null); // or the generate view would show the previous video until the new job lands
    setGenView(true);
    try {
      await patchVideo(id, spec);
      const specAtRender = JSON.stringify(spec);
      const job = await renderVideo(id);
      setRender(job);
      pollRef.current = setInterval(async () => {
        const r = await getRender(job.id);
        setRender(r);
        if (r.status === "done" || r.status === "error" || r.status === "cancelled") {
          if (pollRef.current) clearInterval(pollRef.current);
          setRendering(false);
          if (r.status === "done") {
            // The renderer persists its auto-added zooms into the spec — pull them
            // in so the Zoom tab shows them for tweaking. Skip the live spec if the
            // user kept editing while the render ran (their edits win).
            try {
              const v = await getVideo(id);
              if (v?.edit_spec) {
                setSavedSpec(v.edit_spec);
                if (JSON.stringify(baseline.current) === specAtRender) {
                  skipHist.current = true;
                  setSpec(v.edit_spec);
                }
              }
            } catch {
              /* non-fatal — reopening the editor shows them */
            }
          }
        }
      }, 2000);
    } catch (e) {
      setError(String(e));
      setRendering(false);
      setGenView(false);
    }
  }

  async function stopRender() {
    if (!render || !["pending", "running"].includes(render.status)) return;
    try {
      const r = await cancelRender(render.id);
      setRender(r);
      if (r.status === "cancelled") {
        if (pollRef.current) clearInterval(pollRef.current);
        setRendering(false);
      } // "cancelling": the poll picks up "cancelled" once the worker stops
    } catch (e) {
      setError(String(e));
    }
  }

  // A seek that arrived while the video was still landing the previous one:
  // applied from onSeeked. Assigning currentTime mid-seek restarts the decode
  // (keyframes are seconds apart), so a fast drag would otherwise stutter.
  const seekPending = useRef<number | null>(null);
  function seekTo(seconds: number) {
    const v = videoRef.current;
    const target = Math.max(0, Math.min(seconds, dur || seconds));
    // the playhead / seek bar follow the pointer at once; the picture catches up
    setCur(target);
    if (v) {
      if (v.seeking) seekPending.current = target;
      else v.currentTime = target;
    }
    // Move audio in the same call (not via the 'seeked' event, whose timing vs.
    // the conductor's next tick isn't guaranteed) so a mid-playback scrub lands
    // exactly where the user dragged instead of the conductor snapping video
    // back to audio's stale pre-scrub position on its next frame.
    if (aiVoiceActive && audioRef.current) {
      audioRef.current.currentTime = liveTimeline
        ? srcToOutMs(target * 1000, liveTimeline) / 1000
        : target;
    }
  }
  function playFrom(seconds: number) {
    seekTo(seconds);
    if (!holdPlay) void videoRef.current?.play();
  }
  // A user-initiated pause. Drops `playing` synchronously instead of waiting for
  // the video's 'pause' event: Chrome queues that event as a task, so the
  // conductor's next animation frame could run first, see a paused video and
  // resume it — the pause never stuck and the resync glitched the picture.
  // React flushes this state change (and the conductor effect's cleanup) before
  // the handler returns, so no frame can fire in between.
  function pausePlayback() {
    setPlaying(false);
    audioRef.current?.pause();
    videoRef.current?.pause();
  }
  function togglePlay() {
    const v = videoRef.current;
    if (!v) return;
    // Decide from the editor's `playing`, not `v.paused`: while the conductor
    // holds a scene's last frame (narration longer than its footage) the video
    // element IS paused although playback is on — the voice is the clock. Read
    // there, v.paused turned the Pause button into Play, so the first click
    // resumed the frozen frame and the line kept advancing; only a second
    // click paused.
    if (playing) pausePlayback();
    else if (!holdPlay) void v.play().catch(() => { });
  }
  function fullscreen() {
    void frameRef.current?.requestFullscreen?.();
  }

  const voiceIdx =
    spec && voiceSegId ? spec.segments.findIndex((s) => s.step_id === voiceSegId) : -1;
  const activeIdx = !spec
    ? -1
    : voiceIdx >= 0
      ? voiceIdx // the voice is speaking this scene right now
      : spec.segments.findIndex(
        (s) =>
          cur * 1000 >= s.source_start_ms &&
          cur * 1000 < Math.max(s.source_end_ms, s.source_start_ms + 300),
      );

  useEffect(() => {
    if (playing && tab === "Script")
      activeRef.current?.scrollIntoView({ block: "nearest" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeIdx, playing, tab]);

  // the inspector follows the playhead; a click elsewhere selects directly
  useEffect(() => {
    if (activeIdx >= 0) setSelIdx(activeIdx);
  }, [activeIdx]);
  // one filmstrip feeds the scene cards, the inspector and the Video track
  const frames = useFilmstrip(source, 24);
  const segCount = spec?.segments.length ?? 0;
  const sel = Math.min(selIdx, Math.max(0, segCount - 1));

  // Editor shortcuts (ignored while typing): Space play/pause, ←/→ seek 1s
  // (Shift 5s), S split at the playhead, Delete removes the selected scene,
  // ⌘S keeps changes. A ref so the listener always sees the latest state.
  const keyRef = useRef<(e: KeyboardEvent) => void>(() => {});
  keyRef.current = (e: KeyboardEvent) => {
    if (!spec) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      if (dirty && !saving) void save();
      return;
    }
    if (isTyping(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === " ") {
      e.preventDefault();
      togglePlay();
    } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      const step = (e.shiftKey ? 5 : 1) * (e.key === "ArrowLeft" ? -1 : 1);
      seekTo(Math.max(0, Math.min(dur || 0, cur + step)));
    } else if (e.key.toLowerCase() === "s" && activeIdx >= 0) {
      e.preventDefault();
      splitSegment(activeIdx, cur * 1000);
    } else if ((e.key === "Delete" || e.key === "Backspace") && spec.segments[sel]) {
      e.preventDefault();
      deleteSegment(sel);
    }
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => keyRef.current(e);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  if (!spec) {
    return (
      <main className="mx-auto max-w-4xl px-6 py-12">
        <Link href={`/projects/${id}`} className="btn btn-ghost btn-sm -ml-2">
          ← Project
        </Link>
        <div className="card mt-6 p-6 text-sm text-[var(--text-2)]">
          {error ??
            "No video yet — process a capture into a Workflow Graph first."}
        </div>
      </main>
    );
  }

  const activeSeg = activeIdx >= 0 ? spec.segments[activeIdx] : null;
  // Which zoom is live at the playhead? A standalone timeline zoom wins over
  // the scene's own zoom; a scene zoom with a time window only runs inside it —
  // paused or playing, so the preview always matches the render (aiming still
  // works: selecting a zoom card seeks into its window). Outside the Zoom tab
  // a paused player stays unzoomed, as before.
  const tlz = activeTimelineZoom(spec, cur * 1000);
  const zWin = activeSeg?.zoom;
  const inZoomWindow =
    !zWin ||
    (zWin.end_ms ?? 0) <= (zWin.start_ms ?? 0) ||
    (cur * 1000 >= zWin.start_ms! && cur * 1000 < zWin.end_ms!);
  const segZoomOn =
    !!activeSeg?.zoom.enabled && (playing || insp === "Effects") && inZoomWindow;
  const zoomSrc =
    playing || insp === "Effects"
      ? (tlz ?? (segZoomOn ? activeSeg!.zoom : null))
      : null;
  const zoomOn = !!zoomSrc;
  const zoomSpeed = zoomSrc?.speed ?? 3;
  const captionText = spec.captions.enabled && activeSeg ? eff(activeSeg) : "";

  // Backdrop behind the recording (inset), mirrored by the renderer.
  const bgOn = !!spec.background?.enabled;
  const bgCss =
    BG_PRESETS.find((p) => p.id === spec.background?.style)?.css ??
    BG_PRESETS[0].css;
  // Crop reframe: actually show the cropped region filling the frame (the render
  // does the same), not just a dimmed outline. Multi-range crops — the playhead
  // picks which region is in effect (legacy single crop folded in).
  const crops = cropList(spec);
  const cr = activeCrop(crops, cur * 1000);
  // clamp so x+w / y+h can never exceed the frame — an out-of-bounds region makes
  // the origin math point at the wrong area entirely
  const cw = Math.min(1, Math.max(0.05, cr?.w ?? 1));
  const ch = Math.min(1, Math.max(0.05, cr?.h ?? 1));
  const cx = Math.min(Math.max(0, cr?.x ?? 0), 1 - cw);
  const cy = Math.min(Math.max(0, cr?.y ?? 0), 1 - ch);
  const cropOn = !!cr && (cw < 0.999 || ch < 0.999 || cx > 0.001 || cy > 0.001);
  // Show the region WHOLE: uniform scale so it fits inside the frame (letterboxed
  // in black, same as the render), about the region center, then shift that
  // center to the middle of the frame. Everything outside the region is clipped.
  const cropScale = Math.min(1 / cw, 1 / ch);
  // While actively editing a crop region AND the playhead is inside it, show the
  // full raw frame instead of the reframed preview so the box can be dragged
  // against the whole source. Outside its window the normal preview applies.
  // The region being edited follows the playhead: the selected one while the
  // playhead is inside it, else whichever region is in effect there — so every
  // crop gets the same box-on-raw-frame view, not just the last one clicked.
  const atMs = cur * 1000;
  const firstActiveCrop = crops.findIndex((c) => cropActive(c, atMs));
  const cropEditIdx =
    crops[cropSel] && cropActive(crops[cropSel], atMs)
      ? cropSel
      : firstActiveCrop >= 0
        ? firstActiveCrop
        : cropSel;
  const editingCropHere =
    activeTool === "crop" && !!crops[cropEditIdx] && cropActive(crops[cropEditIdx], atMs);
  const cropReframed = cropOn && !editingCropHere;
  // Reframe geometry in plain pixels — no clip-path / CSS transforms on the
  // video (those left black compositor artefacts along the window's edges): a
  // window the size of the fitted region, centred in the box, containing the
  // video scaled by cropScale and offset so the region's top-left sits at the
  // window's top-left. When not reframed the window IS the box.
  const reframe = (() => {
    const { w: fw, h: fh } = frameSize;
    const full = { left: 0, top: 0, width: fw, height: fh };
    if (!cropReframed || !fw || !fh) return { win: full, vid: full };
    const k = cropScale;
    const ww = cw * fw * k;
    const wh = ch * fh * k;
    return {
      win: { left: (fw - ww) / 2, top: (fh - wh) / 2, width: ww, height: wh },
      vid: { left: -cx * fw * k, top: -cy * fh * k, width: fw * k, height: fh * k },
    };
  })();
  // Zoom, applied to the reframe window exactly as the render applies it to
  // the output frame: origin-anchored at the aim point (smoothzoom.py). Aim
  // points are stored against the ORIGINAL frame; under a crop reframe the
  // render maps them into the fitted region and clamps them inside the frame
  // (render.py _remap_zoom_into_crop) — mirror that, else a point outside the
  // region drags a different part of the recording into view than the video.
  const zoomStyle: React.CSSProperties = (() => {
    const aim = zoomSrc ?? activeSeg?.zoom ?? null;
    const { w: fw, h: fh } = frameSize;
    if (!aim || !fw || !fh) {
      return { transform: "scale(1)", transformOrigin: "center" };
    }
    let ax = aim.cx;
    let ay = aim.cy;
    if (cropReframed) {
      const k = cropScale;
      ax = Math.min(1, Math.max(0, 0.5 + (aim.cx - (cx + cw / 2)) * k));
      ay = Math.min(1, Math.max(0, 0.5 + (aim.cy - (cy + ch / 2)) * k));
    }
    return {
      transform: zoomOn ? `scale(${zoomSrc!.scale})` : "scale(1)",
      transformOrigin: `${ax * fw - reframe.win.left}px ${ay * fh - reframe.win.top}px`,
      transition: `transform ${((6 - zoomSpeed) * 0.3).toFixed(2)}s ease`,
    };
  })();

  const totalMs =
    (dur ? dur * 1000 : 0) ||
    spec.segments.reduce((m, s) => Math.max(m, s.source_end_ms || 0), 0) ||
    1;
  // The transport (clock + seek bar) spans the KEPT recording: up to the end of
  // the last un-skipped scene, not the raw file, which runs on past whatever
  // was trimmed off the tail. Playback already stops there (see onTimeUpdate).
  const keptEndMs = spec.segments.reduce(
    (m, s) => (s.skipped ? m : Math.max(m, s.source_end_ms || 0)),
    0,
  );
  const editEnd = keptEndMs > 0 ? Math.min(dur || keptEndMs / 1000, keptEndMs / 1000) : dur;
  const query = q.trim().toLowerCase();

  const toolBtn =
    "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg px-2.5 text-[13px] font-medium text-[var(--text-2)] transition-colors hover:bg-[var(--hover)] hover:text-[var(--text)] disabled:cursor-not-allowed disabled:opacity-40";
  const toolOn = "bg-[var(--brand-soft)] text-[var(--brand)] hover:bg-[var(--brand-soft)] hover:text-[var(--brand)]";
  const selectCls =
    "h-8 rounded-lg border border-[var(--border)] bg-[var(--card)] px-2 text-xs text-[var(--text-2)] hover:border-[var(--border-strong)]";
  const tabCls = (on: boolean) =>
    `relative px-3 py-2.5 text-[13px] font-medium transition-colors ${on
      ? "text-[var(--brand)] after:absolute after:inset-x-2 after:bottom-0 after:h-0.5 after:rounded-full after:bg-[var(--brand)]"
      : "text-[var(--text-2)] hover:text-[var(--text)]"
    }`;
  const sceneActive = activeIdx >= 0;
  // ⏮ / ⏭: previous / next kept scene (⏮ mid-scene first returns to its start)
  const goScene = (d: -1 | 1) => {
    const now = cur * 1000;
    const kept = spec.segments.map((s, i) => ({ s, i })).filter((x) => !x.s.skipped);
    const to = d > 0
      ? kept.find((x) => x.s.source_start_ms > now + 50)
      : [...kept].reverse().find((x) => x.s.source_start_ms < now - 600);
    if (to) {
      setSelIdx(to.i);
      seekTo(to.s.source_start_ms / 1000);
    } else if (d < 0) seekTo(0);
  };
  const selectScene = (i: number) => {
    setSelIdx(i);
    setInsp("Scene");
    const s = spec.segments[i];
    if (s) seekTo(s.source_start_ms / 1000);
  };

  return (
    // The editor fills the whole viewport: the shared top bar and the footer
    // both stand aside on this route (lib/chrome.ts, Footer), so the preview
    // gets that height. While Trim/Crop is open the header folds away too.
    <div className="flex h-[100dvh] flex-col bg-[var(--bg)] text-[var(--text)]">
      {leaveGuard.pendingHref && (
        <UnsavedChangesDialog
          busy={saving}
          onSave={() => void saveAndLeave()}
          onDiscard={() => void discardAndLeave()}
          onStay={leaveGuard.stay}
        />
      )}
      {/* header: name + save state · history · output shape · share · export */}
      <header
        className={`${activeTool ? "hidden" : "flex"} h-14 shrink-0 items-center gap-3 border-b border-[var(--border)] bg-[var(--card)] px-3`}
      >
        <Link
          href={`/projects/${id}`}
          className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-xl leading-none text-[var(--text-2)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
          title="Back to project"
          aria-label="Back to project"
        >
          ←
        </Link>
        <div className="min-w-0 max-w-[340px]">
          <EditableTitle
            value={spec.title}
            label="Rename project"
            className="text-[16px] font-semibold tracking-tight text-[var(--text)]"
            onSave={async (name) => {
              // the server renames the project AND sets the video title;
              // mirror it in both copies so it is not shown as an unsaved edit
              await renameProject(id, name);
              setSpec((s) => (s ? { ...s, title: name } : s));
              setSavedSpec((s) => (s ? { ...s, title: name } : s));
            }}
          />
        </div>
        <span
          className={`hidden shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 text-xs md:inline-flex ${dirty ? "bg-amber-500/10 text-amber-600" : "text-[var(--text-3)]"}`}
        >
          {saving ? (
            <>
              <Spinner className="h-3 w-3" /> Saving…
            </>
          ) : dirty ? (
            <>
              <span className="h-1.5 w-1.5 rounded-full bg-amber-500" /> Unsaved changes
            </>
          ) : (
            <>
              <span className="text-emerald-500">✓</span>
              {savedAt
                ? `Saved ${savedAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
                : "All changes saved"}
            </>
          )}
        </span>

        <div className="ml-auto flex min-w-0 items-center gap-1.5">
          <button onClick={undo} disabled={!histState.canUndo} title="Undo (⌘Z)" aria-label="Undo" className={`${toolBtn} w-8 justify-center px-0 text-base`}>
            ↶
          </button>
          <button onClick={redo} disabled={!histState.canRedo} title="Redo (⌘⇧Z)" aria-label="Redo" className={`${toolBtn} w-8 justify-center px-0 text-base`}>
            ↷
          </button>
          <span className="mx-1 h-5 w-px bg-[var(--border)]" />
          <select
            value={spec.aspect ?? "16:9"}
            onChange={(e) => setSpec({ ...spec, aspect: e.target.value as ExportAspect })}
            title="Video shape — Recording shape keeps the whole recording. A fixed shape (16:9, 9:16, 1:1) crops whatever doesn't fit. Changing it re-exports every scene."
            className={selectCls}
          >
            {EXPORT_ASPECTS.map((a) => (
              <option key={a.value} value={a.value}>
                {a.label}
              </option>
            ))}
          </select>
          {aspectCropPct >= 1 && (
            <span
              className="hidden text-xs text-amber-500 xl:inline"
              title="The export cover-crops the recording to this shape. Choose Recording shape to keep the whole frame."
            >
              crops {aspectCropPct}%
            </span>
          )}
          <select
            value={spec.export?.resolution ?? "source"}
            onChange={(e) =>
              setSpec({
                ...spec,
                export: { quality: "high", ...spec.export, resolution: e.target.value as ExportResolution },
              })
            }
            title="Export resolution — the size of the final video. Match recording keeps the recording's own size (nothing stretched or shrunk). A bigger size can't add detail the recording never had. Changing it re-exports every scene."
            className={`${selectCls} hidden lg:block`}
          >
            {EXPORT_RESOLUTIONS.map((r) => (
              <option key={r.value} value={r.value}>
                {r.label}
              </option>
            ))}
          </select>
          <span className="mx-1 h-5 w-px bg-[var(--border)]" />
          {aiVideo && (
            <Link href={`/ask-ai?p=${id}`} className={toolBtn} title="Change this video by chatting with AI">
              ✨ Edit with AI
            </Link>
          )}
          <Link href={`/projects/${id}/document`} className={toolBtn} title="The step-by-step document for this project">
            Document
          </Link>
          <ProjectAccess projectId={id} kind="video" share={false} />
          {!rendering && !showRender && render?.status === "done" && render.output_key && (
            <button
              onClick={() => setGenView(true)}
              title="View or download the last generated video"
              className="btn btn-secondary btn-sm"
            >
              ▶ Last export
            </button>
          )}
          {rendering && render && ["pending", "running"].includes(render.status) && (
            <button
              onClick={() => void stopRender()}
              className="btn btn-ghost btn-sm text-red-500"
              title="Stop this export. Scenes already finished are kept for next time."
            >
              ✕ Cancel
            </button>
          )}
          <button onClick={doRender} disabled={rendering} className="btn btn-primary btn-sm whitespace-nowrap">
            {rendering ? (
              <>
                <Spinner /> {render?.status === "cancelling" ? "Stopping…" : `Exporting${typeof render?.progress === "number" ? ` ${Math.round(render.progress * 100)}%` : "…"}`}
              </>
            ) : (
              "⤴ Export video"
            )}
          </button>
        </div>
      </header>

      {/* action bar: AI and project-wide actions, then save state on the right */}
      <div className="flex h-12 shrink-0 items-center gap-1 overflow-x-auto border-b border-[var(--border)] bg-[var(--card)] px-3">
        <Menu
          className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-[var(--brand)]/40 bg-[var(--brand-soft)] px-3 text-[13px] font-semibold text-[var(--brand)] hover:bg-[var(--brand)]/15 disabled:opacity-50"
          disabled={rewriting !== null}
          trigger={
            <>
              {rewriting === "all" || rewriting === "enhance" || rewriting === "gen" ? <Spinner className="h-3.5 w-3.5" /> : "✨"} AI Assist
              <span className="text-[10px]">▾</span>
            </>
          }
          items={[
            { label: "Tighten the whole script", hint: "Remove filler and hedging, keep it demo-ready", icon: "✨", onClick: () => void enhance() },
            ...TONES.map((t) => ({
              label: `Rewrite all — ${t}`,
              icon: "✎",
              onClick: () => {
                setTone(t);
                void rewriteAll(TONE_INSTR[t]);
              },
            })),
            "divider" as const,
            { label: "Write lines for empty scenes", hint: "Looks at each scene's frame", icon: "✍", onClick: () => setGenAsk({ fillEmptyOnly: true }) },
            { label: "Suggest zooms", hint: "Zoom in where the action is", icon: "⛶", onClick: () => { setInsp("Effects"); void aiZooms(); }, disabled: zoomBusy },
          ]}
        />
        <span className="mx-1.5 h-5 w-px shrink-0 bg-[var(--border)]" />
        <button onClick={() => setGenAsk({ fillEmptyOnly: true })} disabled={rewriting !== null} className={toolBtn} title="Write narration with AI">
          ✍ Generate Script
        </button>
        <button onClick={() => setShowApplyScript(true)} disabled={!sessionId || rewriting !== null} className={toolBtn} title="Use a written script — the recording is re-analysed and the scenes rebuilt around it">
          📄 Apply Script
        </button>
        <button onClick={() => setTab("Media")} className={`${toolBtn} ${tab === "Media" ? toolOn : ""}`} title="Logos, images, clips, title cards and music">
          🖼 Import Media
        </button>
        <button
          onClick={() => setSpec({ ...spec, captions: { enabled: !spec.captions.enabled } })}
          className={`${toolBtn} ${spec.captions.enabled ? toolOn : ""}`}
          title={spec.captions.enabled ? "Captions are on — click to turn off" : "Burn the narration in as captions"}
          aria-pressed={spec.captions.enabled}
        >
          <span className="rounded border border-current px-0.5 text-[9px] font-bold leading-tight">CC</span> Auto Captions
        </button>
        <button onClick={() => setInsp("Voice")} className={`${toolBtn} ${insp === "Voice" ? toolOn : ""}`} title="Choose the AI voice">
          🎤 Voice
        </button>
        <select
          value={String(spec.pace ?? 1.0)}
          onChange={(e) => setSpec({ ...spec, pace: Number(e.target.value) })}
          title="Video pace — the same tempo for every scene. A single scene's speed is in the Scene inspector."
          className={`${selectCls} ml-1 shrink-0`}
        >
          {[1, 1.1, 1.25, 1.5].map((p) => (
            <option key={p} value={p}>
              {p}× pace
            </option>
          ))}
        </select>

        <div className="ml-auto flex shrink-0 items-center gap-2 pl-3">
          {!useOriginal && voiceStale && (
            <button onClick={refreshVoice} disabled={saving || voiceLoading} className="btn btn-secondary btn-sm" title="Your edits change the narration — rebuild the preview voice">
              {voiceLoading ? (
                <>
                  <Spinner /> Voice…
                </>
              ) : (
                "↻ Refresh voice"
              )}
            </button>
          )}
          {dirty && (
            <>
              <button onClick={discard} disabled={saving} className="btn btn-ghost btn-sm">
                Discard
              </button>
              <button onClick={() => void save()} disabled={saving} className="btn btn-primary btn-sm" title="Save your edits (⌘S)">
                {saving ? "Saving…" : "Keep changes"}
              </button>
            </>
          )}
        </div>
      </div>

      {error && (
        <p className="mx-6 mt-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-600">
          {error}
        </p>
      )}

      {/* The generate screen: full-screen over the editor from the click on. While
          rendering it shows progress; once done, the video with Download and Share;
          on error, the error. "Back to editor" is the only way out once it ends.
          Sits under the feedback popup (z-70), which is asked during this wait. */}
      {genView && (
        <div className="fixed inset-0 z-[60] flex flex-col bg-[var(--bg)]">
          <div className="flex items-center gap-3 border-b border-[var(--border)] px-6 py-3">
            <h2 className="min-w-0 flex-1 truncate text-[15px] font-semibold text-[var(--text)]">
              {spec.title || "Video"}
            </h2>
            {!rendering && (
              <button
                onClick={() => setGenView(false)}
                className="btn btn-secondary px-4 py-2 text-[15px] font-semibold"
              >
                ← Back to editor
              </button>
            )}
            {rendering && render && ["pending", "running", "cancelling"].includes(render.status) && (
              <button
                onClick={() => void stopRender()}
                disabled={render.status === "cancelling"}
                title="Stop this export. Scenes already finished are kept for next time."
                className="btn btn-ghost btn-sm text-red-500"
              >
                {render.status === "cancelling" ? "Stopping…" : "✕ Cancel"}
              </button>
            )}
          </div>

          <div className="flex min-h-0 flex-1 flex-col items-center justify-center overflow-auto p-6">
            {render?.status === "done" && render.output_key ? (
              <div className="w-full max-w-5xl">
                <video
                  src={mediaUrl(render.output_key)}
                  controls
                  className="max-h-[70vh] w-full rounded-2xl bg-black shadow-lg"
                />
                <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
                  <button
                    onClick={() => downloadMedia(render.output_key!, `${render.output_key!.split("/").pop()}`)}
                    className="btn btn-primary btn-sm"
                  >
                    ↓ Download
                  </button>
                  <div className="relative">
                    <ShareButton projectId={id} kind="video" />
                  </div>
                </div>
              </div>
            ) : render?.status === "error" && !rendering ? (
              <div className="w-full max-w-md text-center">
                <h3 className="text-lg font-semibold text-[var(--text)]">The video could not be generated</h3>
                <p className="mt-2 break-words text-sm text-red-500">
                  {(render.error_json as { message?: string } | null)?.message ?? JSON.stringify(render.error_json)}
                </p>
                <button
                  onClick={() => setGenView(false)}
                  className="btn btn-secondary mt-5 px-4 py-2 text-[15px] font-semibold"
                >
                  ← Back to editor
                </button>
              </div>
            ) : render?.status === "cancelled" && !rendering ? (
              <p role="status" className="text-lg font-semibold text-[var(--text)]">Export cancelled.</p>
            ) : (
              <div role="status" aria-live="polite" className="w-full max-w-md text-center">
                <Spinner className="mx-auto h-8 w-8 text-[var(--brand)]" />
                <h3 className="mt-4 text-lg font-semibold text-[var(--text)]">Generating your video…</h3>
                <p className="mt-1 truncate text-sm text-[var(--text-2)]">
                  {render?.message || (render?.status === "pending" ? "Waiting for a worker…" : "Starting…")}
                </p>
                <div className="mt-5 flex items-center gap-3">
                  <ProgressBar
                    value={!render || render.status === "pending" ? null : render.progress ?? null}
                    className="flex-1"
                  />
                  {typeof render?.progress === "number" && (
                    <span className="w-10 text-right font-mono text-[13px] font-semibold text-[var(--text)]">
                      {Math.round(render.progress * 100)}%
                    </span>
                  )}
                </div>
                <p className="mt-4 text-[12px] text-[var(--text-3)]">
                  Only changed scenes are re-rendered, so this is quicker after small edits.
                </p>
              </div>
            )}
          </div>
        </div>
      )}

      {showApplyScript && sessionId && (
        <ApplyScriptModal
          sessionId={sessionId}
          onClose={() => setShowApplyScript(false)}
          // the new graph version is served by GET /video (edits migrate there),
          // so a plain reload picks up the rebuilt scenes
          onApplied={() => window.location.reload()}
        />
      )}
      {genAsk && (
        <GenerateScriptModal
          projectId={id}
          sessionId={sessionId}
          instruction={TONE_INSTR[tone]}
          onClose={() => setGenAsk(null)}
          onGenerate={(brief, mode) => {
            const { fillEmptyOnly } = genAsk;
            setGenAsk(null);
            void genScript(fillEmptyOnly, brief, mode);
          }}
          // the new graph version is served by GET /video, so a plain reload
          // picks up the rebuilt scenes (same as Apply script)
          onApplied={() => window.location.reload()}
        />
      )}

      {/* body: scenes · script · media | preview | inspector */}
      <div className="flex min-h-0 flex-1">
        {/* LEFT — what the video is made of */}
        {/* hidden, not unmounted, when collapsed: the open tab keeps its state */}
        <aside
          className={`${panelOpen ? "flex" : "hidden"} relative shrink-0 flex-col border-r border-[var(--border)] bg-[var(--card)] ${
            panelW ? "" : "w-[250px] xl:w-[264px]"
          }`}
          style={panelW ? { width: panelW } : undefined}
        >
          {/* drag the right edge to resize; double-click resets */}
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize panel"
            title="Drag to resize · double-click to reset"
            onPointerDown={startPanelResize}
            onDoubleClick={() => savePanelW(null)}
            className="absolute -right-1 top-0 z-20 h-full w-2 cursor-col-resize hover:bg-[#1E8F8E]/30 active:bg-[#1E8F8E]/50"
          />
          <nav className="flex items-center gap-1 border-b border-[var(--border)] px-2">
            {SIDE_TABS.map((t) => (
              <button key={t} onClick={() => setTab(t)} className={tabCls(tab === t)}>
                {t}
              </button>
            ))}
            <button
              onClick={() => setPanelOpen(false)}
              title="Hide this panel to make the preview bigger"
              aria-label="Hide panel"
              className="btn btn-ghost btn-sm ml-auto h-8 w-8 p-0 text-[var(--text-3)] hover:text-[var(--text)]"
            >
              <IconChevronLeft width={16} height={16} />
            </button>
          </nav>

          {tab === "Scenes" ? (
            <SceneList
              spec={spec}
              frames={frames}
              timeline={liveTimeline}
              selIdx={sel}
              playingIdx={playing ? activeIdx : -1}
              totalSec={(liveTimeline?.total_duration_ms ?? estimateOutputMs(spec)) / 1000}
              onSelect={selectScene}
              onAdd={() => {
                addSegment();
                setTab("Script");
              }}
              onEditScript={(i) => {
                setTab("Script");
                setEditIdx(i);
              }}
              onDuplicate={duplicateSegment}
              onSkip={toggleSkip}
              onMerge={(i) => mergeSegment(i - 1)}
              onDelete={deleteSegment}
            />
          ) : (
          <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
            {tab === "Script" && (
              <>
                {(() => {
                  // One notice at the top; the affected scenes carry a ⚠ icon.
                  const fit = scriptFit(spec);
                  const n = spec.segments.filter((s) => sceneOverrun(s, spec)).length;
                  if (!n) return null;
                  const whole = fit.words > fit.budget;
                  return (
                    <p className="rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
                      <strong>
                        {whole
                          ? `Script too long for this recording: ${fit.words} words, but the footage carries about ${fit.budget}.`
                          : `${n} scene${n === 1 ? "" : "s"} ${n === 1 ? "has" : "have"} more script than footage.`}
                      </strong>{" "}
                      The picture freezes while the voice finishes on scenes marked ⚠. Shorten those
                      lines, merge a scene with a neighbour for more footage, or raise the voice speed.
                    </p>
                  );
                })()}
                {narrationPrompt && spec.segments.every((s) => !eff(s).trim()) && (
                  <div className="rounded-xl border border-[#1E8F8E]/30 bg-[#1E8F8E]/5 px-4 py-3">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <p className="text-sm font-semibold text-[var(--text)]">No narration found</p>
                        <p className="mt-0.5 text-xs text-[var(--text-2)]">
                          This recording has no voiceover. How would you like to add one?
                        </p>
                      </div>
                      <button
                        onClick={() => setNarrationPrompt(false)}
                        title="I'll write it myself"
                        className="rounded-lg p-1 text-[var(--text-3)] hover:bg-[var(--hover)]"
                      >
                        ✕
                      </button>
                    </div>
                    <div className="mt-3 flex flex-wrap gap-2">
                      <button
                        onClick={() => setGenAsk({ fillEmptyOnly: true })}
                        disabled={rewriting !== null}
                        title="The AI looks at each scene's frame and writes one line per scene"
                        className="btn btn-primary btn-sm"
                      >
                        {rewriting === "gen" ? (
                          <>
                            <Spinner /> Writing…
                          </>
                        ) : (
                          "✨ Generate script"
                        )}
                      </button>
                      <button
                        onClick={() => setShowApplyScript(true)}
                        disabled={!sessionId || rewriting !== null}
                        title="Paste or load your own script; the recording is re-analysed with it"
                        className="btn btn-secondary btn-sm"
                      >
                        📄 Upload script
                      </button>
                    </div>
                  </div>
                )}
                <div className="space-y-2">
                  <div className="relative">
                    <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-3)]">
                      ⌕
                    </span>
                    <input
                      value={q}
                      onChange={(e) => setQ(e.target.value)}
                      placeholder="Search script…"
                      className="input pl-8"
                    />
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <select
                      value={tone}
                      onChange={(e) => setTone(e.target.value as Tone)}
                      title="Tone for AI writing"
                      className="rounded-lg border border-[var(--border)] bg-[var(--card)] px-2 py-1.5 text-xs text-[var(--text-2)]"
                    >
                      {TONES.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </select>
                    <button
                      onClick={() => rewriteAll()}
                      disabled={rewriting !== null}
                      title={`Rewrite the whole script (${tone})`}
                      className="btn btn-secondary btn-sm whitespace-nowrap"
                    >
                      {rewriting === "all" ? (
                        <>
                          <Spinner /> Rewriting…
                        </>
                      ) : (
                        "✨ AI Rewrite"
                      )}
                    </button>
                    <button
                      onClick={() => setGenAsk({ fillEmptyOnly: true })}
                      disabled={rewriting !== null}
                      title="Write narration for scenes that have none"
                      className="btn btn-secondary btn-sm whitespace-nowrap"
                    >
                      {rewriting === "gen" ? (
                        <>
                          <Spinner /> Writing…
                        </>
                      ) : (
                        "✍ Generate"
                      )}
                    </button>
                    <button
                      onClick={() => setShowApplyScript(true)}
                      disabled={!sessionId || rewriting !== null}
                      title="Use a written script as the narration — the recording is re-analysed and the scenes rebuilt around it"
                      className="btn btn-secondary btn-sm whitespace-nowrap"
                    >
                      📄 Apply script
                    </button>
                    {(hasUploadedScript || spec.segments.some((s) => eff(s).trim())) && (
                      <button
                        onClick={() => {
                          if (hasUploadedScript) {
                            void removeUploadedScript(); // rebuild scenes on the server
                            return;
                          }
                          // AI-written or typed: empty every scene, keep the
                          // scenes. Local only: Discard brings the text back.
                          setEditIdx(null);
                          setSpec((s) =>
                            s ? { ...s, segments: s.segments.map((seg) => ({ ...seg, words: [], removed: [] })) } : s,
                          );
                          setNarrationPrompt(true);
                        }}
                        disabled={rewriting !== null}
                        title={
                          hasUploadedScript
                            ? "Remove the uploaded script and rebuild the scenes from the recording itself"
                            : "Empty the narration of every scene (Discard to undo)"
                        }
                        className="btn btn-ghost btn-sm whitespace-nowrap text-red-500"
                      >
                        {rewriting === "remove" ? (
                          <>
                            <Spinner /> Removing…
                          </>
                        ) : (
                          "🗑 Remove script"
                        )}
                      </button>
                    )}
                  </div>
                </div>

                {spec.segments.map((seg, i) => {
                  const text = eff(seg);
                  if (query && !text.toLowerCase().includes(query)) return null;
                  return (
                    <div
                      key={seg.step_id}
                      ref={activeIdx === i ? activeRef : null}
                      className={`group rounded-xl border px-3 py-2.5 transition-colors ${activeIdx === i
                        ? "border-[#1E8F8E]/30 bg-[#1E8F8E]/5"
                        : "border-transparent hover:bg-[var(--hover)]"
                        }`}
                    >
                      <div className="mb-1 flex items-center gap-2">
                        <button
                          onClick={() => playFrom(seg.source_start_ms / 1000)}
                          className="font-mono text-xs font-medium text-[#1E8F8E]"
                          title="Play from here"
                        >
                          {mmss(seg.source_start_ms / 1000)}
                        </button>
                        {seg.dirty && (
                          <span className="badge bg-amber-100 text-amber-700">
                            edited
                          </span>
                        )}
                        {(() => {
                          const over = sceneOverrun(seg, spec);
                          if (!over) return null;
                          return (
                            <span
                              className="cursor-help text-sm text-red-600"
                              title={`Script too long: ${over.words} words, but this scene's footage carries about ${over.budget} at the current voice speed — the last frame freezes while the voice finishes.`}
                            >
                              ⚠
                            </span>
                          );
                        })()}
                        <div className={`ml-auto flex items-center gap-0.5 transition-opacity group-hover:opacity-100 ${activeIdx === i ? "opacity-100" : "opacity-0"}`}>
                          <IconBtn
                            title="Edit"
                            onClick={() => setEditIdx(editIdx === i ? null : i)}
                          >
                            ✏
                          </IconBtn>
                          <IconBtn
                            title="Voice"
                            onClick={() => setInsp("Voice")}
                          >
                            🎤
                          </IconBtn>
                          <IconBtn
                            title="AI Rewrite this line"
                            onClick={() => rewriteOne(i)}
                            disabled={rewriting !== null}
                          >
                            {rewriting === i ? "…" : "⚡"}
                          </IconBtn>
                          <IconBtn
                            title="Merge into the previous scene"
                            onClick={() => mergeSegment(i - 1)}
                            disabled={i === 0}
                          >
                            ⤒
                          </IconBtn>
                          <IconBtn
                            title="Delete"
                            onClick={() => deleteSegment(i)}
                            danger
                          >
                            🗑
                          </IconBtn>
                        </div>
                      </div>
                      {editIdx === i ? (
                        <div>
                          <textarea
                            autoFocus
                            defaultValue={text}
                            // grows to fit the whole narration — no inner scrollbar
                            ref={(el) => {
                              fitTextarea(el);
                              editRef.current = el;
                            }}
                            onInput={(e) => fitTextarea(e.currentTarget)}
                            onBlur={(e) => {
                              // the pause buttons below take focus first: let
                              // their click land, then commit the text
                              if (e.relatedTarget instanceof HTMLElement && e.relatedTarget.dataset.pause) return;
                              setSegText(i, e.target.value);
                              setEditIdx(null);
                            }}
                            placeholder="Type the narration…"
                            // styled like the read view (same font, line height,
                            // edge offset and gap between words) so every word
                            // wraps onto the same line while editing
                            style={{ wordSpacing: "4px" }}
                            className="min-h-[64px] w-full resize-none overflow-hidden rounded border-0 bg-transparent px-0.5 py-0 text-[15px] leading-relaxed text-[var(--text)] outline-none placeholder:text-[var(--text-3)] focus:ring-2 focus:ring-[#1E8F8E]/15"
                          />
                          <div className="mt-1 flex items-center gap-1 text-xs text-[var(--text-3)]">
                            <span>Pause:</span>
                            {[0.5, 1, 2].map((s) => (
                              <button
                                key={s}
                                data-pause="1"
                                title={`Insert a ${s}s pause at the cursor (the voice stops, the video keeps playing)`}
                                onClick={() => insertPause(s)}
                                className="rounded border border-[var(--border)] px-1.5 py-0.5 hover:bg-[var(--hover)]"
                              >
                                ⏸ {s}s
                              </button>
                            ))}
                            <button
                              data-pause="1"
                              onClick={() => {
                                const el = editRef.current;
                                if (el) setSegText(i, el.value);
                                setEditIdx(null);
                              }}
                              className="ml-auto font-medium text-[#1E8F8E]"
                            >
                              Done
                            </button>
                          </div>
                        </div>
                      ) : seg.words.length ? (
                        <p className="text-[15px] leading-relaxed text-[var(--text)]">
                          {seg.words.map((w, wi) => {
                            const struck = seg.removed.includes(wi);
                            const pause = pauseSeconds(w);
                            if (pause !== null) {
                              return (
                                <button
                                  key={wi}
                                  onClick={() =>
                                    mutateSeg(i, { words: seg.words.filter((_, k) => k !== wi),
                                                   removed: seg.removed.filter((x) => x !== wi).map((x) => (x > wi ? x - 1 : x)) })
                                  }
                                  title={`${pause}s pause — click to remove`}
                                  className="mr-1 rounded bg-[var(--hover)] px-1.5 text-xs text-[var(--text-2)] ring-1 ring-inset ring-[var(--border)] hover:bg-red-500/10 hover:text-red-500"
                                >
                                  ⏸ {pause}s
                                </button>
                              );
                            }
                            return (
                              <button
                                key={wi}
                                onClick={(e) => {
                                  if (e.altKey) {
                                    splitAtWord(i, wi);
                                  } else if (e.shiftKey) {
                                    mutateSeg(i, {
                                      removed: struck
                                        ? seg.removed.filter((x) => x !== wi)
                                        : [...seg.removed, wi],
                                    });
                                  } else {
                                    playFrom(wordSec(seg, wi));
                                  }
                                }}
                                title={
                                  wi === 0
                                    ? "click to play · shift-click to strike"
                                    : "click to play · shift-click to strike · alt-click to split the scene here"
                                }
                                className={`mr-1 rounded px-0.5 ${struck
                                  ? "text-[#c4c9d6] line-through"
                                  : "hover:bg-[#1E8F8E]/10"
                                  }`}
                              >
                                {w}
                              </button>
                            );
                          })}
                        </p>
                      ) : (
                        <p
                          className="cursor-text text-sm italic text-[var(--text-3)]"
                          onClick={() => setEditIdx(i)}
                        >
                          Empty — click ✏ to add narration.
                        </p>
                      )}
                    </div>
                  );
                })}

                <button
                  onClick={addSegment}
                  className="w-full rounded-xl border border-dashed border-[var(--border-strong)] py-2 text-sm font-medium text-[#1E8F8E] hover:bg-[#1E8F8E]/5"
                >
                  + Add paragraph
                </button>
              </>
            )}

            {tab === "Media" && (
              <MediaPanel
                spec={spec}
                patchSpec={patchSpec}
                curMs={cur * 1000}
                totalMs={totalMs}
                selOverlay={selOverlay}
                setSelOverlay={setSelOverlay}
                videoAspect={videoAspect}
              />
            )}

          </div>
          )}
        </aside>

        {/* RIGHT — preview */}
        <main className="relative flex min-w-0 flex-1 flex-col overflow-hidden px-2 pb-1.5 pt-2">
          {!panelOpen && (
            <button
              onClick={() => setPanelOpen(true)}
              title="Show the side panel"
              className="btn btn-secondary btn-sm absolute left-3 top-3 z-20 gap-1 shadow-sm"
            >
              <IconChevronRight width={14} height={14} /> {tab}
            </button>
          )}
          {showRender && render ? (
            <div className="mx-auto w-full max-w-6xl">
              <div className="mb-2 flex items-center gap-2 text-sm">
                <span className="text-[var(--text-2)]">Generated video</span>
                <span
                  className={`badge ${render.status === "done"
                    ? "bg-emerald-100 text-emerald-700"
                    : render.status === "error"
                      ? "bg-red-100 text-red-700"
                      : render.status === "cancelled"
                        ? "bg-neutral-200 text-neutral-700"
                        : "bg-amber-100 text-amber-700"
                    }`}
                >
                  {render.status}
                </span>
                {render.status === "done" && render.output_key && (
                  <button
                    onClick={() =>
                      downloadMedia(render.output_key!, `${render.output_key!.split("/").pop()}`)
                    }
                    className="btn btn-ghost btn-sm ml-auto"
                  >
                    ↓ Download
                  </button>
                )}
                <button
                  onClick={() => setShowRender(false)}
                  className={`btn btn-ghost btn-sm ${render.status === "done" && render.output_key ? "" : "ml-auto"
                    }`}
                >
                  ← back to preview
                </button>
              </div>
              {render.status === "done" && render.output_key ? (
                <video
                  src={mediaUrl(render.output_key)}
                  controls
                  className="max-h-[62vh] w-full rounded-2xl bg-black shadow-sm"
                />
              ) : (
                <div className="flex items-center justify-center gap-2 rounded-2xl border border-[var(--border)] bg-[var(--card)] py-24 text-sm text-[var(--text-2)]">
                  {render.status === "error" ? (
                    <span className="text-red-600">
                      {JSON.stringify(render.error_json)}
                    </span>
                  ) : render.status === "cancelled" ? (
                    <div className="max-w-md px-6 text-center">
                      <p className="text-[var(--text)]">Export cancelled.</p>
                      <p className="mt-1 text-[12px] text-[var(--text-3)]">
                        Scenes finished before you stopped are saved — generating again picks up where it left off.
                      </p>
                    </div>
                  ) : (
                    <div className="w-full max-w-md px-6">
                      <div className="flex items-center gap-2 text-[var(--text)]">
                        <Spinner className="text-[var(--brand)]" />
                        <span className="flex-1 truncate">{render.message || "Rendering…"}</span>
                        {typeof render.progress === "number" && (
                          <span className="font-mono text-[13px] font-semibold">{Math.round(render.progress * 100)}%</span>
                        )}
                      </div>
                      <ProgressBar value={render.status === "pending" ? null : render.progress ?? null} className="mt-3" />
                      <div className="mt-2 flex items-start gap-3">
                        <p className="flex-1 text-[12px] text-[var(--text-3)]">
                          Only changed scenes are re-rendered. You can keep editing; the header shows progress.
                        </p>
                        <button
                          onClick={() => void stopRender()}
                          disabled={render.status === "cancelling"}
                          className="btn btn-ghost btn-sm shrink-0 text-red-500"
                          title="Stop this export. Scenes already finished are kept for next time."
                        >
                          {render.status === "cancelling" ? "Stopping…" : "✕ Cancel"}
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          ) : (
            <div className="mx-auto flex min-h-0 w-full flex-1 flex-col">
              {/* preview */}
              <div ref={stageRef} className="flex min-h-0 flex-1 items-center justify-center">
                {source ? (
                  <div
                    ref={frameRef}
                    className="relative flex items-center justify-center overflow-hidden rounded-2xl shadow-lg"
                    style={{
                      background: bgOn ? bgCss : "#000",
                      padding: bgOn ? "1.3% 2.6%" : undefined,
                    }}
                  >
                    {/* the video box: explicit size (see frameSize) so the overlay's
                        0..1 coordinates map onto the video exactly as the render reads them */}
                    <div
                      className={`relative overflow-hidden ${bgOn ? "rounded-xl shadow-lg" : ""}`}
                      style={{
                        width: frameSize.w || undefined,
                        height: frameSize.h || undefined,
                        // letterbox behind a reframed crop is black, like the render
                        background: cropReframed ? "#000" : undefined,
                      }}
                    >
                      {/* the zoom scales the whole window (region + its clip),
                          like the render warps the whole output frame */}
                      <div className="absolute overflow-hidden" style={{ ...reframe.win, ...zoomStyle }}>
                        <video
                          ref={videoRef}
                          src={mediaUrl(source)}
                          className="absolute max-w-none"
                          style={reframe.vid}
                          onLoadedMetadata={(e) => {
                            resolveDuration(e.currentTarget, setDur);
                            const v = e.currentTarget;
                            if (v.videoWidth && v.videoHeight)
                              setVideoAspect(v.videoWidth / v.videoHeight);
                            e.currentTarget.muted = wantAiVoice;
                            e.currentTarget.playbackRate = rate;
                          }}
                          onTimeUpdate={(e) => {
                            const v = e.currentTarget;
                            // mid-drag the pointer is ahead of the picture: keep the
                            // playhead where the user put it, not on the frame that
                            // just landed (seekTo sets cur; it catches up on seeked)
                            if (v.seeking || seekPending.current !== null) return;
                            setCur(v.currentTime);
                            if (v.paused) return; // free scrubbing while paused
                            // Clip-range trim always applies, conductor or not: the
                            // preview timeline already excludes out-of-range segments
                            // (voicetrack.py mirrors render.py's trim filter), but that
                            // only skips whole segments — one that starts inside the
                            // range can still run past tr.end_ms, so this is the runtime
                            // backstop that actually stops/loops playback at the edge.
                            const tr = spec.trim;
                            if (
                              tr?.enabled &&
                              tr.end_ms > tr.start_ms &&
                              v.currentTime * 1000 >= tr.end_ms
                            ) {
                              v.pause();
                              v.currentTime = tr.start_ms / 1000;
                              return;
                            }
                            // With a preview timeline, the conductor effect below owns
                            // positioning every frame (it's what actually retimes video
                            // to the voice, the render's own scene-pacing rule) — this
                            // handler's job then is just setCur (and the trim check) above.
                            if (aiVoiceActive && liveTimeline) return;
                            // Fallback (no timeline yet, or original-voice mode): stay on
                            // kept scenes only — skipped scenes AND the dead source gaps
                            // between scenes (which the render drops) are jumped over.
                            const nowMs = v.currentTime * 1000;
                            const kept = spec.segments
                              .filter((sg) => !sg.skipped)
                              .sort(
                                (a, b) => a.source_start_ms - b.source_start_ms,
                              );
                            if (kept.length) {
                              const inside = kept.some(
                                (sg) =>
                                  nowMs + 40 >= sg.source_start_ms &&
                                  nowMs < sg.source_end_ms,
                              );
                              if (!inside) {
                                const next = kept.find(
                                  (sg) => sg.source_start_ms >= nowMs - 1,
                                );
                                if (next)
                                  v.currentTime = next.source_start_ms / 1000;
                                else {
                                  v.pause();
                                  v.currentTime =
                                    kept[0].source_start_ms / 1000;
                                }
                                return;
                              }
                            }
                          }}
                          onPlay={(e) => {
                            setPlaying(true);
                            e.currentTarget.muted = wantAiVoice;
                            if (conductorResumingRef.current) {
                              // the conductor resumed video from a held frame —
                              // audio never stopped and is already exactly where
                              // it should be; resyncing it FROM video here would
                              // yank it to a slightly-off position and glitch.
                              conductorResumingRef.current = false;
                              return;
                            }
                            if (aiVoiceActive && audioRef.current) {
                              audioRef.current.currentTime = liveTimeline
                                ? srcToOutMs(
                                  e.currentTarget.currentTime * 1000,
                                  liveTimeline,
                                ) / 1000
                                : e.currentTarget.currentTime;
                              void audioRef.current.play().catch(() => { });
                            }
                          }}
                          onPause={() => {
                            if (conductorFreezingRef.current) {
                              // the conductor paused video to hold a scene's last
                              // frame while the (still-playing) voice catches up —
                              // not a real user pause.
                              conductorFreezingRef.current = false;
                              return;
                            }
                            setPlaying(false);
                            audioRef.current?.pause();
                          }}
                          onSeeked={(e) => {
                            // a newer drag position arrived during this seek — go there
                            if (seekPending.current !== null) {
                              const t = seekPending.current;
                              seekPending.current = null;
                              e.currentTarget.currentTime = t;
                              return;
                            }
                            // While the conductor is running it owns video's position
                            // (derived FROM audio) — seekTo() already moves audio in
                            // the same call for user-initiated seeks, so resyncing
                            // audio FROM video here too would fight it every time the
                            // conductor's own corrective seeks land.
                            if (playing && aiVoiceActive && liveTimeline) return;
                            if (aiVoiceActive && audioRef.current)
                              audioRef.current.currentTime = liveTimeline
                                ? srcToOutMs(
                                  e.currentTarget.currentTime * 1000,
                                  liveTimeline,
                                ) / 1000
                                : e.currentTarget.currentTime;
                          }}
                        />
                      </div>
                      {/* inside the video box so 0..1 coordinates map onto the
                          video itself, exactly as the renderer reads them */}
                      <PreviewOverlay
                        frame={frameSize}
                        tab={insp === "Text" ? "Elements" : tab}
                        cropEditing={activeTool === "crop"}
                        crops={crops}
                        cropSel={cropEditIdx}
                        onPatchCrop={patchCrop}
                        spec={spec}
                        setSpec={setSpec}
                        selId={selEl}
                        setSelId={setSelEl}
                        curMs={cur * 1000}
                      />
                    </div>
                    {/* Media-tab overlays sit over the WHOLE output frame (backdrop
                        included), exactly where the renderer composites them */}
                    <MediaOverlayLayer
                      spec={spec}
                      setSpec={setSpec}
                      editing={tab === "Media"}
                      curMs={cur * 1000}
                      playing={playing}
                      selId={selOverlay}
                      setSelId={setSelOverlay}
                    />
                    <MusicPreview spec={spec} curMs={cur * 1000} playing={playing} />
                    <audio
                      ref={audioRef}
                      src={voiceUrl ?? undefined}
                      preload="auto"
                    />
                    {captionText && (
                      <div className="pointer-events-none absolute inset-x-0 bottom-4 flex justify-center px-6">
                        <span className="max-w-[90%] rounded-lg bg-black/75 px-3 py-1.5 text-center text-sm text-white">
                          {captionText}
                        </span>
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="flex aspect-video w-full items-center justify-center rounded-2xl border border-[var(--border)] bg-[var(--card)] text-sm text-[var(--text-3)]">
                    No source video for this project
                  </div>
                )}
              </div>

              {/* playback controls — as wide as the video frame above, not the column,
                  so they line up when the preview is height-limited */}
              <div
                className="mx-auto mt-2 flex w-full max-w-full items-center gap-2 rounded-xl border border-[var(--border)] bg-[var(--card)] px-3 py-1.5"
                style={source && frameOuterW ? { width: Math.max(frameOuterW, 420) } : undefined}
              >
                <button onClick={() => goScene(-1)} className="btn btn-ghost btn-sm px-2" title="Previous scene" aria-label="Previous scene">
                  ⏮
                </button>
                <button
                  onClick={togglePlay}
                  disabled={holdPlay && !playing}
                  title={holdPlay ? "Updating the AI voice for your edit…" : playing ? "Pause (Space)" : "Play (Space)"}
                  aria-label={playing ? "Pause" : "Play"}
                  className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[var(--brand)] text-white shadow-sm hover:bg-[var(--brand-hover)] disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {playing ? "❚❚" : "▶"}
                </button>
                <button onClick={() => goScene(1)} className="btn btn-ghost btn-sm px-2" title="Next scene" aria-label="Next scene">
                  ⏭
                </button>
                <button
                  onClick={() => {
                    if (videoRef.current)
                      videoRef.current.muted = !videoRef.current.muted;
                  }}
                  className="btn btn-ghost btn-sm"
                  title="Mute / unmute"
                >
                  🔊
                </button>
                <span
                  className="font-mono text-xs text-[var(--text-2)]"
                  title="Original video time — the final rendered video's timing may differ once pace & cuts are applied"
                >
                  {clock(cur)} / {clock(editEnd)}
                </span>
                <input
                  type="range"
                  min={0}
                  max={editEnd || 1}
                  step="any"
                  value={Math.min(editEnd, cur)}
                  onChange={(e) => seekTo(Number(e.target.value))}
                  className="flex-1 accent-[#1E8F8E]"
                  aria-label="Seek"
                />
                <select
                  value={rate}
                  title="Preview playback speed (doesn't change the video)"
                  onChange={(e) => setRate(Number(e.target.value))}
                  className="rounded-lg border border-[var(--border)] bg-[var(--card)] px-2 py-1 text-xs"
                >
                  {[0.5, 1, 1.5, 2].map((r) => (
                    <option key={r} value={r}>
                      {r}x
                    </option>
                  ))}
                </select>
                <button
                  onClick={fullscreen}
                  className="btn btn-ghost btn-sm"
                  title="Fullscreen"
                >
                  ⛶
                </button>
              </div>

              <p className="mt-1 flex items-center justify-center gap-1.5 text-center text-[11px] text-[var(--text-3)]">
                {voiceLoading ? (
                  <>
                    <Spinner /> Preparing the AI voice…
                    {voiceWaitedMs > 15000 && (
                      <span className="text-[var(--text-3)]">
                        {mmss(voiceWaitedMs / 1000)} · first build of a long script
                        takes a few minutes, then it&apos;s cached
                      </span>
                    )}
                  </>
                ) : voiceError === "slow" ? (
                  <span className="text-amber-600">
                    ⏳ The AI voice is still being generated — long narration can
                    take several minutes the first time.{" "}
                    <button
                      onClick={() => setVoiceNonce((n) => n + 1)}
                      className="underline underline-offset-2 hover:text-[var(--text)]"
                    >
                      Check again
                    </button>
                  </span>
                ) : voiceError ? (
                  <span className="text-amber-600">
                    ⚠ AI voice preview failed: {voiceError}{" "}
                    <button
                      onClick={() => setVoiceNonce((n) => n + 1)}
                      className="underline underline-offset-2 hover:text-[var(--text)]"
                    >
                      Retry
                    </button>
                  </span>
                ) : aiVoiceActive ? (
                  <>
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />{" "}
                    Preview plays the AI voice — Generate for exact timing.
                  </>
                ) : useOriginal ? (
                  "Preview uses your original recorded voice."
                ) : (
                  "Live preview — zoom, crop guide & elements simulate the final render."
                )}
              </p>
            </div>
          )}
        </main>

        {/* RIGHT — inspector for the selected scene, the voice, the look */}
        <aside className="flex w-[250px] shrink-0 flex-col border-l border-[var(--border)] bg-[var(--card)] xl:w-[256px]">
          <nav className="flex items-center gap-0.5 border-b border-[var(--border)] px-2">
            {INSP_TABS.map((t) => (
              <button key={t} onClick={() => setInsp(t)} className={tabCls(insp === t)}>
                {t}
              </button>
            ))}
          </nav>
          <div className="min-h-0 flex-1 overflow-y-auto">
            {insp === "Scene" && (
              <SceneInspector
                spec={spec}
                idx={sel}
                frameUrl={spec.segments[sel] ? sceneThumb(frames, spec.segments[sel]) : null}
                timeline={liveTimeline}
                curMs={cur * 1000}
                sourceMs={dur * 1000}
                voiceStale={voiceStale}
                voiceLoading={voiceLoading}
                rewriting={rewriting === sel}
                rewriteOptions={TONES.map((t) => ({ label: `Rewrite — ${t}`, instruction: TONE_INSTR[t] }))}
                onPatch={(patch) => mutateSeg(sel, patch)}
                onStart={(ms) => resizeSegmentStart(sel, ms)}
                onEnd={(ms) => resizeSegment(sel, ms)}
                onSeek={(ms) => seekTo(ms / 1000)}
                onSplit={() => splitSegment(sel, cur * 1000)}
                onSkip={() => toggleSkip(sel)}
                onDuplicate={() => duplicateSegment(sel)}
                onMerge={sel > 0 ? () => mergeSegment(sel - 1) : undefined}
                onDelete={() => deleteSegment(sel)}
                onEditScript={() => {
                  setTab("Script");
                  setEditIdx(sel);
                }}
                onRewrite={(instruction) => void rewriteOne(sel, instruction)}
                onRefreshVoice={() => void refreshVoice()}
              />
            )}

            {insp === "Voice" && (
              <div className="space-y-3 p-4">
                <VoicePanel
                  value={spec.voice}
                  onChange={(patch) =>
                    setSpec({ ...spec, voice: { ...spec.voice, ...patch } })
                  }
                />
                {!useOriginal && (
                  <button
                    onClick={refreshVoice}
                    disabled={voiceLoading || saving}
                    className={`btn btn-sm w-full ${voiceStale ? "btn-primary" : "btn-secondary"}`}
                  >
                    {voiceLoading ? (
                      <>
                        <Spinner /> Refreshing…
                      </>
                    ) : (
                      "↻ Refresh voice"
                    )}
                  </button>
                )}
                <p className="text-[11px] text-[var(--text-3)]">
                  One voice for the whole video. To make one scene faster or slower, use Speed in the Scene tab.
                </p>
              </div>
            )}

            {insp === "Effects" && (
              <div className="space-y-6 p-4">
                <section>
                  <h3 className="label mb-2">Zoom</h3>
                  <ZoomPanel
                    spec={spec}
                    mutateSeg={mutateSeg}
                    patchSpec={patchSpec}
                    seekTo={seekTo}
                    onSuggest={aiZooms}
                    suggesting={zoomBusy}
                    cur={cur}
                  />
                  {zoomNote && (
                    <p className="mt-3 rounded-lg border border-[#D99A2B]/30 bg-[#D99A2B]/10 px-3 py-2 text-[12px] text-[var(--text-2)]">
                      {zoomNote}
                    </p>
                  )}
                </section>
                <section className="border-t border-[var(--border)] pt-4">
                  <h3 className="label mb-2">Background</h3>
                  <BackgroundPanel spec={spec} patchSpec={patchSpec} />
                </section>
              </div>
            )}

            {insp === "Text" && (
              <div className="p-4">
                <ElementsPanel
                  spec={spec}
                  selEl={selEl}
                  setSelEl={setSelEl}
                  addElement={addElement}
                  updateElement={updateElement}
                  deleteElement={deleteElement}
                  totalMs={totalMs}
                  cur={cur}
                  projectId={id}
                />
              </div>
            )}
          </div>
        </aside>
      </div>

      {/* timeline toolbar. The grip on this row's top edge resizes the overview
          timeline below. Hidden while Trim or Crop is open, to give the editor
          the room; their own Done button brings it back. */}
      <div
        className={`relative h-11 shrink-0 items-center gap-1 overflow-x-auto border-t border-[var(--border)] bg-[var(--card)] px-3 ${
          activeTool === null ? "flex" : "hidden"
        }`}
      >
        {activeTool === null && (
          <div
            onPointerDown={onTlHandleDown}
            onPointerMove={onTlHandleMove}
            onPointerUp={onTlHandleUp}
            onPointerCancel={onTlHandleUp}
            onDoubleClick={resetTlHeight}
            title="Drag to resize the timeline. Double-click to reset."
            className="group absolute inset-x-0 -top-1.5 z-20 flex h-3 cursor-ns-resize touch-none items-center justify-center"
          >
            <span className="h-1 w-12 rounded-full bg-[var(--border)] transition-colors group-hover:bg-[#1E8F8E]" />
          </div>
        )}
        <button
          onClick={() => activeIdx >= 0 && splitSegment(activeIdx, cur * 1000)}
          disabled={!sceneActive}
          className={toolBtn}
          title="Split the scene at the playhead (S)"
        >
          ✂ Split
        </button>
        <button
          onClick={() => {
            // Trim swaps the timeline below to a focused single-track view
            // (inline, no popup) — click again to go back to the full timeline.
            pausePlayback();
            setActiveTool((t) => (t === "trim" ? null : "trim"));
          }}
          className={`${toolBtn} ${activeTool === "trim" ? toolOn : ""}`}
          title="Trim scenes edge to edge on a focused track"
        >
          [ ] Trim
        </button>
        <button
          onClick={() => {
            // Crop swaps the timeline below to a region-editing track (same
            // pattern as Trim) and shows a draggable box on the preview above.
            pausePlayback();
            if (activeTool !== "crop") {
              const list = cropList(spec);
              if (!list.length) setSpec({ ...spec, crops: [{ ...DEFAULT_CROP }] });
              setCropSel((s) => Math.min(s, Math.max(0, list.length - 1)));
            }
            setActiveTool((t) => (t === "crop" ? null : "crop"));
          }}
          className={`${toolBtn} ${activeTool === "crop" ? toolOn : ""}`}
          title="Crop part of the frame"
        >
          ⛶ Crop
        </button>
        <button onClick={() => setInsp("Text")} className={`${toolBtn} ${insp === "Text" ? toolOn : ""}`} title="Text, boxes and images on the video">
          T Text
        </button>
        <span className="mx-1 h-5 w-px shrink-0 bg-[var(--border)]" />
        <button onClick={() => spec.segments[sel] && toggleSkip(sel)} disabled={!spec.segments[sel]} className={toolBtn} title="Leave the selected scene out of the video (it stays on the timeline)">
          {spec.segments[sel]?.skipped ? "↩ Include" : "⤼ Skip"}
        </button>
        <button onClick={() => spec.segments[sel] && duplicateSegment(sel)} disabled={!spec.segments[sel]} className={toolBtn} title="Duplicate the selected scene">
          ⧉ Duplicate
        </button>
        <button onClick={() => spec.segments[sel] && deleteSegment(sel)} disabled={!spec.segments[sel]} className={`${toolBtn} hover:text-red-500`} title="Delete the selected scene (Del)">
          🗑 Delete
        </button>
        {activeTool === null && (
          <div className="ml-auto flex shrink-0 items-center gap-1.5 pl-3 text-[var(--text-2)]">
            <span className="text-xs">Zoom</span>
            <button onClick={() => setTlZoom((z) => Math.max(1, +(z / 1.5).toFixed(2)))} className={`${toolBtn} w-7 justify-center px-0`} aria-label="Zoom out">
              −
            </button>
            <input
              type="range"
              min={1}
              max={12}
              step={0.25}
              value={tlZoom}
              onChange={(e) => setTlZoom(Number(e.target.value))}
              className="w-28 accent-[var(--brand)]"
              aria-label="Timeline zoom"
              title="Zoom the timeline (Ctrl/⌘ + scroll on it)"
            />
            <button onClick={() => setTlZoom((z) => Math.min(12, +(z * 1.5).toFixed(2)))} className={`${toolBtn} w-7 justify-center px-0`} aria-label="Zoom in">
              +
            </button>
            <button onClick={() => setTlZoom(1)} className={toolBtn} title="Fit the whole video in view">
              Fit
            </button>
          </div>
        )}
      </div>

      {/* TIMELINE — Trim/Crop swap in a focused single-track view; otherwise the
          full Video/Audio/Voice/Captions/Zoom timeline. All edit the same spec live. */}
      {activeTool !== null && (
        <ToolDock>
          {activeTool === "trim" ? (
            <TrimTrack
          sectionRef={timelineRef}
          spec={spec}
          source={source}
          cur={cur}
          dur={dur}
          activeIdx={activeIdx}
          tlZoom={tlZoom}
          setTlZoom={setTlZoom}
          seekTo={seekTo}
          onMoveBoundary={moveBoundary}
          onFinalizeBoundary={finalizeBoundary}
          onDelete={() => activeIdx >= 0 && deleteSegment(activeIdx)}
          onDuplicate={() => activeIdx >= 0 && duplicateSegment(activeIdx)}
          onSkip={() => activeIdx >= 0 && toggleSkip(activeIdx)}
          onSplit={() => activeIdx >= 0 && splitSegment(activeIdx, cur * 1000)}
          onUndo={undo}
          onRedo={redo}
          canUndo={histState.canUndo}
          canRedo={histState.canRedo}
          onDone={() => {
            setActiveTool(null);
            // Trimming changes source_start_ms/source_end_ms, which changes the
            // voice_signature — rebuild the preview automatically so stale audio
            // never plays after a trim, instead of relying on a manual click.
            void refreshVoice();
          }}
        />
      ) : activeTool === "crop" ? (
        <CropTrack
          sectionRef={timelineRef}
          source={source}
          cur={cur}
          dur={dur}
          crops={crops}
          segments={spec.segments}
          cropSel={cropEditIdx}
          setCropSel={setCropSel}
          seekTo={seekTo}
          onPatchCrop={patchCrop}
          onAddCrop={addCrop}
          onRemoveCrop={removeCrop}
          onRemoveAll={removeAllCrops}
          onDone={() => setActiveTool(null)}
        />
          ) : null}
        </ToolDock>
      )}
      {activeTool === null && (
        <TimelineTracks
          sectionRef={timelineRef}
          spec={spec}
          frames={frames}
          source={source}
          totalMs={totalMs}
          cur={cur}
          dur={dur}
          playing={playing}
          activeIdx={activeIdx}
          selIdx={sel}
          useOriginal={!!useOriginal}
          tlZoom={tlZoom}
          setTlZoom={setTlZoom}
          height={tlHeight}
          seekTo={seekTo}
          onSelect={selectScene}
          onMove={moveSegment}
          onResize={resizeSegment}
          onResizeStart={resizeSegmentStart}
          onOverlayRange={(oid, startMs, endMs) =>
            patchSpec({
              overlays: (spec.overlays ?? []).map((o) =>
                o.id === oid ? { ...o, range: { start_ms: Math.round(startMs), end_ms: Math.round(endMs) } } : o,
              ),
            })
          }
          onOverlaySelect={(oid) => {
            setSelOverlay(oid);
            setTab("Media");
          }}
          onZoomMove={(zid, startMs) =>
            patchSpec({
              zooms: (spec.zooms ?? []).map((z) =>
                z.id === zid
                  ? {
                    ...z,
                    start_ms: Math.round(startMs),
                    end_ms: Math.round(startMs) + (z.end_ms - z.start_ms),
                  }
                  : z,
              ),
            })
          }
        />
      )}
    </div>
  );
}

/* ---------------- small building blocks ---------------- */

function IconBtn({
  children,
  onClick,
  title,
  danger,
  disabled,
}: {
  children: React.ReactNode;
  onClick?: () => void;
  title?: string;
  danger?: boolean;
  disabled?: boolean;
}) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      title={title}
      className={`rounded-md px-1.5 py-1 text-xs transition-colors disabled:opacity-40 ${danger
        ? "text-[var(--text-3)] hover:bg-red-50 hover:text-red-500"
        : "text-[var(--text-2)] hover:bg-[var(--hover)]"
        }`}
    >
      {children}
    </button>
  );
}

function ZoomPanel({
  spec,
  mutateSeg,
  patchSpec,
  seekTo,
  onSuggest,
  suggesting,
  cur,
}: {
  spec: EditSpec;
  mutateSeg: (i: number, p: Partial<EditSegment>) => void;
  patchSpec: (p: Partial<EditSpec>) => void;
  seekTo: (s: number) => void;
  onSuggest: () => void;
  suggesting: boolean;
  cur: number;
}) {
  // selection key: `tl:<id>` for a playhead-added zoom, `seg:<step_id>` for a
  // scene-attached one — one list, one selection
  const [selZoomId, setSelZoomId] = useState<string | null>(null);
  const motionZoom = spec.motion_zoom ?? true;
  if (!spec.segments.length)
    return <p className="text-sm text-[var(--text-3)]">No scenes to zoom.</p>;
  // a manual tweak takes ownership of an auto-added zoom (drops the "auto" badge)
  const setZoomAt = (i: number, patch: Partial<EditSegment["zoom"]>) =>
    mutateSeg(i, { zoom: { ...spec.segments[i].zoom, ...patch, auto: false } });
  const pickPosAt = (i: number) => (e: React.PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    setZoomAt(i, {
      enabled: true,
      cx: Number(
        Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)).toFixed(3),
      ),
      cy: Number(
        Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)).toFixed(3),
      ),
    });
  };

  // ---- standalone timeline zooms (spec.zooms) ----
  const tlZooms = spec.zooms ?? [];
  const clipEndMs = Math.max(
    1000,
    ...spec.segments.map((s) => s.source_end_ms),
  );
  const patchTlZoom = (id: string, p: Partial<ZoomRegion>) =>
    patchSpec({
      zooms: tlZooms.map((z) => (z.id === id ? { ...z, ...p } : z)),
    });
  const addTlZoom = () => {
    // 1s block at the playhead (kept inside the clip); drag it into place
    const start = Math.round(
      Math.max(0, Math.min(cur * 1000, clipEndMs - 1000)),
    );
    const z: ZoomRegion = {
      id: `z${Date.now().toString(36)}`,
      start_ms: start,
      end_ms: start + 1000,
      scale: 1.6,
      cx: 0.5,
      cy: 0.5,
      speed: 3,
    };
    // stored sorted so the new zoom slots between its neighbours in time
    patchSpec({
      zooms: [...tlZooms, z].sort((a, b) => a.start_ms - b.start_ms),
    });
    setSelZoomId(`tl:${z.id}`);
  };
  const pickTlPos = (id: string) => (e: React.PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    patchTlZoom(id, {
      cx: Number(
        Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)).toFixed(3),
      ),
      cy: Number(
        Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)).toFixed(3),
      ),
    });
  };

  // ONE time-ordered list: playhead-added zooms and scene-attached zooms
  // (manual, auto, AI) merged and sorted by when they fire.
  type ZoomEntry =
    | { kind: "tl"; z: ZoomRegion; start: number }
    | { kind: "seg"; i: number; start: number };
  const entries: ZoomEntry[] = [
    ...tlZooms.map((z) => ({ kind: "tl" as const, z, start: z.start_ms })),
    ...spec.segments.flatMap((s, i) => {
      if (!s.zoom.enabled) return [];
      const hasWin = (s.zoom.end_ms ?? 0) > (s.zoom.start_ms ?? 0);
      return [
        {
          kind: "seg" as const,
          i,
          start: hasWin ? s.zoom.start_ms! : s.source_start_ms,
        },
      ];
    }),
  ].sort((a, b) => a.start - b.start);
  return (
    <div className="space-y-5">
      <label className="flex cursor-pointer items-start justify-between gap-3 rounded-xl border border-[var(--border)] bg-[var(--card)] p-3">
        <span>
          <span className="text-sm font-medium">Auto-zoom on mouse clicks</span>
          <span className="mt-0.5 block text-xs text-[var(--text-2)]">
            Track cursor/click activity and zoom toward it on scenes without a
            manual zoom.
          </span>
        </span>
        <input
          type="checkbox"
          checked={motionZoom}
          onChange={(e) => patchSpec({ motion_zoom: e.target.checked })}
          className="mt-0.5 h-4 w-8 flex-none accent-[#1E8F8E]"
        />
      </label>
      <button
        onClick={onSuggest}
        disabled={suggesting}
        title="Let AI pick which scenes to zoom and how much"
        className="btn btn-secondary btn-sm w-full"
      >
        {suggesting ? (
          <>
            <Spinner /> Analyzing scenes…
          </>
        ) : (
          "✨ Suggest zooms with AI"
        )}
      </button>
      {/* ONE time-ordered list of every zoom on the clip. A new zoom sorts
          into place between its neighbours. */}
      <div>
        <div className="mb-1 flex items-center justify-between">
          <span className="label">Zooms</span>
          <div className="flex items-center gap-2">
            {entries.length > 0 && (
              <span className="text-xs text-[var(--text-3)]">
                {entries.length}
              </span>
            )}
            <button
              onClick={addTlZoom}
              className="btn btn-secondary btn-sm"
              title="Add a 1s zoom at the playhead, then drag it on the Zoom track"
            >
              ＋ Add at playhead
            </button>
          </div>
        </div>
        {!entries.length && (
          <p className="text-xs text-[var(--text-3)]">
            No zooms yet — add one at the playhead, then drag the yellow block
            on the Zoom track to position it. Auto and AI zooms show up here
            too once created.
          </p>
        )}
        <div className="space-y-2 pr-0.5">
          {entries.map((en) =>
            en.kind === "tl" ? renderTlCard(en.z) : renderSegCard(en.i),
          )}
        </div>
      </div>
    </div>
  );

  function renderTlCard(z: ZoomRegion) {
    const key = `tl:${z.id}`;
    const open = selZoomId === key;
    const durMs = z.end_ms - z.start_ms;
    // half-open window so a zoom ending at 8s and one starting at 8s never
    // both read as live when the playhead sits on the seam
    const live = cur * 1000 >= z.start_ms && cur * 1000 < z.end_ms;
    return (
      <div
        key={key}
        onClick={() => {
          setSelZoomId(open ? null : key);
          seekTo(z.start_ms / 1000);
        }}
        className={`cursor-pointer rounded-xl border p-2.5 transition-colors ${open
          ? "border-amber-400 bg-amber-400/5"
          : "border-[var(--border)] bg-[var(--card)] hover:bg-[var(--hover)]"
          } ${live ? "ring-2 ring-amber-500" : ""}`}
      >
        <div className="flex items-center gap-2">
          <span className="flex-none text-[13px]">⛶</span>
          {live && (
            <span className="badge flex-none animate-pulse bg-amber-500 text-white">
              ● active
            </span>
          )}
          <span className="flex-none font-mono text-[11px] text-amber-600">
            {mmss(z.start_ms / 1000)}–{mmss(z.end_ms / 1000)}
          </span>
          <span className="min-w-0 flex-1 truncate text-[13px] font-medium">
            {(durMs / 1000).toFixed(1)}s zoom
          </span>
          <span className="badge flex-none bg-amber-100 text-amber-700">
            {Math.round(z.scale * 100)}%
          </span>
          <IconBtn
            danger
            title="Remove this zoom"
            onClick={() =>
              patchSpec({
                zooms: tlZooms.filter((x) => x.id !== z.id),
              })
            }
          >
            🗑
          </IconBtn>
        </div>
        {open && (
          <div
            onClick={(e) => e.stopPropagation()}
            className="mt-2.5 cursor-default space-y-3 border-t border-[var(--border)] pt-2.5"
          >
            <div>
              <div className="mb-1 text-[11px] font-medium text-[var(--text-2)]">
                Zoom position — click to aim
              </div>
              <div
                onPointerDown={(e) => {
                  e.currentTarget.setPointerCapture(e.pointerId);
                  pickTlPos(z.id)(e);
                }}
                onPointerMove={(e) => e.buttons === 1 && pickTlPos(z.id)(e)}
                className="relative grid aspect-video w-full cursor-crosshair grid-cols-6 grid-rows-4 overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--bg)]"
              >
                {Array.from({ length: 24 }).map((_, k) => (
                  <div key={k} className="border border-[var(--border)]/70" />
                ))}
                <span
                  style={{
                    left: `${z.cx * 100}%`,
                    top: `${z.cy * 100}%`,
                  }}
                  className="pointer-events-none absolute h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full bg-amber-500 shadow ring-2 ring-white"
                />
              </div>
            </div>
            {(
              [
                [
                  "Duration (s)",
                  durMs / 1000,
                  0.5,
                  8,
                  0.1,
                  (v: number) =>
                    patchTlZoom(z.id, {
                      end_ms: Math.min(
                        clipEndMs,
                        z.start_ms + Math.round(v * 1000),
                      ),
                    }),
                ],
                [
                  "Zoom level",
                  Math.round(z.scale * 100),
                  100,
                  250,
                  5,
                  (v: number) => patchTlZoom(z.id, { scale: v / 100 }),
                ],
                [
                  "Zoom speed",
                  z.speed ?? 3,
                  1,
                  5,
                  1,
                  (v: number) => patchTlZoom(z.id, { speed: v }),
                ],
              ] as const
            ).map(([label, val, min, max, step, on]) => (
              <div key={label}>
                <div className="mb-1 flex items-center justify-between">
                  <span className="text-[11px] font-medium text-[var(--text-2)]">
                    {label}
                  </span>
                  <span className="rounded border border-[var(--border)] px-1.5 text-xs">
                    {val}
                  </span>
                </div>
                <input
                  type="range"
                  min={min}
                  max={max}
                  step={step}
                  value={val}
                  onChange={(e) => on(Number(e.target.value))}
                  className="w-full accent-amber-500"
                />
              </div>
            ))}
          </div>
        )}
      </div>
    );
  }

  function renderSegCard(i: number) {
    const s = spec.segments[i];
    const key = `seg:${s.step_id}`;
    const open = selZoomId === key;
    // the zoom's own window, else the whole scene
    const hasWin = (s.zoom.end_ms ?? 0) > (s.zoom.start_ms ?? 0);
    const w0 = hasWin ? s.zoom.start_ms! : s.source_start_ms;
    const w1 = hasWin ? s.zoom.end_ms! : s.source_end_ms;
    const live = cur * 1000 >= w0 && cur * 1000 < w1;
    return (
      <div
        key={key}
        onClick={() => {
          setSelZoomId(open ? null : key);
          seekTo(w0 / 1000);
        }}
        className={`cursor-pointer rounded-xl border p-2.5 transition-colors ${open
          ? "border-amber-400 bg-amber-400/5"
          : "border-[var(--border)] bg-[var(--card)] hover:bg-[var(--hover)]"
          } ${live ? "ring-2 ring-amber-500" : ""}`}
      >
        <div className="flex items-center gap-2">
          <span className="flex-none text-[13px]">⛶</span>
          {live && (
            <span className="badge flex-none animate-pulse bg-amber-500 text-white">
              ● active
            </span>
          )}
          <span className="flex-none font-mono text-[11px] text-amber-600">
            {mmss(w0 / 1000)}–{mmss(w1 / 1000)}
          </span>
          <span className="min-w-0 flex-1 truncate text-[13px] font-medium">
            {s.target ?? "Scene"}
          </span>
          <span
            className={`badge flex-none ${s.zoom.auto
              ? "bg-amber-100 text-amber-700"
              : "bg-[#1E8F8E]/10 text-[#1E8F8E]"
              }`}
          >
            {s.zoom.auto ? "auto" : "zoom"}{" "}
            {Math.round(s.zoom.scale * 100)}%
          </span>
          <IconBtn
            danger
            title="Remove this zoom — auto-zoom will leave this scene wide"
            onClick={() =>
              mutateSeg(i, {
                zoom: { ...s.zoom, enabled: false, auto: false },
              })
            }
          >
            🗑
          </IconBtn>
        </div>

        {/* expanded editor */}
        {open && (
          <div
            onClick={(e) => e.stopPropagation()}
            className="mt-2.5 cursor-default space-y-3 border-t border-[var(--border)] pt-2.5"
          >
            <div className="flex items-center gap-2">
              <span
                className={`badge ${s.zoom.auto ? "bg-amber-100 text-amber-700" : "bg-[#1E8F8E]/10 text-[#1E8F8E]"}`}
              >
                {s.zoom.auto ? "auto zoom" : "zoom"}
              </span>
              <span className="text-[11px] text-[var(--text-3)]">
                center {Math.round(s.zoom.cx * 100)},
                {Math.round(s.zoom.cy * 100)}
              </span>
            </div>
            <div>
              <div className="mb-1 text-[11px] font-medium text-[var(--text-2)]">
                Zoom position — click to aim
              </div>
              <div
                onPointerDown={(e) => {
                  e.currentTarget.setPointerCapture(e.pointerId);
                  pickPosAt(i)(e);
                }}
                onPointerMove={(e) =>
                  e.buttons === 1 && pickPosAt(i)(e)
                }
                className="relative grid aspect-video w-full cursor-crosshair grid-cols-6 grid-rows-4 overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--bg)]"
              >
                {Array.from({ length: 24 }).map((_, k) => (
                  <div
                    key={k}
                    className="border border-[var(--border)]/70"
                  />
                ))}
                <span
                  style={{
                    left: `${s.zoom.cx * 100}%`,
                    top: `${s.zoom.cy * 100}%`,
                  }}
                  className="pointer-events-none absolute h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full bg-[#1E8F8E] shadow ring-2 ring-white"
                />
              </div>
            </div>
            {(
              [
                [
                  "Zoom level",
                  Math.round(s.zoom.scale * 100),
                  100,
                  250,
                  5,
                  (v: number) =>
                    setZoomAt(i, { enabled: true, scale: v / 100 }),
                ],
                [
                  "Zoom speed",
                  s.zoom.speed ?? 3,
                  1,
                  5,
                  1,
                  (v: number) => setZoomAt(i, { speed: v }),
                ],
              ] as const
            ).map(([label, val, min, max, step, on]) => (
              <div key={label}>
                <div className="mb-1 flex items-center justify-between">
                  <span className="text-[11px] font-medium text-[var(--text-2)]">
                    {label}
                  </span>
                  <span className="rounded border border-[var(--border)] px-1.5 text-xs">
                    {val}
                  </span>
                </div>
                <input
                  type="range"
                  min={min}
                  max={max}
                  step={step}
                  value={val}
                  onChange={(e) => on(Number(e.target.value))}
                  className="w-full accent-[#1E8F8E]"
                />
              </div>
            ))}
            {(() => {
              // Zoom window: which part of the scene actually zooms.
              // Stored in absolute source ms (same convention as crops
              // and elements); no window = the whole scene.
              const segLen = Math.max(
                400,
                s.source_end_ms - s.source_start_ms,
              );
              const hasWin =
                (s.zoom.end_ms ?? 0) > (s.zoom.start_ms ?? 0);
              const relStart = hasWin
                ? Math.max(0, s.zoom.start_ms! - s.source_start_ms)
                : 0;
              const relEnd = hasWin
                ? Math.min(segLen, s.zoom.end_ms! - s.source_start_ms)
                : segLen;
              const setWin = (a: number, b: number) =>
                setZoomAt(i, {
                  start_ms: s.source_start_ms + Math.max(0, a),
                  end_ms:
                    s.source_start_ms +
                    Math.min(segLen, Math.max(b, a + 300)),
                });
              return (
                <div>
                  <div className="mb-1 flex items-center justify-between">
                    <span className="text-[11px] font-medium text-[var(--text-2)]">
                      Zoom timing
                    </span>
                    <span className="rounded border border-[var(--border)] px-1.5 text-xs">
                      {mmss((s.source_start_ms + relStart) / 1000)}–
                      {mmss((s.source_start_ms + relEnd) / 1000)}
                    </span>
                  </div>
                  {(
                    [
                      ["Zoom in at", relStart, (v: number) => setWin(v, relEnd)],
                      ["Zoom out at", relEnd, (v: number) => setWin(Math.min(relStart, v - 300), v)],
                    ] as const
                  ).map(([label, val, on]) => (
                    <div key={label} className="flex items-center gap-2">
                      <span className="w-16 flex-none text-[11px] text-[var(--text-3)]">
                        {label}
                      </span>
                      <input
                        type="range"
                        min={0}
                        max={segLen}
                        step={100}
                        value={val}
                        onChange={(e) => on(Number(e.target.value))}
                        className="w-full accent-[#1E8F8E]"
                      />
                    </div>
                  ))}
                  {hasWin && (
                    <button
                      onClick={() =>
                        setZoomAt(i, {
                          start_ms: undefined,
                          end_ms: undefined,
                        })
                      }
                      className="mt-1 text-[11px] text-[var(--text-3)] underline"
                    >
                      Reset — zoom the whole scene
                    </button>
                  )}
                </div>
              );
            })()}
          </div>
        )}
      </div>
    );
  }
}

function BackgroundPanel({
  spec,
  patchSpec,
}: {
  spec: EditSpec;
  patchSpec: (p: Partial<EditSpec>) => void;
}) {
  const cur = spec.background?.enabled ? spec.background.style : "none";
  const pick = (id: string) =>
    patchSpec({
      background:
        id === "none"
          ? { enabled: false, style: spec.background?.style ?? "indigo" }
          : { enabled: true, style: id },
    });
  return (
    <div className="space-y-4">
      <p className="text-xs text-[var(--text-3)]">
        Put the recording on a colored backdrop — it renders inset with padding
        instead of full-bleed on black. Applies to the preview and the generated
        video.
      </p>
      <div className="grid grid-cols-2 gap-2">
        {[
          { id: "none", label: "None — full bleed", css: "#0b0f1a" },
          ...BG_PRESETS,
        ].map((p) => (
          <button
            key={p.id}
            onClick={() => pick(p.id)}
            className={`rounded-xl border p-2 text-left transition-all ${cur === p.id
              ? "border-[#1E8F8E] ring-2 ring-[#1E8F8E]/40"
              : "border-[var(--border)] hover:bg-[var(--hover)]"
              }`}
          >
            <span
              className="mb-1.5 block h-12 w-full rounded-lg"
              style={{ background: p.css }}
            >
              {p.id !== "none" && (
                <span className="flex h-full items-center justify-center">
                  <span className="h-7 w-3/5 rounded-sm bg-white/85 shadow" />
                </span>
              )}
            </span>
            <span className="text-xs font-medium">{p.label}</span>
          </button>
        ))}
      </div>

      <p className="border-t border-[var(--border)] pt-4 text-xs text-[var(--text-3)]">
        Background music is in the <b>Media</b> tab — pick a track from your library.
      </p>
    </div>
  );
}

function ElementsPanel({
  spec,
  selEl,
  setSelEl,
  addElement,
  updateElement,
  deleteElement,
  totalMs,
  cur,
  projectId,
}: {
  spec: EditSpec;
  selEl: string | null;
  setSelEl: (id: string | null) => void;
  addElement: (t: EditElement["type"], mediaKey?: string) => void;
  updateElement: (id: string, p: Partial<EditElement>) => void;
  deleteElement: (id: string) => void;
  totalMs: number;
  cur: number;
  projectId: string;
}) {
  const [imageUploading, setImageUploading] = useState(false);
  const [imageError, setImageError] = useState<string | null>(null);
  const els = spec.elements ?? [];
  const sel = els.find((e) => e.id === selEl) ?? null;
  // Ceiling for start_ms/end_ms sliders matches the actual video duration exactly (in centiseconds)
  const elMaxMs = Math.max(100, Math.round(totalMs / 10) * 10);
  return (
    <div className="space-y-4">
      <p className="text-xs text-[var(--text-3)]">
        Add text, a highlight box, or an image overlay, then drag/resize it on the preview.
      </p>
      <div className="flex flex-wrap gap-2">
        <button
          onClick={() => addElement("text")}
          className="btn btn-secondary btn-sm"
        >
          + Text
        </button>
        <button
          onClick={() => addElement("box")}
          className="btn btn-secondary btn-sm"
        >
          + Highlight box
        </button>
        <label className="btn btn-secondary btn-sm cursor-pointer">
          {imageUploading ? <Spinner /> : "+ Image"}
          <input
            type="file"
            accept="image/*"
            className="hidden"
            disabled={imageUploading}
            onChange={async (e) => {
              const file = e.target.files?.[0];
              if (!file) return;
              setImageUploading(true);
              setImageError(null);
              try {
                const ext = file.name.split(".").pop() || "png";
                const storageKey = await uploadMedia(
                  `projects/${projectId}/element_${Date.now()}.${ext}`,
                  file,
                );
                addElement("image", storageKey);
              } catch (err) {
                setImageError(err instanceof Error ? err.message : String(err));
              } finally {
                setImageUploading(false);
                e.target.value = "";
              }
            }}
          />
        </label>
      </div>
      {imageError && (
        <p className="text-xs text-red-500">{imageError}</p>
      )}
      {els.length === 0 && (
        <p className="text-xs text-[var(--text-3)]">No elements yet.</p>
      )}
      <div className="space-y-1.5">
        {els.map((el) => (
          <button
            key={el.id}
            onClick={() => setSelEl(el.id)}
            className={`flex w-full items-center gap-2 rounded-xl border px-3 py-2 text-left text-sm ${selEl === el.id
              ? "border-[#1E8F8E]/40 bg-[#1E8F8E]/5"
              : "border-[var(--border)] hover:bg-[var(--hover)]"
              }`}
          >
            <span className="text-xs uppercase text-[var(--text-3)]">
              {el.type}
            </span>
            <span className="truncate">
              {el.type === "text"
                ? el.text || "Text"
                : el.type === "box"
                  ? "Highlight"
                  : "Image"}
            </span>
          </button>
        ))}
      </div>
      {sel && (
        <div className="space-y-3 rounded-xl border border-[var(--border)] p-3">
          {sel.type === "text" && (
            <div>
              <div className="label mb-1">Text</div>
              <input
                value={sel.text ?? ""}
                onChange={(e) =>
                  updateElement(sel.id, { text: e.target.value })
                }
                className="input"
              />
            </div>
          )}
          {sel.type === "image" && (
            <div className="space-y-2">
              <div className="label mb-1">Image</div>
              {sel.media_key && (
                <div className="relative flex h-28 w-full items-center justify-center overflow-hidden rounded-lg border border-[var(--border)] bg-black/40">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    src={mediaUrl(sel.media_key)}
                    alt="Element"
                    className="max-h-full max-w-full object-contain"
                  />
                </div>
              )}
              <div className="flex items-center gap-2">
                <label className="btn btn-secondary btn-sm flex-1 cursor-pointer justify-center">
                  {imageUploading ? <Spinner /> : "Replace image"}
                  <input
                    type="file"
                    accept="image/*"
                    className="hidden"
                    disabled={imageUploading}
                    onChange={async (e) => {
                      const file = e.target.files?.[0];
                      if (!file) return;
                      setImageUploading(true);
                      setImageError(null);
                      try {
                        const ext = file.name.split(".").pop() || "png";
                        const storageKey = await uploadMedia(
                          `projects/${projectId}/element_${Date.now()}.${ext}`,
                          file,
                        );
                        updateElement(sel.id, { media_key: storageKey });
                      } catch (err) {
                        setImageError(err instanceof Error ? err.message : String(err));
                      } finally {
                        setImageUploading(false);
                        e.target.value = "";
                      }
                    }}
                  />
                </label>
                <button
                  onClick={() => deleteElement(sel.id)}
                  className="btn btn-ghost btn-sm text-red-500"
                >
                  🗑 Delete
                </button>
              </div>
            </div>
          )}
          {sel.type !== "image" && (
            <div className="flex items-center gap-3">
              <span className="label">Color</span>
              <input
                type="color"
                value={sel.color ?? (sel.type === "box" ? "#1E8F8E" : "#111827")}
                onChange={(e) => updateElement(sel.id, { color: e.target.value })}
                className="h-7 w-10 rounded border border-[var(--border)] bg-transparent"
              />
              <button
                onClick={() => deleteElement(sel.id)}
                className="btn btn-ghost btn-sm ml-auto text-red-500"
              >
                🗑 Delete
              </button>
            </div>
          )}
          <div className="border-t border-[var(--border)] pt-3">
            <label className="flex items-center justify-between">
              <span className="text-sm">Show only for a time range</span>
              <input
                type="checkbox"
                checked={(sel.end_ms ?? 0) > (sel.start_ms ?? 0)}
                onChange={(e) =>
                  updateElement(
                    sel.id,
                    e.target.checked
                      ? {
                        start_ms: Math.min(
                          elMaxMs,
                          Math.max(0, Math.round((cur * 1000) / 10) * 10),
                        ),
                        end_ms: Math.min(
                          elMaxMs,
                          Math.max(
                            Math.round((cur * 1000) / 10) * 10 + 500,
                            Math.round(Math.min(elMaxMs / 1000, cur + 5) * 100) * 10,
                          ),
                        ),
                      }
                      : { start_ms: 0, end_ms: 0 },
                  )
                }
                className="h-4 w-8 accent-[#1E8F8E]"
              />
            </label>
            {(sel.end_ms ?? 0) > (sel.start_ms ?? 0) && (
              <div className="mt-2 space-y-2">
                {(["From", "To"] as const).map((which) => {
                  const rawVal =
                    which === "From" ? (sel.start_ms ?? 0) : (sel.end_ms ?? 0);
                  const val = Math.min(
                    elMaxMs,
                    Math.max(0, Math.round(rawVal / 10) * 10),
                  );
                  return (
                    <div key={which} className="flex items-center gap-2">
                      <span className="w-9 text-xs text-[var(--text-3)]">
                        {which}
                      </span>
                      <input
                        type="range"
                        min={0}
                        max={elMaxMs}
                        step={10}
                        value={val}
                        onChange={(e) => {
                          const v = Number(e.target.value);
                          updateElement(
                            sel.id,
                            which === "From"
                              ? {
                                start_ms: Math.min(
                                  v,
                                  Math.max(0, (sel.end_ms ?? elMaxMs) - 50),
                                ),
                              }
                              : {
                                end_ms: Math.min(
                                  Math.max(v, (sel.start_ms ?? 0) + 50),
                                  elMaxMs,
                                ),
                              },
                          );
                        }}
                        className="flex-1 accent-[#1E8F8E]"
                      />
                      <span className="w-14 text-right font-mono text-xs text-[var(--text-2)]">
                        {clock(val / 1000)}
                      </span>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

// Ruler steps (seconds) — the smallest one that leaves room for a label wins.
const RULER_STEPS = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600];
const RULER_MIN_PX = 72;
const TL_ZOOM_MAX = 12;

// The overview timeline. Every row shares ONE horizontal scroller (they used
// to scroll separately and drift out of line), positions are % of the zoomed
// inner width so the blocks' drag maths ([data-track] width) is unchanged, and
// Ctrl/⌘ + wheel zooms around the pointer. While playing, the view follows the
// playhead.
function TimelineTracks({
  sectionRef,
  spec,
  frames,
  source,
  totalMs,
  cur,
  dur,
  playing,
  activeIdx,
  selIdx,
  useOriginal,
  tlZoom,
  setTlZoom,
  height,
  seekTo,
  onSelect,
  onMove,
  onResize,
  onResizeStart,
  onZoomMove,
  onOverlayRange,
  onOverlaySelect,
}: {
  sectionRef?: React.RefObject<HTMLElement>;
  spec: EditSpec;
  frames: Frame[];
  source: string | null;
  totalMs: number;
  cur: number;
  dur: number;
  playing: boolean;
  activeIdx: number;
  selIdx: number;
  useOriginal: boolean;
  tlZoom: number;
  setTlZoom: (z: number) => void;
  height: number; // max height of the tracks area, in px
  seekTo: (s: number) => void;
  onSelect: (i: number) => void;
  onMove: (i: number, startMs: number) => void;
  onResize: (i: number, endMs: number) => void;
  onResizeStart: (i: number, startMs: number) => void;
  onZoomMove: (id: string, startMs: number) => void;
  onOverlayRange: (id: string, startMs: number, endMs: number) => void;
  onOverlaySelect: (id: string) => void;
}) {
  const peaks = useWaveform(source, 400);
  const scrollRef = useRef<HTMLDivElement>(null);
  const [viewW, setViewW] = useState(0);
  const zoomRef = useRef(tlZoom);
  zoomRef.current = tlZoom;
  const scrub = useRef(false);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setViewW(el.clientWidth));
    ro.observe(el);
    setViewW(el.clientWidth);
    // native listener: React's wheel handler is passive and can't stop the page scroll
    const onWheel = (e: WheelEvent) => {
      if (!(e.ctrlKey || e.metaKey)) return;
      e.preventDefault();
      const old = zoomRef.current;
      const next = Math.min(TL_ZOOM_MAX, Math.max(1, old * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
      const x = e.clientX - el.getBoundingClientRect().left;
      const anchor = (el.scrollLeft + x) / (el.clientWidth * old); // 0..1 under the pointer
      setTlZoom(Math.round(next * 100) / 100);
      requestAnimationFrame(() => {
        el.scrollLeft = anchor * el.clientWidth * next - x;
      });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      ro.disconnect();
      el.removeEventListener("wheel", onWheel);
    };
  }, [setTlZoom]);

  // keep the playhead in view — while playing, and after a seek or scene pick
  // lands it off-screen (not while scrubbing the ruler, which is in view anyway)
  const innerW = viewW * tlZoom;
  const headX = (cur * 1000 / totalMs) * innerW;
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || tlZoom <= 1 || scrub.current) return;
    if (headX < el.scrollLeft || headX > el.scrollLeft + el.clientWidth - 40)
      el.scrollLeft = Math.max(0, headX - (playing ? 80 : el.clientWidth / 3));
  }, [headX, playing, tlZoom]);

  const totalSec = totalMs / 1000;
  const pxPerSec = innerW / Math.max(0.001, totalSec);
  const step = RULER_STEPS.find((s) => s * pxPerSec >= RULER_MIN_PX) ?? RULER_STEPS[RULER_STEPS.length - 1];
  const ticks: number[] = [];
  for (let t = 0; t <= totalSec + 1e-6 && ticks.length < 2000; t += step) ticks.push(t);
  const tickLabel = (t: number) => (step < 1 ? `${mmss(t)}.${Math.round((t % 1) * 10)}` : mmss(t));

  // drag on the ruler to scrub
  const seekAt = (e: React.PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const f = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
    seekTo(f * totalSec);
  };

  const blocks = spec.segments.map((s, i) => {
    const left = (s.source_start_ms / totalMs) * 100;
    const width = Math.max(
      0.4,
      ((Math.max(s.source_end_ms, s.source_start_ms + 400) - s.source_start_ms) / totalMs) * 100,
    );
    return { s, i, left, width, text: eff(s) };
  });
  const ROWS: { label: string; icon: string; render: () => React.ReactNode }[] = [
    {
      label: "Video",
      icon: "▣",
      render: () => (
        <>
          {/* real frame thumbnails behind the selectable/draggable scene blocks */}
          <Filmstrip frames={frames} className="rounded-md opacity-90" />
          {blocks.map((b) => (
            <DraggableBlock
              key={b.s.step_id}
              b={b}
              totalMs={totalMs}
              active={selIdx === b.i}
              live={activeIdx === b.i}
              skipped={!!b.s.skipped}
              onSeek={() => onSelect(b.i)}
              onMove={(startMs) => onMove(b.i, startMs)}
              onResize={(endMs) => onResize(b.i, endMs)}
              onResizeStart={(startMs) => onResizeStart(b.i, startMs)}
            />
          ))}
        </>
      ),
    },
    {
      label: "Audio",
      icon: "〰",
      render: () => (
        <div className="absolute inset-x-1 top-1/2 h-7 -translate-y-1/2 text-[var(--brand-2)]">
          <Waveform peaks={peaks} className="opacity-80" />
        </div>
      ),
    },
    {
      label: "Voice",
      icon: "🎙",
      render: () =>
        useOriginal
          ? null
          : blocks.map((b) => (
            <TlBlock
              key={b.s.step_id}
              b={b}
              active={selIdx === b.i}
              onClick={() => onSelect(b.i)}
              tone="voice"
            />
          )),
    },
    {
      label: "Captions",
      icon: "CC",
      render: () =>
        spec.captions.enabled
          ? blocks.map((b) => (
            <TlBlock
              key={b.s.step_id}
              b={b}
              active={false}
              onClick={() => onSelect(b.i)}
              tone="cap"
              label={b.text}
            />
          ))
          : null,
    },
    {
      label: "Media",
      icon: "🖼",
      render: () => (
        <TlMediaTrack
          spec={spec}
          totalMs={totalMs}
          curMs={cur * 1000}
          seekTo={seekTo}
          onRange={onOverlayRange}
          onSelect={onOverlaySelect}
        />
      ),
    },
    {
      label: "Zoom",
      icon: "⛶",
      render: () => (
        <>
          {/* standalone timeline zooms: fixed-duration blocks, drag to move */}
          {(spec.zooms ?? []).map((z) => (
            <TlZoomBlock
              key={z.id}
              z={z}
              totalMs={totalMs}
              active={cur * 1000 >= z.start_ms && cur * 1000 < z.end_ms}
              onMove={(startMs) => onZoomMove(z.id, startMs)}
              onSeek={() => seekTo(z.start_ms / 1000)}
            />
          ))}
          {renderSceneZoomBars()}
        </>
      ),
    },
  ];
  function renderSceneZoomBars() {
    return blocks
      .filter((b) => b.s.zoom.enabled)
      .map((b) => {
        // the bar spans exactly where the zoom runs: its time window when
        // set, else the whole scene
        const z = b.s.zoom;
        const hasWin = (z.end_ms ?? 0) > (z.start_ms ?? 0);
        const s0 = hasWin ? z.start_ms! : b.s.source_start_ms;
        const s1 = hasWin ? z.end_ms! : b.s.source_end_ms;
        const live = cur * 1000 >= s0 && cur * 1000 < s1;
        return (
          <div
            key={b.s.step_id}
            onClick={() => seekTo(s0 / 1000)}
            style={{
              left: `${(s0 / totalMs) * 100}%`,
              width: `${Math.max(0.75, ((s1 - s0) / totalMs) * 100)}%`,
            }}
            className={`absolute top-1/2 flex h-5 -translate-y-1/2 cursor-pointer items-center justify-center rounded-full text-[10px] text-[var(--text)] ${live
              ? "bg-amber-500 ring-2 ring-amber-600 shadow-[0_0_8px_rgba(245,158,11,0.8)]"
              : "bg-amber-400/60"
              }`}
            title={`zoom ${mmss(s0 / 1000)}–${mmss(s1 / 1000)}`}
          >
            ⛶
          </div>
        );
      });
  }

  const ROW_H = "h-9";
  return (
    <section
      ref={sectionRef}
      className="shrink-0 overflow-y-auto border-t border-[var(--border)] bg-[var(--card)]"
      // height comes from the grip above the timeline toolbar (see tlHeight in VideoEditor)
      style={{ maxHeight: height > 0 ? height + 36 : 0 }}
    >
      <div className="flex pb-2">
        {/* track labels */}
        <div className="w-[104px] shrink-0 border-r border-[var(--border)]">
          <div className="sticky top-0 z-20 h-7 border-b border-[var(--border)] bg-[var(--card)]" />
          {ROWS.map((row) => (
            <div key={row.label} className={`mt-1.5 flex ${ROW_H} items-center gap-2 px-3 text-xs font-medium text-[var(--text-2)]`}>
              <span className="w-4 text-center text-[11px] text-[var(--text-3)]">{row.icon}</span>
              {row.label}
            </div>
          ))}
        </div>

        {/* one scroller for the ruler and every row */}
        <div ref={scrollRef} className="min-w-0 flex-1 overflow-x-auto overflow-y-hidden">
          <div className="relative px-0" style={{ width: `${tlZoom * 100}%`, minWidth: "100%" }}>
            {/* ruler: click or drag to scrub */}
            <div
              className="sticky top-0 z-20 h-7 cursor-pointer select-none border-b border-[var(--border)] bg-[var(--card)] text-[10px] text-[var(--text-3)]"
              onPointerDown={(e) => {
                scrub.current = true;
                e.currentTarget.setPointerCapture(e.pointerId);
                seekAt(e);
              }}
              onPointerMove={(e) => scrub.current && seekAt(e)}
              onPointerUp={() => (scrub.current = false)}
              onPointerCancel={() => (scrub.current = false)}
            >
              {ticks.map((t) => (
                <div key={t} className="absolute inset-y-0" style={{ left: `${(t / totalSec) * 100}%` }}>
                  <span className="absolute bottom-0 h-2 w-px bg-[var(--border-strong)]" />
                  {[1, 2, 3, 4].map((k) => (
                    <span
                      key={k}
                      className="absolute bottom-0 h-1 w-px bg-[var(--border)]"
                      style={{ left: (k * step * pxPerSec) / 5 }}
                    />
                  ))}
                  <span className="absolute left-1 top-1 whitespace-nowrap">{tickLabel(t)}</span>
                </div>
              ))}
            </div>

            {ROWS.map((row) => (
              <div key={row.label} data-track className={`relative mt-1.5 ${ROW_H} rounded-lg bg-[var(--bg)]`}>
                {row.render()}
              </div>
            ))}

            {/* playhead across the ruler and every row */}
            {dur > 0 && (
              <div
                style={{ left: `${Math.min(100, (cur / totalSec) * 100)}%` }}
                className="pointer-events-none absolute bottom-0 top-0 z-30 w-0.5 -translate-x-1/2 bg-[var(--brand)]"
              >
                <span className="absolute -top-0 left-1/2 -translate-x-1/2 whitespace-nowrap rounded bg-[var(--brand)] px-1 py-px font-mono text-[9px] text-white">
                  {clock(cur)}
                </span>
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}

function TimelineToolbar({
  onUndo,
  onRedo,
  canUndo,
  canRedo,
  onSplit,
  onSkip,
  skipActive,
  onDuplicate,
  onDelete,
  tlZoom,
  setTlZoom,
  onFit,
  trailing,
}: {
  onUndo: () => void;
  onRedo: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onSplit: () => void;
  onSkip: () => void;
  skipActive: boolean;
  onDuplicate: () => void;
  onDelete: () => void;
  tlZoom: number;
  setTlZoom: (n: number) => void;
  onFit?: () => void;
  trailing?: React.ReactNode;
}) {
  return (
    <div className="mb-2 flex items-center gap-1 text-[var(--text-2)]">
      <button
        onClick={onUndo}
        disabled={!canUndo}
        title="Undo (⌘Z)"
        className="btn btn-ghost btn-sm"
      >
        ↶ Undo
      </button>
      <button
        onClick={onRedo}
        disabled={!canRedo}
        title="Redo (⌘⇧Z)"
        className="btn btn-ghost btn-sm"
      >
        ↷ Redo
      </button>
      <button
        onClick={onSplit}
        className="btn btn-ghost btn-sm"
        title="Split scene at playhead"
      >
        ✂ Split
      </button>
      <button
        onClick={onSkip}
        className={`btn btn-ghost btn-sm ${skipActive ? "text-[#1E8F8E]" : ""}`}
        title="Skip scene — kept on the timeline but jumped over on playback & render"
      >
        {skipActive ? "↩ Unskip" : "⤼ Skip"}
      </button>
      <button
        onClick={onDuplicate}
        className="btn btn-ghost btn-sm"
        title="Duplicate scene"
      >
        ⧉ Duplicate
      </button>
      <button
        onClick={onDelete}
        className="btn btn-ghost btn-sm"
        title="Delete scene"
      >
        🗑 Delete
      </button>
      <div className="mx-2 h-4 w-px bg-[var(--border)]" />
      <span className="text-xs text-[var(--text-3)]" title="Snap (coming soon)">
        Snap
      </span>
      <div className="ml-auto flex items-center gap-2">
        <span className="text-xs text-[var(--text-3)]">Zoom</span>
        <input
          type="range"
          min={0.25}
          max={8}
          step={0.25}
          value={tlZoom}
          onChange={(e) => setTlZoom(Number(e.target.value))}
          className="w-28 accent-[#1E8F8E]"
        />
        <button
          onClick={() => (onFit ? onFit() : setTlZoom(1))}
          className="btn btn-ghost btn-sm"
          title="Zoom out until the whole recording fits the page"
        >
          Fit
        </button>
        {trailing}
      </div>
    </div>
  );
}

// Trim mode: a focused single track (video + waveform baked into each clip),
// swapped in for the full multi-row timeline — same inline editing, no popup.
// A layout item is one segment placed on the compressed (gap-free) effective
// timeline: `start`/`end` are effective ms, `idx` is its real index in spec.segments.
type TrimLayoutItem = PackedItem;
// Trim track scale at zoom 1: the track is at least this wide per second of
// footage and scrolls sideways, instead of squeezing the whole recording into
// the page width (unreadable on a long recording). The Zoom slider multiplies it.
const TRIM_PX_PER_SEC = 24;

/** The Trim / Crop view's frame. Those views size to their content; this adds the
 *  same top grip as the overview timeline (whose grip lives on the tool-chip row,
 *  hidden while a tool is open): drag up for more room, down to give it to the
 *  preview, double-click for the natural height. Remembered per browser. */
const TOOL_H_KEY = "tl.toolHeight";
function ToolDock({ children }: { children: React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const drag = useRef<{ y0: number; h0: number } | null>(null);
  const [h, setH] = useState<number | null>(() => {
    try {
      const v = Number(localStorage.getItem(TOOL_H_KEY));
      return v > 0 ? v : null;
    } catch {
      return null;
    }
  });
  const store = (v: number | null) => {
    try {
      if (v == null) localStorage.removeItem(TOOL_H_KEY);
      else localStorage.setItem(TOOL_H_KEY, String(Math.round(v)));
    } catch {
      /* storage blocked — the size just won't persist */
    }
  };
  return (
    <div
      ref={ref}
      className="relative flex-none overflow-y-auto"
      style={h != null ? { height: h } : undefined}
    >
      <div
        onPointerDown={(e) => {
          drag.current = { y0: e.clientY, h0: ref.current?.getBoundingClientRect().height ?? 0 };
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onPointerMove={(e) => {
          const d = drag.current;
          if (!d) return;
          const max = Math.round(window.innerHeight * 0.7);
          setH(Math.max(80, Math.min(max, d.h0 + (d.y0 - e.clientY))));
        }}
        onPointerUp={() => {
          if (!drag.current) return;
          drag.current = null;
          store(ref.current?.getBoundingClientRect().height ?? null);
        }}
        onPointerCancel={() => {
          drag.current = null;
        }}
        onDoubleClick={() => {
          setH(null);
          store(null);
        }}
        title="Drag to resize. Double-click to reset."
        className="group sticky top-0 z-30 -mb-3 flex h-3 cursor-ns-resize touch-none items-center justify-center"
      >
        <span className="h-1 w-12 rounded-full bg-[var(--border)] transition-colors group-hover:bg-[#1E8F8E]" />
      </div>
      {children}
    </div>
  );
}

function TrimTrack({
  sectionRef,
  spec,
  source,
  cur,
  dur,
  activeIdx,
  tlZoom,
  setTlZoom,
  seekTo,
  onMoveBoundary,
  onFinalizeBoundary,
  onDelete,
  onDuplicate,
  onSkip,
  onSplit,
  onUndo,
  onRedo,
  canUndo,
  canRedo,
  onDone,
}: {
  sectionRef?: React.RefObject<HTMLElement>;
  spec: EditSpec;
  source: string | null;
  cur: number;
  dur: number;
  activeIdx: number;
  tlZoom: number;
  setTlZoom: (n: number) => void;
  seekTo: (s: number) => void;
  onMoveBoundary: (
    leftIdx: number | null,
    rightIdx: number | null,
    ms: number,
  ) => void;
  onFinalizeBoundary: (leftIdx: number | null, rightIdx: number | null) => void;
  onDelete: () => void;
  onDuplicate: () => void;
  onSkip: () => void;
  onSplit: () => void;
  onUndo: () => void;
  onRedo: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onDone: () => void;
}) {
  const frames = useFilmstrip(source, 48);
  const peaks = useWaveform(source, 400);
  const trackRef = useRef<HTMLDivElement>(null);
  const skipActive = activeIdx >= 0 && !!spec.segments[activeIdx]?.skipped;
  const activeSeg = activeIdx >= 0 ? spec.segments[activeIdx] : null;

  // Pack every segment back-to-back in "effective" time — no gaps, even if the
  // source has silence between them — same feel as the old Trim popup. The
  // Crop track shares this layout (lib/segments.ts) so both views match.
  const layout = useMemo(() => packSegments(spec.segments), [spec.segments]);
  const effToSource = (eff: number) => packedToSource(layout, eff);
  const sourceToEff = (srcMs: number) => sourceToPacked(layout, srcMs);
  const effAtClientX = (clientX: number) => {
    const r = trackRef.current?.getBoundingClientRect();
    if (!r) return 0;
    return (
      Math.max(0, Math.min(1, (clientX - r.left) / r.width)) * layout.total
    );
  };

  // Scrub by dragging anywhere on the track background (not a block's edge handle).
  const scrubbing = useRef(false);
  const onTrackDown = (e: React.PointerEvent) => {
    scrubbing.current = true;
    (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
    seekTo(effToSource(effAtClientX(e.clientX)) / 1000);
  };
  const onTrackMove = (e: React.PointerEvent) => {
    if (!scrubbing.current) return;
    seekTo(effToSource(effAtClientX(e.clientX)) / 1000);
  };
  const onTrackUp = () => {
    scrubbing.current = false;
  };

  const playheadPct = Math.min(
    100,
    (sourceToEff(cur * 1000) / layout.total) * 100,
  );

  // Sideways-scrolling track: never narrower than the page, and never squeezed
  // below TRIM_PX_PER_SEC × zoom per second of footage.
  const scrollRef = useRef<HTMLDivElement>(null);
  const totalSec = layout.total / 1000;
  const trackWidth = `max(100%, ${Math.round(totalSec * TRIM_PX_PER_SEC * tlZoom)}px)`;
  // ruler labels spaced at least ~64px apart at the current scale
  const pxPerSec = TRIM_PX_PER_SEC * tlZoom;
  const tickEvery =
    [1, 2, 5, 10, 15, 30, 60, 120, 300].find((s) => s * pxPerSec >= 64) ?? 300;
  const ticks: number[] = [];
  for (let t = 0; t <= totalSec; t += tickEvery) ticks.push(t);
  // "Fit" = the zoom at which the whole recording just fills the visible width
  const fitZoom = () => {
    const sc = scrollRef.current;
    if (!sc || totalSec <= 0) return 1;
    const z = sc.clientWidth / (totalSec * TRIM_PX_PER_SEC);
    return Math.max(0.25, Math.min(8, Math.floor(z * 4) / 4));
  };
  // keep the playhead in view as it moves (playing or seeking), but never
  // fight a drag-scrub, whose pointer maths is relative to the track itself
  useEffect(() => {
    const sc = scrollRef.current;
    const tr = trackRef.current;
    if (!sc || !tr || scrubbing.current) return;
    const x = (playheadPct / 100) * tr.offsetWidth;
    const margin = 40;
    if (x < sc.scrollLeft + margin || x > sc.scrollLeft + sc.clientWidth - margin) {
      sc.scrollTo({ left: Math.max(0, x - sc.clientWidth * 0.3) });
    }
  }, [playheadPct]);

  return (
    <section
      ref={sectionRef}
      className="border-t border-[var(--border)] bg-[var(--card)] px-6 py-3"
    >
      <TimelineToolbar
        onUndo={onUndo}
        onRedo={onRedo}
        canUndo={canUndo}
        canRedo={canRedo}
        onSplit={onSplit}
        onSkip={onSkip}
        skipActive={skipActive}
        onDuplicate={onDuplicate}
        onDelete={onDelete}
        tlZoom={tlZoom}
        setTlZoom={setTlZoom}
        onFit={() => setTlZoom(fitZoom())}
        trailing={
          <button
            onClick={onDone}
            className="btn btn-sm bg-black text-white shadow-sm hover:bg-neutral-800"
            title="Back to the full timeline"
          >
            ✓ Done trimming
          </button>
        }
      />

      {/* selection info */}
      <div className="mt-2 flex items-center gap-3 rounded-lg bg-[var(--hover)] px-3 py-1.5 text-xs">
        {activeSeg ? (
          <>
            <span className="font-semibold text-[var(--text)]">
              Block {activeIdx + 1}
            </span>
            <span className="font-mono text-[var(--text-2)]">
              {mmss(activeSeg.source_start_ms / 1000)} –{" "}
              {mmss(activeSeg.source_end_ms / 1000)}
            </span>
            <span className="font-mono text-[var(--text-2)]">
              ·{" "}
              {(
                (activeSeg.source_end_ms - activeSeg.source_start_ms) /
                1000
              ).toFixed(1)}
              s
            </span>
            {activeSeg.skipped && (
              <span className="badge bg-slate-200 text-slate-600">skipped</span>
            )}
            <span className="text-[var(--text-3)]">
              drag its side handles to adjust the range
            </span>
          </>
        ) : (
          <span className="text-[var(--text-3)]">
            No block selected — click a block to Split / Skip / Delete it, or
            drag the timeline to scrub.
          </span>
        )}
        <span className="ml-auto font-mono text-[var(--text-2)]">
          ▶ {mmss(cur)}
        </span>
      </div>

      {/* ruler + track scroll together sideways; the track is never squeezed
          to fit the page (see TRIM_PX_PER_SEC) */}
      <div ref={scrollRef} className="mt-2 overflow-x-auto pb-2">
        <div style={{ width: trackWidth }}>
        {/* the ruler seeks too: click or drag along it */}
        <div
          className="relative h-5 cursor-ew-resize touch-none select-none text-[10px] text-[var(--text-3)]"
          onPointerDown={(e) => {
            scrubbing.current = true;
            trackRef.current?.setPointerCapture(e.pointerId);
            seekTo(effToSource(effAtClientX(e.clientX)) / 1000);
          }}
        >
          {ticks.map((t) => (
            <span
              key={t}
              style={{ left: `${(t / totalSec) * 100}%` }}
              className="absolute -translate-x-1/2"
            >
              {/* ticks sit evenly on the packed track but read in source time,
                  the clock the script, block label and player all use */}
              {mmss(effToSource(t * 1000) / 1000)}
            </span>
          ))}
        </div>

        {/* single track — clips packed with no gaps, real footage + waveform baked into each one */}
        <div
          ref={trackRef}
          data-track
          className="relative h-32 w-full touch-none select-none rounded-lg bg-white ring-1 ring-inset ring-[var(--border)]"
          onPointerDown={onTrackDown}
          onPointerMove={onTrackMove}
          onPointerUp={onTrackUp}
        >
          {layout.items.map((it, pos) => {
            const left = layout.items[pos - 1]?.idx ?? null;
            const right = layout.items[pos + 1]?.idx ?? null;
            return (
              <TrimBlock
                key={it.s.step_id}
                it={it}
                layoutTotal={layout.total}
                active={activeIdx === it.idx}
                skipped={!!it.s.skipped}
                frames={frames}
                peaks={peaks}
                dur={dur}
                curSrcMs={cur * 1000}
                onSeek={() => seekTo(it.s.source_start_ms / 1000)}
                onResizeStart={(ms) => onMoveBoundary(left, it.idx, ms)}
                onResizeEnd={(ms) => onMoveBoundary(it.idx, right, ms)}
                onFinalizeStart={() => onFinalizeBoundary(left, it.idx)}
                onFinalizeEnd={() => onFinalizeBoundary(it.idx, right)}
                effAtClientX={effAtClientX}
              />
            );
          })}
          {/* audio still decoding */}
          {peaks.length === 0 && (
            <span className="pointer-events-none absolute bottom-1 right-2 rounded bg-black/55 px-1.5 py-0.5 text-[10px] text-white/80">
              analyzing audio…
            </span>
          )}
          {/* draggable playhead: the clips cover the whole track, so a drag that
              starts on the knob must scrub instead of reaching the clip under it */}
          {dur > 0 && (
            <span
              style={{ left: `${playheadPct}%` }}
              className="pointer-events-none absolute -top-1 bottom-0 w-0.5 -translate-x-1/2 bg-[#111827]"
            >
              <span
                onPointerDown={(e) => {
                  e.stopPropagation();
                  scrubbing.current = true;
                  // capture on the track so its move/up handlers finish the drag
                  trackRef.current?.setPointerCapture(e.pointerId);
                  seekTo(effToSource(effAtClientX(e.clientX)) / 1000);
                }}
                title="Drag to seek"
                className="pointer-events-auto absolute -top-2.5 left-1/2 h-6 w-6 -translate-x-1/2 cursor-ew-resize rounded-full before:absolute before:left-1/2 before:top-1/2 before:h-3.5 before:w-3.5 before:-translate-x-1/2 before:-translate-y-1/2 before:rounded-full before:border-2 before:border-white before:bg-[#1E8F8E] before:shadow before:content-['']"
              />
            </span>
          )}
        </div>
        </div>
      </div>
      <p className="mt-1 text-[11px] text-[var(--text-3)]">
        Drag the timeline to scrub. Click a block to select it — drag its side
        handles to trim the range; the neighboring clip follows so there's never
        a gap. Split / Skip / Duplicate / Delete act on the selected clip. Click
        "Done trimming" to return to the full timeline.
      </p>
    </section>
  );
}

function TrimBlock({
  it,
  layoutTotal,
  active,
  skipped,
  frames,
  peaks,
  dur,
  curSrcMs,
  onSeek,
  onResizeStart,
  onResizeEnd,
  onFinalizeStart,
  onFinalizeEnd,
  effAtClientX,
}: {
  it: TrimLayoutItem;
  layoutTotal: number;
  active: boolean;
  skipped: boolean;
  frames: Frame[];
  peaks: number[];
  dur: number;
  curSrcMs: number;
  onSeek: () => void;
  onResizeStart: (ms: number) => void;
  onResizeEnd: (ms: number) => void;
  onFinalizeStart: () => void;
  onFinalizeEnd: () => void;
  effAtClientX: (clientX: number) => number;
}) {
  const left = (it.start / layoutTotal) * 100;
  // True width; the floor is a few px (in the style below), not a percentage —
  // 0.6% of a 21-minute recording is ~8 s, so a sub-second block was drawn
  // that wide and covered its neighbours.
  const width = (it.d / layoutTotal) * 100;
  const text = eff(it.s);
  const blkFrames = framesInRange(
    frames,
    it.s.source_start_ms,
    it.s.source_end_ms,
  );
  const blkPeaks =
    dur > 0
      ? peaksInRange(peaks, dur, it.s.source_start_ms, it.s.source_end_ms)
      : [];
  const dragEdge = useRef<"l" | "r" | null>(null);
  // Only re-split words on a REAL drag (a `move` actually fired) — a bare
  // click on the handle (pointerdown -> pointerup, no movement) must not
  // re-run the word redistribution, or every accidental tap silently
  // reshuffles/cuts words via the proportional-duration heuristic below.
  const moved = useRef(false);

  const begin = (edge: "l" | "r") => (e: React.PointerEvent<HTMLElement>) => {
    e.stopPropagation();
    dragEdge.current = edge;
    moved.current = false;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
  };
  const move = (e: React.PointerEvent<HTMLElement>) => {
    if (!dragEdge.current) return;
    e.stopPropagation();
    moved.current = true;
    // Anchor the drag to this block's own start — effective and source ms move
    // in lockstep within one block, so this maps the pointer straight to source ms.
    const ms = Math.round(
      it.s.source_start_ms + (effAtClientX(e.clientX) - it.start),
    );
    if (dragEdge.current === "l") onResizeStart(ms);
    else onResizeEnd(ms);
  };
  const end = (e: React.PointerEvent<HTMLElement>) => {
    e.stopPropagation();
    if (!dragEdge.current) return;
    if (moved.current) {
      if (dragEdge.current === "l") onFinalizeStart();
      else onFinalizeEnd();
    }
    dragEdge.current = null;
    moved.current = false;
  };

  return (
    <div
      onPointerUp={() => {
        if (!dragEdge.current) onSeek();
      }}
      style={{ left: `${left}%`, width: `max(${width}%, 6px)` }}
      title={skipped ? `Skipped — ${text}` : text}
      className={`absolute top-0 h-full overflow-hidden rounded-md bg-[#0e1116] ring-1 ring-inset ${active ? "ring-2 ring-[#1E8F8E]" : "ring-black/20"
        }`}
    >
      {/* real frames */}
      <span className="absolute inset-0 flex">
        {blkFrames.length ? (
          blkFrames.map((f, i) => (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              key={i}
              src={f.url}
              alt=""
              draggable={false}
              className="h-full flex-1 object-cover"
              style={{ minWidth: 0 }}
            />
          ))
        ) : (
          <span className="h-full w-full bg-[var(--brand-2)]" />
        )}
      </span>
      {/* start time · duration chip */}
      {width > 5 && (
        <span className="pointer-events-none absolute left-1 top-1 z-10 rounded bg-black/60 px-1 py-px font-mono text-[9px] leading-snug text-white">
          {mmss(it.s.source_start_ms / 1000)} · {(it.d / 1000).toFixed(0)}s
        </span>
      )}
      {/* real audio peaks */}
      {blkPeaks.length > 0 && (
        <span className="absolute inset-x-0 bottom-0 flex h-10 items-end gap-[1px] bg-gradient-to-t from-black/85 via-black/50 to-transparent px-0.5 pb-0.5">
          {blkPeaks.map((p, i) => {
            const barSrc =
              it.s.source_start_ms +
              ((i + 0.5) / blkPeaks.length) *
              (it.s.source_end_ms - it.s.source_start_ms);
            return (
              <span
                key={i}
                className={`flex-1 rounded-t-sm ${barSrc <= curSrcMs ? "bg-[#8b7dff]" : "bg-white/30"}`}
                style={{ height: `${Math.max(2, p * 100)}%`, minWidth: 1 }}
              />
            );
          })}
        </span>
      )}
      {/* skipped overlay */}
      {skipped && (
        <span className="absolute inset-0 flex items-center justify-center bg-[repeating-linear-gradient(45deg,rgba(17,24,39,.55),rgba(17,24,39,.55)_6px,rgba(154,161,178,.55)_6px,rgba(154,161,178,.55)_12px)]">
          {width > 6 && (
            <span className="rounded bg-black/50 px-1 text-[10px] font-medium text-white">
              ⤼ skipped
            </span>
          )}
        </span>
      )}
      {active && (
        <>
          <span
            onPointerDown={begin("l")}
            onPointerMove={move}
            onPointerUp={end}
            title="Drag to adjust start"
            className="absolute inset-y-0 -left-1.5 z-10 flex w-4 cursor-ew-resize touch-none items-center justify-center rounded-l-md bg-[#1E8F8E] hover:bg-[#5b4ce6]"
          >
            <span className="h-6 w-0.5 rounded bg-white" />
          </span>
          <span
            onPointerDown={begin("r")}
            onPointerMove={move}
            onPointerUp={end}
            title="Drag to adjust end"
            className="absolute inset-y-0 -right-1.5 z-10 flex w-4 cursor-ew-resize touch-none items-center justify-center rounded-r-md bg-[#1E8F8E] hover:bg-[#5b4ce6]"
          >
            <span className="h-6 w-0.5 rounded bg-white" />
          </span>
        </>
      )}
    </div>
  );
}

// Crop mode: swaps the timeline into a focused track for assigning each crop
// region's time window (drag its block to move, side handles to resize) —
// the box itself is dragged/resized directly on the preview above.
function CropTrack({
  sectionRef,
  source,
  cur,
  dur,
  crops,
  segments,
  cropSel,
  setCropSel,
  seekTo,
  onPatchCrop,
  onAddCrop,
  onRemoveCrop,
  onRemoveAll,
  onDone,
}: {
  sectionRef?: React.RefObject<HTMLElement>;
  source: string | null;
  cur: number;
  dur: number;
  crops: CropRegion[];
  segments: EditSegment[];
  cropSel: number;
  setCropSel: (n: number) => void;
  seekTo: (s: number) => void;
  onPatchCrop: (idx: number, patch: Partial<CropRegion>) => void;
  onAddCrop: () => void;
  onRemoveCrop: (idx: number) => void;
  onRemoveAll: () => void;
  onDone: () => void;
}) {
  const frames = useFilmstrip(source, 48);
  const stripRef = useRef<HTMLDivElement>(null);
  // Same packed clock as Trim mode: kept scenes back to back, cuts closed, so
  // the strip shows only footage the render will use. Crops stay stored in raw
  // source ms (what the render reads); only drawing and dragging go through
  // the two maps. A crop left entirely inside a cut packs to zero width and is
  // simply not drawn — it matches no scene, so it has no effect anyway.
  const layout = useMemo(() => packSegments(segments), [segments]);
  const packed = layout.items.length > 0;
  const totalMs = packed ? layout.total : Math.max(dur * 1000, 1);
  const toSrc = (ms: number) => (packed ? packedToSource(layout, ms) : ms);
  const toPacked = (ms: number) => (packed ? sourceToPacked(layout, ms) : ms);
  const srcEndMs = packed ? toSrc(totalMs) : totalMs;
  const sel = Math.min(cropSel, Math.max(0, crops.length - 1));
  const box = crops[sel] as CropRegion | undefined;
  const dragRef = useRef<null | {
    mode: "seek" | "move" | "l" | "r";
    idx: number;
    grab: number;
  }>(null);

  const msAtX = (clientX: number) => {
    const r = stripRef.current?.getBoundingClientRect();
    if (!r) return 0;
    return Math.max(0, Math.min(1, (clientX - r.left) / r.width)) * totalMs;
  };
  const stripDown = (e: React.PointerEvent) => {
    dragRef.current = { mode: "seek", idx: -1, grab: 0 };
    e.currentTarget.setPointerCapture?.(e.pointerId);
    seekTo(toSrc(msAtX(e.clientX)) / 1000);
  };
  const blockDown = (
    e: React.PointerEvent,
    idx: number,
    mode: "move" | "l" | "r",
  ) => {
    e.stopPropagation();
    setCropSel(idx);
    // The preview only shows a region's box while the playhead is inside it,
    // so picking a block from the track also moves the playhead into it.
    if (!cropActive(crops[idx], cur * 1000)) seekTo((crops[idx].start_ms ?? 0) / 1000);
    dragRef.current = {
      mode,
      idx,
      // grab offset on the packed clock, where the pointer lives
      grab: msAtX(e.clientX) - toPacked(crops[idx].start_ms ?? 0),
    };
    stripRef.current?.setPointerCapture?.(e.pointerId);
  };
  const stripMove = (e: React.PointerEvent) => {
    const d = dragRef.current;
    if (!d) return;
    const at = msAtX(e.clientX); // packed ms
    if (d.mode === "seek") {
      seekTo(toSrc(at) / 1000);
      return;
    }
    const c = crops[d.idx];
    if (!c) return;
    const s0 = c.start_ms ?? 0;
    const en = c.end_ms ?? 0;
    if (d.mode === "move") {
      // Slide the window on the packed clock, then map each edge back to
      // source separately — crossing a seam stretches the source span over
      // the cut, which is right since the cut never renders.
      const p0 = toPacked(s0);
      const width = toPacked(en) - p0;
      const ns = Math.max(0, Math.min(at - d.grab, totalMs - width));
      onPatchCrop(d.idx, {
        start_ms: Math.round(toSrc(ns)),
        end_ms: Math.round(toSrc(ns + width)),
      });
    } else if (d.mode === "l") {
      onPatchCrop(d.idx, {
        start_ms: Math.round(Math.max(0, Math.min(toSrc(at), en - 500))),
      });
    } else {
      onPatchCrop(d.idx, {
        end_ms: Math.round(Math.min(srcEndMs, Math.max(toSrc(at), s0 + 500))),
      });
    }
  };
  const stripUp = () => {
    dragRef.current = null;
  };

  const rStart = box?.start_ms ?? 0;
  const rEnd = box?.end_ms ?? 0;
  const rangeOn = rEnd > rStart;

  return (
    <section
      ref={sectionRef}
      className="border-t border-[var(--border)] bg-[var(--card)] px-6 py-3"
    >
      <div className="flex flex-wrap items-center gap-2">
        {crops.map((c, i) => {
          const ranged = (c.end_ms ?? 0) > (c.start_ms ?? 0);
          return (
            <span
              key={i}
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs ${i === sel
                ? "border-[#1E8F8E] bg-[#1E8F8E]/10 text-[var(--text)]"
                : "border-[var(--border)] text-[var(--text-2)]"
                }`}
            >
              <button
                onClick={() => {
                  setCropSel(i);
                  if (ranged) seekTo((c.start_ms ?? 0) / 1000);
                }}
              >
                Crop {i + 1}
                <span className="ml-1 font-mono text-[10px] text-[var(--text-3)]">
                  {ranged
                    ? `${mmss((c.start_ms ?? 0) / 1000)}–${mmss((c.end_ms ?? 0) / 1000)}`
                    : "whole video"}
                </span>
              </button>
              {crops.length > 1 && (
                <button
                  title="Remove this crop"
                  onClick={() => onRemoveCrop(i)}
                  className="text-[var(--text-3)] hover:text-[var(--text)]"
                >
                  ×
                </button>
              )}
            </span>
          );
        })}
        <button onClick={onAddCrop} className="btn btn-ghost btn-sm">
          ＋ Add crop
        </button>
        {crops.length > 0 && (
          <button
            onClick={onRemoveAll}
            className="btn btn-ghost btn-sm text-[var(--text-2)]"
          >
            Remove all crops
          </button>
        )}
        <button
          onClick={onDone}
          className="btn btn-sm ml-auto bg-black text-white shadow-sm hover:bg-neutral-800"
          title="Back to the full timeline"
        >
          ✓ Done cropping
        </button>
      </div>

      {box && (
        <div className="mt-2 rounded-xl border border-[var(--border)] p-3">
          <label className="flex cursor-pointer items-center justify-between">
            <span>
              <span className="text-sm font-medium">
                Crop {crops.length > 1 ? `${sel + 1} ` : ""}only a time range
              </span>
              <span className="mt-0.5 block text-xs text-[var(--text-3)]">
                Outside it the video stays uncropped — add another crop to cover
                it.
              </span>
            </span>
            <input
              type="checkbox"
              checked={rangeOn}
              onChange={(e) =>
                onPatchCrop(
                  sel,
                  e.target.checked
                    ? {
                      // 10 s of KEPT footage from the playhead, measured on the
                      // packed clock so the default window never lands in a cut
                      start_ms: Math.round(cur * 1000),
                      end_ms: Math.round(
                        Math.min(srcEndMs, toSrc(toPacked(cur * 1000) + 10_000)),
                      ),
                    }
                    : { start_ms: 0, end_ms: 0 },
                )
              }
              className="h-4 w-8 accent-[#1E8F8E]"
            />
          </label>
          {/* filmstrip timeline — drag a crop window like a trim block */}
          <div
            ref={stripRef}
            onPointerDown={stripDown}
            onPointerMove={stripMove}
            onPointerUp={stripUp}
            className="relative mt-3 h-16 touch-none select-none overflow-hidden rounded-lg bg-[#0e1116] ring-1 ring-inset ring-[var(--border)]"
          >
            {packed ? (
              // one slice of real frames per kept scene, packed edge to edge
              layout.items.map((it) => {
                const blk = framesInRange(frames, it.s.source_start_ms, it.s.source_end_ms);
                return (
                  <span
                    key={it.s.step_id}
                    style={{
                      left: `${(it.start / totalMs) * 100}%`,
                      width: `${Math.max(0.3, (it.d / totalMs) * 100)}%`,
                    }}
                    title={it.s.skipped ? "Skipped scene" : undefined}
                    className={`absolute inset-y-0 flex overflow-hidden ${it.s.skipped ? "opacity-25 grayscale" : "opacity-70"}`}
                  >
                    {blk.map((f, i) => (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        key={i}
                        src={f.url}
                        alt=""
                        draggable={false}
                        className="h-full flex-1 object-cover"
                        style={{ minWidth: 0 }}
                      />
                    ))}
                  </span>
                );
              })
            ) : (
              <Filmstrip frames={frames} className="opacity-70" />
            )}
            {crops.map((c, i) => {
              const s0 = c.start_ms ?? 0;
              const en = c.end_ms ?? 0;
              if (en <= s0) return null; // whole-video crop — no window to draw
              const p0 = toPacked(s0);
              const p1 = toPacked(en);
              if (p1 <= p0) return null; // sits entirely inside a cut — nothing to show
              const left = (p0 / totalMs) * 100;
              const width = Math.max(0.5, ((p1 - p0) / totalMs) * 100);
              const active = i === sel;
              return (
                <div
                  key={i}
                  onPointerDown={(e) => blockDown(e, i, "move")}
                  style={{ left: `${left}%`, width: `${width}%` }}
                  title={`Crop ${i + 1} · ${mmss(s0 / 1000)}–${mmss(en / 1000)} — drag to move`}
                  className={`absolute inset-y-0 cursor-grab rounded-md border bg-[#1E8F8E]/30 backdrop-brightness-110 ${active
                    ? "border-[#1E8F8E] ring-2 ring-inset ring-[#1E8F8E]"
                    : "border-white/40"
                    }`}
                >
                  {width > 7 && (
                    <span className="pointer-events-none absolute left-1.5 top-1 rounded bg-black/60 px-1 py-px font-mono text-[9px] text-white">
                      Crop {i + 1}
                    </span>
                  )}
                  {active && (
                    <>
                      <span
                        onPointerDown={(e) => blockDown(e, i, "l")}
                        title="Drag to adjust start"
                        className="absolute inset-y-0 -left-0.5 flex w-2.5 cursor-ew-resize items-center justify-center rounded-l-md bg-[#1E8F8E]"
                      >
                        <span className="h-6 w-0.5 rounded bg-white" />
                      </span>
                      <span
                        onPointerDown={(e) => blockDown(e, i, "r")}
                        title="Drag to adjust end"
                        className="absolute inset-y-0 -right-0.5 flex w-2.5 cursor-ew-resize items-center justify-center rounded-r-md bg-[#1E8F8E]"
                      >
                        <span className="h-6 w-0.5 rounded bg-white" />
                      </span>
                    </>
                  )}
                </div>
              );
            })}
            {/* playhead */}
            <span
              style={{
                left: `${Math.min(100, (toPacked(cur * 1000) * 100) / totalMs)}%`,
              }}
              className="pointer-events-none absolute inset-y-0 w-px bg-white"
            />
          </div>
          <p className="mt-1.5 text-right font-mono text-[11px] text-[var(--text-3)]">
            {rangeOn
              ? `Crop ${crops.length > 1 ? sel + 1 : ""} applies ${mmss(rStart / 1000)} – ${mmss(rEnd / 1000)}`
              : "applies to the whole video"}
          </p>
        </div>
      )}
      <p className="mt-2 text-[11px] text-[var(--text-3)]">
        Drag the box on the video preview above to position or resize this crop.
        Click a chip to switch which region you're editing, or drag its block
        below to change when it applies. Click "Done cropping" when finished.
      </p>
    </section>
  );
}

/** A standalone timeline zoom on the Zoom track: fixed width (its duration is
 * edited in the Zoom tab), dragged horizontally to reposition; a plain click
 * seeks to its start. */
function TlZoomBlock({
  z,
  totalMs,
  active,
  onMove,
  onSeek,
}: {
  z: ZoomRegion;
  totalMs: number;
  active: boolean;
  onMove: (startMs: number) => void;
  onSeek: () => void;
}) {
  const drag = useRef<{
    startX: number;
    orig: number;
    trackW: number;
    moved: boolean;
  } | null>(null);
  const len = z.end_ms - z.start_ms;

  return (
    <div
      onPointerDown={(e) => {
        e.stopPropagation();
        const track = e.currentTarget.closest(
          "[data-track]",
        ) as HTMLElement | null;
        drag.current = {
          startX: e.clientX,
          orig: z.start_ms,
          trackW: track?.clientWidth || 1,
          moved: false,
        };
        (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
      }}
      onPointerMove={(e) => {
        const d = drag.current;
        if (!d) return;
        const deltaMs = ((e.clientX - d.startX) / d.trackW) * totalMs;
        if (Math.abs(e.clientX - d.startX) > 3) d.moved = true;
        onMove(Math.max(0, Math.min(d.orig + deltaMs, totalMs - len)));
      }}
      onPointerUp={() => {
        const d = drag.current;
        drag.current = null;
        if (d && !d.moved) onSeek();
      }}
      style={{
        left: `${(z.start_ms / totalMs) * 100}%`,
        width: `${Math.max(0.75, (len / totalMs) * 100)}%`,
      }}
      className={`absolute top-1/2 z-[1] flex h-6 -translate-y-1/2 cursor-grab items-center justify-center gap-1 rounded-full text-[10px] font-medium text-black/80 shadow active:cursor-grabbing ${active
        ? "bg-amber-500 ring-2 ring-amber-600 shadow-[0_0_8px_rgba(245,158,11,0.8)]"
        : "bg-amber-400/80 ring-1 ring-amber-500/60"
        }`}
      title={`zoom ${Math.round(z.scale * 100)}% · ${mmss(z.start_ms / 1000)}–${mmss(z.end_ms / 1000)} — drag to move`}
    >
      ⛶
    </div>
  );
}

function DraggableBlock({
  b,
  totalMs,
  active,
  live,
  skipped,
  onSeek,
  onMove,
  onResize,
  onResizeStart,
}: {
  b: { s: EditSegment; i: number; left: number; width: number; text: string };
  totalMs: number;
  active: boolean; // selected: handles always shown
  live?: boolean; // under the playhead
  skipped?: boolean;
  onSeek: () => void;
  onMove: (startMs: number) => void;
  onResize: (endMs: number) => void;
  onResizeStart: (startMs: number) => void;
}) {
  const drag = useRef<{
    mode: "move" | "resize" | "resize-start";
    startX: number;
    orig: number;
    trackW: number;
    moved: boolean;
  } | null>(null);
  const [dragMode, setDragMode] = useState<null | "move" | "resize" | "resize-start">(null);

  const begin =
    (mode: "move" | "resize" | "resize-start") =>
      (e: React.PointerEvent<HTMLElement>) => {
        e.stopPropagation();
        const track = e.currentTarget.closest(
          "[data-track]",
        ) as HTMLElement | null;
        const trackW = track?.clientWidth || 1;
        drag.current = {
          mode,
          startX: e.clientX,
          orig:
            mode === "move" || mode === "resize-start"
              ? b.s.source_start_ms
              : b.s.source_end_ms,
          trackW,
          moved: false,
        };
        (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
      };

  const move = (e: React.PointerEvent<HTMLElement>) => {
    const d = drag.current;
    if (!d) return;
    const deltaMs = ((e.clientX - d.startX) / d.trackW) * totalMs;
    if (Math.abs(e.clientX - d.startX) > 3 && !d.moved) {
      d.moved = true;
      setDragMode(d.mode);
    }
    const len = b.s.source_end_ms - b.s.source_start_ms;
    if (d.mode === "move") {
      onMove(Math.max(0, Math.min(d.orig + deltaMs, totalMs - len)));
    } else if (d.mode === "resize-start") {
      onResizeStart(
        Math.max(0, Math.min(d.orig + deltaMs, b.s.source_end_ms - 300)),
      );
    } else {
      onResize(
        Math.max(
          b.s.source_start_ms + 300,
          Math.min(d.orig + deltaMs, totalMs),
        ),
      );
    }
  };

  const end = () => {
    const d = drag.current;
    drag.current = null;
    setDragMode(null);
    if (d && !d.moved) onSeek(); // treat a non-drag as a click-to-seek
  };

  const lenS = (b.s.source_end_ms - b.s.source_start_ms) / 1000;
  const handle = `absolute top-0 z-10 flex h-full w-3 cursor-ew-resize items-center justify-center bg-[var(--brand)] transition-opacity ${active ? "opacity-100" : "opacity-0 group-hover/blk:opacity-80"}`;
  return (
    <div
      onPointerDown={begin("move")}
      onPointerMove={move}
      onPointerUp={end}
      style={{ left: `${b.left}%`, width: `${b.width}%` }}
      className={`group/blk absolute inset-y-0 flex cursor-grab items-end overflow-visible rounded-md px-1 pb-0.5 text-[10px] font-medium text-white ring-1 ring-inset active:cursor-grabbing ${skipped
        ? "bg-[repeating-linear-gradient(45deg,rgba(17,24,39,.55),rgba(17,24,39,.55)_6px,rgba(154,161,178,.55)_6px,rgba(154,161,178,.55)_12px)] ring-[var(--border-strong)]"
        : active
          ? "bg-[var(--brand)]/15 ring-2 ring-[var(--brand)]"
          : "bg-[#1E8F8E]/10 ring-[#1E8F8E]/30 hover:bg-[#1E8F8E]/20"
        } ${live && !active ? "ring-[var(--brand)]/70" : ""}`}
      title={skipped ? `Skipped — ${b.text}` : `${b.i + 1}. ${b.text || "(no narration)"} — drag to move, edges to trim`}
    >
      <span className="pointer-events-none mx-2 truncate rounded bg-black/55 px-1 leading-tight backdrop-blur-[1px]">
        {skipped ? "⤼ skipped" : `${b.i + 1}${b.text ? ` · ${b.text}` : ""}`}
      </span>
      {dragMode && (
        <span className="pointer-events-none absolute -top-6 left-1/2 z-40 -translate-x-1/2 whitespace-nowrap rounded bg-[var(--text)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--bg)] shadow">
          {dragMode === "resize-start"
            ? `in ${mmss(b.s.source_start_ms / 1000)}.${Math.floor((b.s.source_start_ms % 1000) / 100)}`
            : dragMode === "resize"
              ? `out ${mmss(b.s.source_end_ms / 1000)}.${Math.floor((b.s.source_end_ms % 1000) / 100)}`
              : mmss(b.s.source_start_ms / 1000)}{" "}
          · {lenS.toFixed(1)}s
        </span>
      )}
      <span
        onPointerDown={begin("resize-start")}
        onPointerMove={move}
        onPointerUp={end}
        className={`${handle} left-0 rounded-l-md`}
        title="Drag to trim the start"
      >
        <span className="h-3 w-px bg-white/80" />
      </span>
      <span
        onPointerDown={begin("resize")}
        onPointerMove={move}
        onPointerUp={end}
        className={`${handle} right-0 rounded-r-md`}
        title="Drag to trim the end"
      >
        <span className="h-3 w-px bg-white/80" />
      </span>
    </div>
  );
}

function TlBlock({
  b,
  active,
  onClick,
  tone,
  label,
}: {
  b: { left: number; width: number; text: string };
  active: boolean;
  onClick: () => void;
  tone: "video" | "voice" | "cap";
  label?: string;
}) {
  const tones = {
    video: "bg-[#1E8F8E]/15 text-[#1E8F8E] ring-[#1E8F8E]/25",
    voice: "bg-[var(--brand-2)]/15 text-[#1E8F8E] ring-[var(--brand-2)]/25",
    cap: "bg-emerald-500/10 text-emerald-700 ring-emerald-500/20",
  }[tone];
  return (
    <button
      onClick={onClick}
      style={{ left: `${b.left}%`, width: `${b.width}%` }}
      className={`absolute top-1/2 flex h-8 -translate-y-1/2 items-center overflow-hidden rounded-md px-1.5 text-[10px] ring-1 ${tones} ${active ? "ring-2 ring-[#1E8F8E]" : ""
        }`}
      title={label ?? b.text}
    >
      <span className="truncate">{label ?? b.text}</span>
    </button>
  );
}
