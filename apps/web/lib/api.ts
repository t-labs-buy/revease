import { API_BASE, absoluteApiBase, apiFetch } from "@/lib/http";
import { putPart, sendParts, uploadLarge, type UploadProgress } from "@/lib/upload";

// Re-exported so callers that build media/asset URLs keep importing it from here.
export { API_BASE, absoluteApiBase };

export interface Project {
  id: string;
  name: string;
  favorite?: number; // 0/1 — starred projects sort first
  created_at: string;
  has_document?: boolean; // a step-by-step doc has actually been generated (status ready)
  document_status?: "queued" | "running" | "ready" | "error" | null;
  capture_count?: number; // how many recordings/uploads this project holds
  // Set on other users' projects: for admins browsing all spaces, and for
  // projects shared with the caller.
  owner_email?: string | null;
  owner_name?: string | null;
  // True when the caller was invited to edit this project rather than owning it.
  shared_with_me?: boolean;
}

// ---- share-to-edit (collaborators) ----
export interface Collaborator {
  user_id: string;
  email: string;
  name: string;
  created_at: string;
}

export async function listCollaborators(projectId: string): Promise<Collaborator[]> {
  const r = await apiFetch(`/projects/${projectId}/collaborators`, { cache: "no-store" });
  if (!r.ok) throw new Error(`listCollaborators failed: ${r.status}`);
  return r.json();
}

/** Owner/admin: invite a registered RevEase user by email. Returns the new list. */
export async function addCollaborator(projectId: string, email: string): Promise<Collaborator[]> {
  const r = await apiFetch(`/projects/${projectId}/collaborators`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail ?? `invite failed: ${r.status}`);
  return r.json();
}

/** Owner/admin removes anyone; a collaborator may remove themselves. Returns the new list. */
export async function removeCollaborator(projectId: string, userId: string): Promise<Collaborator[]> {
  const r = await apiFetch(`/projects/${projectId}/collaborators/${userId}`, { method: "DELETE" });
  if (!r.ok) throw new Error(`removeCollaborator failed: ${r.status}`);
  return r.json();
}

/** "mine" (default) = the caller's own space; "all" = every user's space.
 *  The API honours "all" only for admins and silently ignores it otherwise. */
export type ListScope = "mine" | "all";

export async function setKeepRanges(sessionId: string, ranges: number[][]): Promise<void> {
  const r = await apiFetch(`/sessions/${sessionId}/keep-ranges`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ranges }),
  });
  if (!r.ok) throw new Error(`setKeepRanges failed: ${r.status}`);
}

export async function deleteProject(projectId: string): Promise<void> {
  const r = await apiFetch(`/projects/${projectId}`, { method: "DELETE" });
  if (!r.ok) throw new Error(`deleteProject failed: ${r.status}`);
}

/** Rename a project. The server locks the name so auto-titling never replaces it. */
export async function renameProject(projectId: string, name: string): Promise<Project> {
  const r = await apiFetch(`/projects/${projectId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!r.ok) throw new Error(r.status === 422 ? "Name can't be empty" : `Rename failed (${r.status})`);
  return r.json();
}

export async function toggleFavorite(projectId: string): Promise<Project> {
  const r = await apiFetch(`/projects/${projectId}/favorite`, { method: "POST" });
  if (!r.ok) throw new Error(`toggleFavorite failed: ${r.status}`);
  return r.json();
}

export async function listProjects(scope: ListScope = "mine"): Promise<Project[]> {
  const r = await apiFetch(`/projects?scope=${scope}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`listProjects failed: ${r.status}`);
  return r.json();
}

export async function getProject(id: string): Promise<Project> {
  const r = await apiFetch(`/projects/${id}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`getProject failed: ${r.status}`);
  return r.json();
}

export async function createProject(name: string): Promise<Project> {
  const r = await apiFetch(`/projects`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!r.ok) throw new Error(`createProject failed: ${r.status}`);
  return r.json();
}

// ---- capture sessions ----
export type SourceType = "extension" | "recorder" | "upload";
export type EventType = "click" | "input" | "navigation" | "scroll" | "keydown";

export interface Session {
  id: string;
  project_id: string;
  source_type: string;
  telemetry: string;
  status: string;
  duration_ms: number | null;
  trim_start_ms?: number | null;
  trim_end_ms?: number | null;
  poster?: string | null;
  created_at: string;
}

export interface Asset {
  id: string;
  kind: string;
  storage_key: string;
}

export interface SessionDetail extends Session {
  assets: Asset[];
  event_count: number;
  script?: string | null; // the narration script the user supplied, if any
}

export interface CaptureEvent {
  seq: number;
  type: EventType;
  t_ms: number;
  selector?: string | null;
  text?: string | null;
  bbox?: [number, number, number, number] | null;
  value_redacted?: string | null;
}

export async function createSession(
  projectId: string,
  sourceType: SourceType,
  viewport?: { w: number; h: number },
): Promise<Session> {
  const r = await apiFetch(`/sessions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ project_id: projectId, source_type: sourceType, viewport }),
  });
  if (!r.ok) throw new Error(`createSession failed: ${r.status}`);
  return r.json();
}

export async function registerAndUpload(
  sessionId: string,
  kind: "raw_video" | "audio" | "screenshot" | "frame",
  ext: string,
  blob: Blob,
  onProgress?: (p: UploadProgress) => void,
): Promise<string> {
  // Recordings and uploads: resumable multipart, straight to storage.
  if (kind === "raw_video" || kind === "audio") {
    return uploadLarge(sessionId, kind, ext, blob, { onProgress });
  }
  const reg = await apiFetch(`/sessions/${sessionId}/assets`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind, ext }),
  });
  if (!reg.ok) throw new Error(`registerAsset failed: ${reg.status}`);
  const target = await reg.json();
  const put = await apiFetch(`${target.url}`, { method: "PUT", body: blob });
  if (!put.ok) throw new Error(`upload failed: ${put.status}`);
  return target.storage_key as string;
}

export async function postEvents(sessionId: string, events: CaptureEvent[]): Promise<void> {
  if (events.length === 0) return;
  const r = await apiFetch(`/sessions/${sessionId}/events`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ events }),
  });
  if (!r.ok) throw new Error(`postEvents failed: ${r.status}`);
}

export async function completeSession(sessionId: string, durationMs?: number): Promise<Session> {
  const r = await apiFetch(`/sessions/${sessionId}/complete`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ duration_ms: durationMs ?? null }),
  });
  if (!r.ok) throw new Error(`completeSession failed: ${r.status}`);
  pokeActivity();
  return r.json();
}

export async function listSessions(projectId?: string, scope: ListScope = "mine"): Promise<Session[]> {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : `?scope=${scope}`;
  const r = await apiFetch(`/sessions${qs}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`listSessions failed: ${r.status}`);
  return r.json();
}

// ---- pipeline status + workflow graph ----
export interface JobStatus {
  stage: string;
  version: number;
  status: string;
  attempts: number;
  error_json: Record<string, unknown> | null;
  progress?: number | null; // 0..1 within this stage
  message?: string | null;
  started_at?: string | null;
  updated_at?: string | null;
}

export interface SessionStatus {
  session_id: string;
  status: string;
  latest_version: number | null;
  jobs: JobStatus[];
  progress?: number | null; // whole pipeline, 0..1
  stage?: string | null;
  message?: string | null;
  elapsed_s?: number | null;
  eta_s?: number | null;
  stalled?: boolean;
}

// ---- activity (what is processing right now, across projects) ----
export interface ActivityItem {
  kind: "processing" | "document" | "render";
  project_id: string;
  project_name: string;
  status: string; // running | queued | stalled | ready | done | error
  progress: number | null;
  message: string | null;
  href: string;
  started_at: string | null;
  updated_at: string | null;
}

/** Ask the header's activity indicator to re-poll now (work just started),
 *  instead of waiting for its idle interval. */
export const ACTIVITY_EVENT = "revease:activity";
export function pokeActivity(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(ACTIVITY_EVENT));
}

export async function getActivity(): Promise<ActivityItem[]> {
  const r = await apiFetch(`/activity`, { cache: "no-store" });
  if (!r.ok) return [];
  return r.json();
}

// ---- feedback (asked once per video / document while it generates) ----
export interface FeedbackDue {
  kind: "video" | "doc";
  target_id: string;
  project_id: string;
  project_name: string;
  run_id?: string; // one generation; target_id is the same for every regeneration
}
export interface FeedbackItem {
  id: string;
  email: string;
  kind: "video" | "doc";
  target_id: string;
  project_id: string | null;
  project_name: string | null;
  rating: number;
  challenges: string | null;
  improvements: string | null;
  created_at: string;
}

/** `due`: a generation the user has never rated (must answer). `optional`: a
 *  regeneration of one they rated before (may skip). Errors read as neither, so a
 *  failing endpoint can never lock someone behind the popup. */
export async function getFeedbackStatus(): Promise<{ due: FeedbackDue | null; optional: FeedbackDue | null }> {
  const r = await apiFetch(`/feedback/status`, { cache: "no-store" });
  if (!r.ok) return { due: null, optional: null };
  const j = await r.json();
  return { due: j.due ?? null, optional: j.optional ?? null };
}

export async function submitFeedback(body: {
  kind: "video" | "doc";
  target_id: string;
  rating: number;
  challenges?: string;
  improvements?: string;
}): Promise<void> {
  const r = await apiFetch(`/feedback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  // 409: already answered (another tab) or the generation just ended — just close.
  if (!r.ok && r.status !== 409)
    throw new Error((await r.json().catch(() => ({}))).detail ?? `feedback failed: ${r.status}`);
}

export async function listFeedback(): Promise<{ count: number; average: number | null; items: FeedbackItem[] }> {
  const r = await apiFetch(`/admin/feedback`, { cache: "no-store" });
  if (!r.ok) throw new Error(`feedback list failed: ${r.status}`);
  return r.json();
}

export interface GraphStep {
  id: string;
  action: string;
  target: string;
  intent?: string | null;
  screen_name?: string | null;
  selector?: string | null;
  screenshot?: string | null;
  bbox?: [number, number, number, number] | null;
  narration?: string | null;
  t_start?: number | null;
  t_end?: number | null;
  confidence?: number | null;
  review_status?: string;
}

export interface WorkflowGraph {
  workflow_id: string;
  version: number;
  title: string;
  steps: GraphStep[];
  edges: { from: string; to: string; condition: string | null }[];
}

export interface GraphRow {
  id: string;
  project_id: string;
  version: number;
  graph_json: WorkflowGraph;
  created_at: string;
}

export async function getSessionStatus(sessionId: string): Promise<SessionStatus> {
  const r = await apiFetch(`/sessions/${sessionId}/status`, { cache: "no-store" });
  if (!r.ok) throw new Error(`getSessionStatus failed: ${r.status}`);
  return r.json();
}

export async function reprocessSession(sessionId: string): Promise<Session> {
  const r = await apiFetch(`/sessions/${sessionId}/reprocess`, { method: "POST" });
  if (!r.ok) throw new Error(`reprocess failed: ${r.status}`);
  pokeActivity();
  return r.json();
}

export interface VideoDownload {
  url: string;
  filename: string;
  variant: "original" | "processed";
  size: number | null;
  fallback: boolean; // asked for the original, but only the processed file is left
}

/** Start a direct browser download of a capture's video. The server returns a
 *  signed link with `Content-Disposition: attachment`, so a multi-GB file
 *  streams to disk without passing through JS memory or the API. */
export async function downloadSessionVideo(
  sessionId: string,
  variant: "original" | "processed" = "original",
): Promise<VideoDownload> {
  const r = await apiFetch(`/sessions/${sessionId}/download?variant=${variant}`, { cache: "no-store" });
  if (!r.ok) throw new Error(await errorDetail(r, `download failed: ${r.status}`));
  const d = (await r.json()) as VideoDownload;
  const href = d.url.startsWith("/media/") ? `${API_BASE}${d.url}` : d.url;
  const a = document.createElement("a");
  a.href = href;
  a.download = d.filename; // honoured same-origin; the attachment header covers cross-origin
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
  return d;
}

export async function getSessionDetail(sessionId: string): Promise<SessionDetail> {
  const r = await apiFetch(`/sessions/${sessionId}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`getSessionDetail failed: ${r.status}`);
  return r.json();
}

export async function setTrim(
  sessionId: string,
  startMs: number,
  endMs: number,
): Promise<Session> {
  const r = await apiFetch(`/sessions/${sessionId}/trim`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ start_ms: Math.round(startMs), end_ms: Math.round(endMs) }),
  });
  if (!r.ok) throw new Error(`setTrim failed: ${r.status}`);
  return r.json();
}

/** Replace (or, with "", clear) a recording's narration script. The pipeline
 * re-runs and rebuilds the scenes around it; 409 while it is still processing. */
export async function setSessionScript(sessionId: string, script: string): Promise<Session> {
  const r = await apiFetch(`/sessions/${sessionId}/script`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ script }),
  });
  if (r.status === 409) throw new Error("This recording is still being processed — try again in a moment.");
  if (!r.ok) throw new Error(`setSessionScript failed: ${r.status}`);
  pokeActivity();
  return r.json();
}

// Pause marker inside a scene's script, e.g. `[pause:1.5]` — one token, voiced
// as silence. Ports of PAUSE_RE / split_pauses / spoken_text in
// apps/api/app/editspec.py; keep the three in step.
export const PAUSE_RE = /\[pause:(\d+(?:\.\d+)?)\]/gi;
export const PAUSE_MIN_S = 0.2;
export const PAUSE_MAX_S = 3.0;
const clampPause = (s: number) => Math.min(PAUSE_MAX_S, Math.max(PAUSE_MIN_S, s));

/** Seconds if `word` is a pause marker, else null. */
export function pauseSeconds(word: string): number | null {
  const m = /^\[pause:(\d+(?:\.\d+)?)\]$/i.exec(word);
  return m ? clampPause(parseFloat(m[1])) : null;
}

export const pauseToken = (seconds: number) => `[pause:${clampPause(seconds)}]`;

/** The script as prose: pause markers removed. */
export function spokenText(script: string): string {
  return script.replace(PAUSE_RE, " ").trim().split(/\s+/).filter(Boolean).join(" ");
}

/** Most words a scene of `seconds` can carry at voice `speed` (speed × pace)
 * before the render would freeze its last frame waiting for the voice. Port of
 * rewrite.scene_word_budget: ~2.3 words/s (a little under Kokoro's real rate)
 * after the 0.8 s scene gap. */
export function sceneWordBudget(seconds: number, speed = 1): number {
  return Math.max(0, Math.floor((seconds - 0.8) * 2.3 * Math.max(0.5, speed)));
}

/** The whole script against the whole recording. When the total runs over,
 * every scene overruns at once (a long script spread over short footage) and
 * per-scene fixes are pointless — the script as a whole has to shrink, or the
 * recording grow. `ratio` is how much of each line can stay. */
export function scriptFit(spec: EditSpec): { words: number; budget: number; ratio: number } {
  let words = 0;
  let budget = 0;
  const speed = (spec.voice.speed || 1) * Math.min(1.5, Math.max(1, spec.pace ?? 1));
  for (const seg of spec.segments) {
    if (seg.skipped) continue;
    const kept = seg.words.filter((_, i) => !seg.removed.includes(i));
    const n = kept.filter((w) => pauseSeconds(w) === null).length;
    if (!n) continue;
    const pauseS = kept.reduce((t, w) => t + (pauseSeconds(w) ?? 0), 0);
    words += n;
    budget += sceneWordBudget((seg.source_end_ms - seg.source_start_ms) / 1000 - pauseS, speed);
  }
  return { words, budget, ratio: words ? Math.min(1, budget / words) : 1 };
}

/** Spoken length of a script at ~2.6 words/s (what estimateOutputMs assumes). */
export function spokenSeconds(text: string, speed = 1): number {
  const n = spokenText(text).split(/\s+/).filter(Boolean).length;
  return n / (2.6 * Math.max(0.5, speed));
}

/** Whether a scene's script runs past its footage — the render would then hold
 * the last frame while the voice finishes. Pause markers eat footage time
 * rather than words, so they come off the budget first. Returns null when the
 * line fits (or the scene is skipped / silent / on the original voice). */
export function sceneOverrun(
  seg: EditSegment,
  spec: EditSpec,
): { words: number; budget: number } | null {
  if (seg.skipped || spec.voice.use_original) return null;
  const kept = seg.words.filter((_, i) => !seg.removed.includes(i));
  const words = kept.filter((w) => pauseSeconds(w) === null).length;
  if (words === 0) return null;
  const pauseS = kept.reduce((t, w) => t + (pauseSeconds(w) ?? 0), 0);
  const speed = (spec.voice.speed || 1) * Math.min(1.5, Math.max(1, spec.pace ?? 1));
  const seconds = (seg.source_end_ms - seg.source_start_ms) / 1000 - pauseS;
  const budget = sceneWordBudget(seconds, speed);
  return words > budget ? { words, budget } : null;
}

/** Approximate AI-generated output duration (ms) from an edit-spec. Mirrors the
 * render pipeline's timing rules exactly:
 *  - silent scene → full source length ÷ pace (same as a narrated scene)
 *  - narrated scene, AI voice → ~2.6 words/sec at voice speed · pace
 *  - narrated scene, original voice → source length ÷ pace
 *  - plus inserted clips / title cards (incl. legacy intro/outro); skipped scenes excluded. */
export function estimateOutputMs(spec: EditSpec): number {
  const WPS = 2.6;
  const pace = Math.min(1.5, Math.max(1, spec.pace ?? 1.0));
  const useOriginal = !!spec.voice.use_original;
  let body = 0;
  for (const s of spec.segments) {
    if (s.skipped) continue; // excluded from the render
    const srcMs = Math.max(0, s.source_end_ms - s.source_start_ms);
    const kept = s.words.filter((_, i) => !s.removed.includes(i));
    // pause markers are silence, not words: counted by their length instead
    const words = kept.filter((w) => pauseSeconds(w) === null);
    const pauseMs = kept.reduce((t, w) => t + (pauseSeconds(w) ?? 0) * 1000, 0);
    if (words.length === 0) {
      body += Math.max(300, srcMs / pace);
    } else if (useOriginal) {
      body += Math.max(300, srcMs / pace);
    } else {
      body += Math.max(300, (words.length / (WPS * (spec.voice.speed || 1) * pace)) * 1000) + pauseMs;
    }
  }
  const inserts = effectiveInserts(spec).reduce((t, it) => t + insertDurationMs(it), 0);
  return Math.round(body + inserts);
}

export interface MemoryStep {
  id: string;
  old_id: string | null;
  status: "added" | "changed" | "unchanged";
  target: string | null;
}

export interface Memory {
  has_prior: boolean;
  from_version?: number | null;
  to_version?: number | null;
  summary: { added: number; changed: number; unchanged: number; removed: number };
  steps: MemoryStep[];
  removed: { id: string; target: string | null }[];
}

export async function getMemory(projectId: string): Promise<Memory | null> {
  const r = await apiFetch(`/projects/${projectId}/memory`, { cache: "no-store" });
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`getMemory failed: ${r.status}`);
  return r.json();
}

export async function getGraph(projectId: string, version?: number): Promise<GraphRow | null> {
  const qs = version != null ? `?version=${encodeURIComponent(version)}` : "";
  const r = await apiFetch(`/projects/${projectId}/graph${qs}`, { cache: "no-store" });
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`getGraph failed: ${r.status}`);
  return r.json();
}

export function mediaUrl(storageKey: string): string {
  return `${API_BASE}/media/${storageKey}`;
}

/** Save a fetched body to disk. Cross-origin `<a download>` is ignored by
 *  browsers, so we go through a same-origin blob URL rather than navigating. */
async function saveBlob(response: Response, filename: string): Promise<void> {
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

// Media reads are public (so <video src> and share links work), hence a plain fetch.
export async function downloadMedia(storageKey: string, filename: string): Promise<void> {
  await downloadUrl(mediaUrl(storageKey), filename);
}

/** Download any public URL (e.g. a share page's video_url) via the blob route. */
export async function downloadUrl(url: string, filename: string): Promise<void> {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`download failed: ${r.status}`);
  await saveBlob(r, filename);
}

/** The API's `detail` message when it sent one, else the fallback. */
export async function errorDetail(r: Response, fallback: string): Promise<string> {
  try {
    const j = await r.json();
    if (j && typeof j.detail === "string") return j.detail;
  } catch {
    /* not JSON */
  }
  return fallback;
}

// ---- documents (v2: AI-written guide with per-step snapshots) ----
export type DocStatus = "none" | "queued" | "running" | "ready" | "error";

export interface DocSnapshot {
  key: string | null; // null only while a first re-grab is pending
  raw_key?: string | null; // the un-annotated frame
  t?: number | null; // seconds into the source video
  bbox_norm?: number[] | null; // [x, y, w, h] normalised to the frame
  pending?: boolean;
}
export interface DocSource {
  graph_step_id?: string | null;
  t_start?: number | null;
  t_end?: number | null;
}
export interface DocStepV2 {
  id: string;
  title: string;
  body: string;
  tip?: string | null;
  snapshot?: DocSnapshot | null;
  source: DocSource;
}
export interface DocMeta {
  generated_at?: string | null;
  edited_at?: string | null;
  writer?: "llm" | "fallback" | "legacy";
  model?: string | null;
  instruction?: string | null;
  skill_id?: string | null;
  graph_version?: number | null;
  snapshots?: boolean;
}
export interface DocV2 {
  version: 2;
  title: string;
  overview: string;
  prerequisites: string[];
  steps: DocStepV2[];
  tips: string[];
  meta: DocMeta;
}
export interface DocumentState {
  document_id: string | null;
  project_id: string;
  graph_version: number | null;
  latest_graph_version?: number | null;
  stale?: boolean;
  status: DocStatus;
  doc_version?: number;
  error?: { error?: string } | null;
  progress?: number | null;
  message?: string | null;
  doc: DocV2 | null;
}

/** Accept the v2 shape (filling defaults) or map the legacy
 *  {title, summary, steps[{n,title,body,screenshot}]} shape, so the share page
 *  and any not-yet-upgraded row still render. */
export function normalizeDoc(raw: unknown): DocV2 | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const str = (v: unknown) => (typeof v === "string" ? v : "");
  const strs = (v: unknown) => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);
  if (r.version === 2) {
    const steps = Array.isArray(r.steps) ? (r.steps as Record<string, unknown>[]) : [];
    return {
      version: 2,
      title: str(r.title) || "Untitled document",
      overview: str(r.overview),
      prerequisites: strs(r.prerequisites),
      steps: steps.map((s, i) => ({
        id: str(s.id) || `step-${i + 1}`,
        title: str(s.title),
        body: str(s.body),
        tip: typeof s.tip === "string" && s.tip ? s.tip : null,
        snapshot: (s.snapshot as DocSnapshot | null | undefined) ?? null,
        source: (s.source as DocSource | undefined) ?? {},
      })),
      tips: strs(r.tips),
      meta: (r.meta as DocMeta | undefined) ?? {},
    };
  }
  if (!Array.isArray(r.steps)) return null;
  const legacy = r.steps as Record<string, unknown>[];
  return {
    version: 2,
    title: str(r.title) || "Untitled document",
    overview: str(r.summary),
    prerequisites: [],
    steps: legacy.map((s, i) => ({
      id: `legacy-${typeof s.n === "number" ? s.n : i + 1}`,
      title: str(s.title),
      body: str(s.body),
      tip: null,
      snapshot: typeof s.screenshot === "string" && s.screenshot ? { key: s.screenshot, t: null } : null,
      source: {},
    })),
    tips: [],
    meta: { writer: "legacy" },
  };
}

export async function getDocument(projectId: string): Promise<DocumentState> {
  const r = await apiFetch(`/projects/${projectId}/document`, { cache: "no-store" });
  if (r.status === 404) {
    return { document_id: null, project_id: projectId, graph_version: null, status: "none", doc: null };
  }
  if (!r.ok) throw new Error(`getDocument failed: ${r.status}`);
  const j = (await r.json()) as DocumentState;
  return { ...j, status: j.status ?? (j.doc ? "ready" : "none"), doc: normalizeDoc(j.doc) };
}

/** Ask the worker to (re)write the documentation. Poll `getDocument` until
 *  status leaves queued/running. */
export async function generateDocument(
  projectId: string,
  opts: { instruction?: string; skill_id?: string } = {},
): Promise<DocumentState> {
  const r = await apiFetch(`/projects/${projectId}/document/generate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ instruction: opts.instruction ?? null, skill_id: opts.skill_id ?? null }),
  });
  if (!r.ok) throw new Error(await errorDetail(r, `generateDocument failed: ${r.status}`));
  pokeActivity();
  const j = (await r.json()) as DocumentState;
  return { ...j, doc: normalizeDoc(j.doc) };
}

/** Persist edits. `keepalive` lets the unload flush outlive the page. */
export async function saveDocument(
  projectId: string,
  doc: DocV2,
  init: { keepalive?: boolean } = {},
): Promise<DocumentState> {
  const r = await apiFetch(`/projects/${projectId}/document`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ doc }),
    keepalive: init.keepalive,
  });
  if (!r.ok) throw new Error(await errorDetail(r, `saveDocument failed: ${r.status}`));
  const j = (await r.json()) as DocumentState;
  return { ...j, doc: normalizeDoc(j.doc) };
}

/** Re-grab one step's snapshot at `tSeconds`; the step's snapshot goes
 *  `pending` until the worker replaces it (poll `getDocument`). */
export async function setStepSnapshot(projectId: string, stepId: string, tSeconds: number): Promise<void> {
  const r = await apiFetch(`/projects/${projectId}/document/steps/${stepId}/snapshot`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ t: tSeconds }),
  });
  if (!r.ok) throw new Error(await errorDetail(r, `setStepSnapshot failed: ${r.status}`));
  pokeActivity();
}

export type DocExportFormat = "md" | "pdf" | "docx";

/** Export the doc. This is an authenticated route, so it can't be a plain
 *  `<a href>` — the browser wouldn't send the token. Fetch, then save. */
export async function downloadDocument(
  projectId: string,
  format: DocExportFormat,
  filename: string,
): Promise<void> {
  const r = await apiFetch(`/projects/${projectId}/document/export?format=${format}`);
  if (!r.ok) throw new Error(`export failed: ${r.status}`);
  await saveBlob(r, filename);
}

// ---- publish & share ----
export interface Share {
  token: string;
  kind: "video" | "doc";
  revoked: boolean;
  /** Whether the public page offers a Download button (off by default). */
  allow_download: boolean;
  created_at: string;
  project_id: string;
}

export interface SharePublic {
  kind: "video" | "doc";
  title: string;
  project_id: string;
  allow_download: boolean;
  video_url: string | null;
  doc: DocV2 | null;
}

export function shareLink(token: string): string {
  const origin = typeof window !== "undefined" ? window.location.origin : "";
  return `${origin}/share/${token}`;
}

export async function createShare(projectId: string, kind: "video" | "doc"): Promise<Share> {
  const r = await apiFetch(`/projects/${projectId}/share`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail ?? `share failed: ${r.status}`);
  return r.json();
}

export async function getSharePublic(token: string): Promise<SharePublic> {
  const r = await apiFetch(`/shares/${token}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`getShare failed: ${r.status}`);
  const j = (await r.json()) as SharePublic;
  if (j.video_url && j.video_url.startsWith("/")) j.video_url = `${API_BASE}${j.video_url}`;
  j.doc = normalizeDoc(j.doc);
  return j;
}

export async function listAllShares(scope: ListScope = "mine"): Promise<Share[]> {
  const r = await apiFetch(`/shares?scope=${scope}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`listShares failed: ${r.status}`);
  return r.json();
}

/** Owner/admin: show or hide the Download button on the public share page. */
export async function setShareDownload(token: string, allowDownload: boolean): Promise<Share> {
  const r = await apiFetch(`/shares/${token}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ allow_download: allowDownload }),
  });
  if (!r.ok) throw new Error(`updateShare failed: ${r.status}`);
  return r.json();
}

export async function revokeShare(token: string): Promise<void> {
  await apiFetch(`/shares/${token}`, { method: "DELETE" });
}

// ---- AI voices ----
export interface Voice {
  id: string;
  name: string;
  gender: string;
  accent?: string;
  style: string;
}

export async function listVoices(): Promise<{ voices: Voice[]; preview_text: string }> {
  const r = await apiFetch(`/voices`, { cache: "no-store" });
  if (!r.ok) throw new Error(`listVoices failed: ${r.status}`);
  return r.json();
}

export async function previewVoice(
  voiceId: string,
  speed = 1,
): Promise<{ url: string; ready: boolean }> {
  const r = await apiFetch(`/voices/preview`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ voice_id: voiceId, speed }),
  });
  if (!r.ok) throw new Error(`previewVoice failed: ${r.status}`);
  const j = await r.json();
  return { url: `${API_BASE}${j.url}`, ready: j.ready };
}

// ---- auto-edit (speed-up + zoom on the raw video) ----
export interface AutoEditJob {
  id: string;
  status: string;
  output_key: string | null;
  output_url: string | null;
  stats_json: Record<string, number> | null;
  error_json: Record<string, unknown> | null;
}

export interface AutoEditOptions {
  aggressiveness: "gentle" | "balanced" | "aggressive";
  captions: boolean;
  zoom: boolean;
}

export async function startAutoEdit(
  projectId: string,
  opts: AutoEditOptions,
): Promise<AutoEditJob> {
  const r = await apiFetch(`/projects/${projectId}/autoedit`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(opts),
  });
  if (!r.ok) throw new Error(`startAutoEdit failed: ${r.status}`);
  return r.json();
}

export async function getAutoEdit(jobId: string): Promise<AutoEditJob> {
  const r = await apiFetch(`/autoedit/${jobId}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`getAutoEdit failed: ${r.status}`);
  return r.json();
}

// ---- AI script rewrite ----
export async function rewriteLines(
  projectId: string,
  lines: string[],
  instruction?: string,
): Promise<string[]> {
  const r = await apiFetch(`/projects/${projectId}/rewrite`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ lines, instruction: instruction ?? null }),
  });
  if (!r.ok) {
    let detail = `rewrite failed: ${r.status}`;
    try {
      detail = (await r.json()).detail ?? detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  return (await r.json()).lines as string[];
}

export async function generateScript(
  projectId: string,
  scenes: {
    target?: string;
    action?: string;
    narration?: string;
    seconds?: number;
    max_words?: number; // hard cap so the line fits the footage (see sceneWordBudget)
    screenshot?: string | null; // the scene's frame: the model then narrates what it sees
  }[],
  title: string,
  instruction?: string,
): Promise<string[]> {
  const r = await apiFetch(`/projects/${projectId}/generate-script`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scenes, title, instruction: instruction ?? null }),
  });
  if (!r.ok) {
    let detail = `generate failed: ${r.status}`;
    try {
      detail = (await r.json()).detail ?? detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  return (await r.json()).lines as string[];
}

/** "fit": every line sized to the footage it covers; "free": no limit. */
export type ScriptMode = "fit" | "free";

/** The whole-recording Generate: the worker shows the model the recording's
 * frames and writes a timed script, then re-analyses the recording with it
 * (scenes rebuilt around the lines, like Apply script). Returns the queued
 * job; poll getSessionStatus for its progress (stage "script"), then for the
 * new graph version. */
export async function generateScriptFromRecording(
  sessionId: string,
  brief: string,
  mode: ScriptMode,
  instruction?: string,
): Promise<JobStatus> {
  const r = await apiFetch(`/sessions/${sessionId}/generate-script`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ brief, mode, instruction: instruction ?? null }),
  });
  if (!r.ok) {
    let detail = `generate failed: ${r.status}`;
    try {
      detail = (await r.json()).detail ?? detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  pokeActivity();
  return (await r.json()) as JobStatus;
}

export async function suggestZooms(
  projectId: string,
  scenes: { target?: string; action?: string; narration?: string }[],
): Promise<{ zooms: { zoom: boolean; scale: number }[]; source: string }> {
  const r = await apiFetch(`/projects/${projectId}/suggest-zooms`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scenes }),
  });
  if (!r.ok) {
    let detail = `suggest failed: ${r.status}`;
    try {
      detail = (await r.json()).detail ?? detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  const j = await r.json();
  return { zooms: (j.zooms ?? []) as { zoom: boolean; scale: number }[], source: String(j.source ?? "none") };
}

// ---- skills ----
export interface Skill {
  id: string;
  name: string;
  description: string;
  target: "video" | "doc";
  settings: Record<string, unknown>;
}
export async function listSkills(scope: ListScope = "mine"): Promise<Skill[]> {
  const r = await apiFetch(`/skills?scope=${scope}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`listSkills failed: ${r.status}`);
  return r.json();
}
export type SkillInput = {
  name: string;
  description?: string;
  target?: string;
  settings?: Record<string, unknown>;
};
export async function createSkill(s: SkillInput): Promise<Skill> {
  const r = await apiFetch(`/skills`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(s),
  });
  if (!r.ok) throw new Error(`createSkill failed: ${r.status}`);
  return r.json();
}
export async function generateSkill(prompt: string, target: string): Promise<Skill> {
  const r = await apiFetch(`/skills/generate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prompt, target }),
  });
  if (!r.ok) {
    let d = `generate failed: ${r.status}`;
    try {
      d = (await r.json()).detail ?? d;
    } catch {
      /* ignore */
    }
    throw new Error(d);
  }
  return r.json();
}
export async function getSkill(id: string): Promise<Skill> {
  const r = await apiFetch(`/skills/${id}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`getSkill failed: ${r.status}`);
  return r.json();
}
export async function updateSkill(id: string, s: SkillInput): Promise<Skill> {
  const r = await apiFetch(`/skills/${id}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(s),
  });
  if (!r.ok) throw new Error(`updateSkill failed: ${r.status}`);
  return r.json();
}
export async function deleteSkill(id: string): Promise<void> {
  await apiFetch(`/skills/${id}`, { method: "DELETE" });
}

// ---- knowledge base ----
export interface Article {
  id: string;
  title: string;
  summary: string;
  body_md: string;
  tags: string[];
  project_id?: string | null;
}
export async function listArticles(scope: ListScope = "mine"): Promise<Article[]> {
  const r = await apiFetch(`/kb?scope=${scope}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`listArticles failed: ${r.status}`);
  return r.json();
}
export async function createArticle(a: {
  title: string;
  summary?: string;
  body_md?: string;
  tags?: string[];
}): Promise<Article> {
  const r = await apiFetch(`/kb`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(a),
  });
  if (!r.ok) throw new Error(`createArticle failed: ${r.status}`);
  return r.json();
}
export async function deleteArticle(id: string): Promise<void> {
  await apiFetch(`/kb/${id}`, { method: "DELETE" });
}

// ---- brand packages ----
export interface BrandPackage {
  id: string;
  name: string;
  settings: Record<string, unknown>;
  shared?: boolean; // every user can see and apply it (set by an admin)
  can_edit?: boolean; // false for someone else's shared package
}
/** Admin only: show a package to every user, or stop. */
export async function sharePackage(id: string, shared: boolean): Promise<BrandPackage> {
  const r = await apiFetch(`/packages/${id}/share`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ shared }),
  });
  if (!r.ok) throw new Error(r.status === 403 ? "Only an admin can share a package." : `sharePackage failed: ${r.status}`);
  return r.json();
}
export async function listPackages(scope: ListScope = "mine"): Promise<BrandPackage[]> {
  const r = await apiFetch(`/packages?scope=${scope}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`listPackages failed: ${r.status}`);
  return r.json();
}
export async function getPackage(id: string): Promise<BrandPackage> {
  const r = await apiFetch(`/packages/${id}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`getPackage failed: ${r.status}`);
  return r.json();
}
/** Upload a File to a storage key (logo / intro clip) via the media endpoint. */
export async function uploadMedia(key: string, file: File): Promise<string> {
  const r = await apiFetch(`/media/${key}`, {
    method: "PUT",
    headers: { "Content-Type": file.type || "application/octet-stream" },
    body: file,
  });
  if (!r.ok) throw new Error(`upload failed: ${r.status}`);
  return key;
}
export async function createPackage(name: string, settings: Record<string, unknown>): Promise<BrandPackage> {
  const r = await apiFetch(`/packages`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, settings }),
  });
  if (!r.ok) throw new Error(`createPackage failed: ${r.status}`);
  return r.json();
}
export async function updatePackage(id: string, name: string, settings: Record<string, unknown>): Promise<BrandPackage> {
  const r = await apiFetch(`/packages/${id}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, settings }),
  });
  if (!r.ok) throw new Error(`updatePackage failed: ${r.status}`);
  return r.json();
}
export async function deletePackage(id: string): Promise<void> {
  await apiFetch(`/packages/${id}`, { method: "DELETE" });
}

// ---- video editor / render ----
export interface EditSegment {
  step_id: string;
  action?: string;
  target?: string;
  words: string[];
  removed: number[];
  zoom: {
    enabled: boolean;
    scale: number;
    cx: number;
    cy: number;
    speed?: number;
    auto?: boolean;
    start_ms?: number; // optional time window (source ms); when end_ms>start_ms the
    end_ms?: number; //   zoom only runs during [start_ms, end_ms], else whole scene
  };
  source_start_ms: number;
  source_end_ms: number;
  screenshot?: string | null;
  dirty?: boolean;
  skipped?: boolean; // greyed-out: kept in place on the timeline but skipped on playback + excluded from render
  voice_id?: string; // this scene's own voice; unset = the project voice (editspec.scene_voice)
}

export interface EditElement {
  id: string;
  type: "text" | "box" | "image";
  x: number;
  y: number;
  w: number;
  h: number;
  text?: string;
  media_key?: string;
  color?: string;
  size?: number; // text height as a fraction of the frame (e.g. 0.06)
  start_ms?: number; // optional time window (source ms); when end_ms>start_ms the
  end_ms?: number; //   element only shows during [start_ms, end_ms], else whole video
}

export interface CropRegion {
  enabled: boolean;
  x: number; // normalized (0..1) region of the ORIGINAL frame
  y: number;
  w: number;
  h: number;
  start_ms?: number; // optional time window: crop applies only within
  end_ms?: number; //   [start_ms, end_ms] when end>start, else whole video
}

/** A standalone zoom dropped on the timeline (independent of scenes): a
 * source-time window (1s by default, duration editable) with its own center
 * and level. Several can sit on one clip; where one overlaps a scene's own
 * zoom, the timeline zoom wins. */
export interface ZoomRegion {
  id: string;
  start_ms: number; // source-time window; moved by dragging on the Zoom track
  end_ms: number;
  scale: number;
  cx: number;
  cy: number;
  speed?: number;
}

/** The timeline zoom in effect at a source-time (ms), if any. */
export const activeTimelineZoom = (
  spec: { zooms?: ZoomRegion[] },
  atMs: number,
): ZoomRegion | undefined =>
  // half-open [start, end): back-to-back zooms never both match at the seam
  (spec.zooms ?? []).find((z) => atMs >= z.start_ms && atMs < z.end_ms);

/** All crops on a spec, with the legacy single `crop` folded in. */
export const cropList = (spec: { crop?: CropRegion; crops?: CropRegion[] }): CropRegion[] =>
  spec.crops ?? (spec.crop?.enabled ? [spec.crop] : []);

/** Whether one crop region is in effect at a source-time (ms): enabled, and its
 * window covers the time — a region without a window applies everywhere. */
export const cropActive = (c: CropRegion, atMs: number): boolean =>
  c.enabled &&
  ((c.end_ms ?? 0) <= (c.start_ms ?? 0) || (atMs >= (c.start_ms ?? 0) && atMs <= (c.end_ms ?? 0)));

/** The crop in effect at a source-time (ms): the first region active there. */
export const activeCrop = (crops: CropRegion[], atMs: number): CropRegion | undefined =>
  crops.find((c) => cropActive(c, atMs));

export type ExportQuality = "standard" | "high" | "best";
export type ExportResolution = "720p" | "1080p" | "1440p" | "2160p" | "source";
// The one export control: the frame size. "source" (the default) keeps the
// recording's own size so nothing is stretched or shrunk; compression is fixed
// at the "high" tier for every file (quality stays an API-only field).
export const EXPORT_RESOLUTIONS: { value: ExportResolution; label: string }[] = [
  { value: "source", label: "Match recording" },
  { value: "720p", label: "720p" },
  { value: "1080p", label: "1080p" },
  { value: "1440p", label: "1440p" },
  { value: "2160p", label: "4K" },
];

export interface EditSpec {
  graph_version: number;
  title: string;
  voice: { voice_id: string; speed: number; use_original?: boolean };
  aspect: "16:9" | "9:16" | "1:1";
  // the final video's frame; missing means "source" (match the recording). The
  // whole picture is kept either way: "16:9" adds space around it, never cuts it.
  video_shape?: "source" | "16:9";
  // between every pair of clips, for the whole video (worker/pipeline/transitions.py); unset = a straight cut
  transition?: "fade" | "blur";
  // how the final file is encoded; clips are near-lossless regardless
  export?: { quality: ExportQuality; resolution: ExportResolution };
  intro: IntroOutroCard;
  outro: IntroOutroCard;
  captions: { enabled: boolean };
  music: MusicSettings;
  inserts?: MediaInsert[]; // Media tab: full-screen clips / title cards between scenes
  overlays?: MediaOverlay[]; // Media tab: logos / picture-in-picture over the video
  crop?: CropRegion; // legacy single crop — superseded by `crops`
  crops?: CropRegion[]; // multi-range crops: first enabled region whose window
  //   covers a moment wins; a region without a window applies everywhere
  trim?: { enabled: boolean; start_ms: number; end_ms: number };
  motion_zoom?: boolean; // auto-zoom on mouse/click activity at render time
  pace?: number; // product-video tempo for narrated scenes (1.0–1.5, default 1.1)
  background?: { enabled: boolean; style: string }; // backdrop behind the (inset) recording
  // a brand package copied in when applied (lib/brand.ts); the renderer reads it
  brand?: {
    package_id?: string;
    name?: string;
    logo_key?: string;
    logo_url?: string;
    primary_color?: string;
    accent_color?: string;
    bg_color?: string;
    text_color?: string;
    font?: string;
    logo_position?: string;
    logo_size?: number; // logo height, % of the frame (render.logo_size_pct); unset = 100/9
    // dragged spot: the logo's top-left as 0..1 of the frame (render.logo_xy); wins over logo_position
    logo_x?: number;
    logo_y?: number;
  };
  elements?: EditElement[];
  zooms?: ZoomRegion[]; // standalone timeline zooms; win over scene zooms where they overlap
  segments: EditSegment[];
}

export interface MusicSettings {
  enabled: boolean;
  storage_key: string | null;
  gain_db: number;
  asset_id?: string | null;
  name?: string | null;
  duck?: boolean; // dip under the narration (default on)
  fade_in_ms?: number;
  fade_out_ms?: number;
  start_ms?: number; // offset into the track
}

/** Where an insert plays: before the first scene, after a scene, or at the end. */
export type InsertPosition = "start" | "end" | `after:${string}`;

export interface MediaInsert {
  id: string;
  type: "image" | "video" | "title";
  asset_id?: string;
  media_key?: string;
  name?: string;
  nobg?: boolean;
  title?: string;
  // title cards: a design (lib/titleCard); unset = the original plain card
  template?: "classic" | "split" | "bold";
  subtitle?: string;
  label?: string; // split panel: the text on the coloured block, e.g. "Part 2"
  bg_color?: string; // the card's own background colour; unset = the design's
  block_color?: string; // split panel: the left block's colour; unset = the brand's main colour
  position: InsertPosition;
  duration_ms: number; // images / title cards; videos derive from trim + media length
  media_ms?: number; // full clip length (videos), for the estimate and trim bounds
  trim_start_ms?: number;
  trim_end_ms?: number;
  keep_audio?: boolean;
  // images: "contain" | "cover". Videos show whole unless "fill"; a saved "cover"
  // on a video was never the user's choice, so it also means whole.
  fit?: "cover" | "contain" | "fill";
}

export type OverlayRange = "all" | "body" | { start_ms: number; end_ms: number };

export interface MediaOverlay {
  id: string;
  type: "image" | "video";
  asset_id: string;
  media_key: string;
  name?: string;
  nobg?: boolean;
  x: number;
  y: number;
  w: number;
  h: number;
  range: OverlayRange; // custom windows are on the source clock, like elements
  opacity?: number;
  loop?: boolean;
}

/** Mirror of app.editspec.effective_inserts: inserts in playback order, legacy
 * intro/outro folded in. `slot` -1 = before scene 0, i = after scene i. */
export function effectiveInserts(spec: EditSpec): (MediaInsert & { slot: number; legacy?: boolean })[] {
  const segs = spec.segments ?? [];
  const n = segs.length;
  const slotOf = new Map(segs.map((s, i) => [s.step_id, i]));
  const items: (MediaInsert & { legacy?: boolean })[] = [...(spec.inserts ?? [])];
  const ids = new Set(items.map((x) => x.id));
  (["intro", "outro"] as const).forEach((which) => {
    const card = spec[which];
    if (!card?.enabled || ids.has(which)) return;
    const legacy: MediaInsert & { legacy?: boolean } = card.media_key
      ? { id: which, type: card.media_type || "image", media_key: card.media_key, keep_audio: true,
          position: which === "intro" ? "start" : "end", duration_ms: card.duration_ms || 2000, legacy: true }
      : { id: which, type: "title", title: card.title, position: which === "intro" ? "start" : "end",
          duration_ms: card.duration_ms || 2000, legacy: true };
    if (which === "intro") items.unshift(legacy);
    else items.push(legacy);
  });
  const keyed: { k: [number, number, number]; it: MediaInsert & { slot: number; legacy?: boolean } }[] = [];
  items.forEach((it, order) => {
    if (!["image", "video", "title"].includes(it.type)) return;
    if (it.type !== "title" && !it.media_key) return;
    const pos = String(it.position || "end");
    let slot: number, band: number;
    if (pos === "start") [slot, band] = [-1, 0];
    else if (pos.startsWith("after:")) [slot, band] = [slotOf.get(pos.slice(6)) ?? n - 1, 1];
    else [slot, band] = [n - 1, 2];
    keyed.push({ k: [slot, band, order], it: { ...it, slot } });
  });
  keyed.sort((a, b) => a.k[0] - b.k[0] || a.k[1] - b.k[1] || a.k[2] - b.k[2]);
  return keyed.map((x) => x.it);
}

/** Mirror of app.editspec.insert_duration_ms. */
export function insertDurationMs(it: MediaInsert): number {
  if (it.type === "video") {
    const t0 = it.trim_start_ms || 0;
    if (it.trim_end_ms) return Math.max(500, it.trim_end_ms - t0);
    if (it.media_ms) return Math.max(500, it.media_ms - t0);
  }
  return Math.max(500, it.duration_ms || 2000);
}

// ---- media library (editor Media tab) ----
export interface LibraryAsset {
  id: string;
  kind: "image" | "video" | "audio";
  name: string;
  ext: string;
  source: "upload" | "recording";
  storage_key: string;
  normalized_key: string | null;
  poster_key: string | null;
  nobg_key: string | null;
  size: number;
  width: number | null;
  height: number | null;
  duration_ms: number | null;
  has_audio: boolean;
  status: "uploading" | "processing" | "ready" | "error";
  bg_status: "none" | "running" | "ready" | "error";
  error: string | null;
  created_at: string;
  put_url?: string | null;
  upload_id?: string | null;
  part_size?: number;
  part_count?: number;
}

export interface ReusableRecording {
  session_id: string;
  project_id: string;
  project_name: string;
  created_at: string;
  duration_ms: number | null;
  poster: string | null;
  storage_key: string;
}

async function libJson<T>(r: Response, what: string): Promise<T> {
  if (!r.ok) {
    let detail = `${what} failed: ${r.status}`;
    try {
      const j = await r.json();
      if (typeof j?.detail === "string") detail = j.detail;
    } catch {
      /* not json */
    }
    throw new Error(detail);
  }
  return r.json() as Promise<T>;
}

export async function listLibrary(kind?: LibraryAsset["kind"]): Promise<LibraryAsset[]> {
  const r = await apiFetch(`/library${kind ? `?kind=${kind}` : ""}`, { cache: "no-store" });
  return libJson(r, "listLibrary");
}

export async function removeBackground(id: string): Promise<LibraryAsset> {
  return libJson(await apiFetch(`/library/${id}/remove-bg`, { method: "POST" }), "removeBackground");
}

export async function listReusableRecordings(): Promise<ReusableRecording[]> {
  return libJson(await apiFetch(`/library/recordings`, { cache: "no-store" }), "listRecordings");
}

export async function importRecording(sessionId: string): Promise<LibraryAsset> {
  return libJson(
    await apiFetch(`/library/import-recording`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId }),
    }),
    "importRecording",
  );
}

export async function renameLibraryAsset(id: string, name: string): Promise<LibraryAsset> {
  return libJson(
    await apiFetch(`/library/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    }),
    "renameAsset",
  );
}

export async function deleteLibraryAsset(id: string): Promise<void> {
  const r = await apiFetch(`/library/${id}`, { method: "DELETE" });
  if (!r.ok && r.status !== 404) throw new Error(`deleteAsset failed: ${r.status}`);
}

/** SVGs are rasterized in the browser (ffmpeg/Pillow can't draw them well):
 * a 2048-px PNG keeps logos crisp at any overlay size. */
async function rasterizeSvg(file: File): Promise<File> {
  const url = URL.createObjectURL(file);
  try {
    const img = new Image();
    await new Promise<void>((res, rej) => {
      img.onload = () => res();
      img.onerror = () => rej(new Error("this SVG could not be read"));
      img.src = url;
    });
    const w0 = img.naturalWidth || 512;
    const h0 = img.naturalHeight || 512;
    const k = 2048 / Math.max(w0, h0);
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(w0 * k);
    canvas.height = Math.round(h0 * k);
    canvas.getContext("2d")!.drawImage(img, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise<Blob | null>((res) => canvas.toBlob(res, "image/png"));
    if (!blob) throw new Error("this SVG could not be converted");
    return new File([blob], file.name.replace(/\.svg$/i, ".png"), { type: "image/png" });
  } finally {
    URL.revokeObjectURL(url);
  }
}

/** Upload any image / video / audio file into the user's media library. Small
 * files go in one PUT, large ones as resumable parts; the worker then
 * normalizes it (poll listLibrary until status is ready). */
export async function uploadToLibrary(
  input: File,
  opts: { onProgress?: (p: UploadProgress) => void; signal?: AbortSignal } = {},
): Promise<LibraryAsset> {
  const file = /\.svg$/i.test(input.name) || input.type === "image/svg+xml" ? await rasterizeSvg(input) : input;
  const ext = (file.name.split(".").pop() || "").toLowerCase().replace(/[^a-z0-9]/g, "").slice(0, 5);
  const created = await libJson<LibraryAsset>(
    await apiFetch(`/library`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: input.name.slice(0, 200), ext, size: file.size }),
    }),
    "createAsset",
  );
  if (created.put_url) {
    await putPart(created.put_url, file, (loaded) => opts.onProgress?.({ loaded, total: file.size }), opts.signal);
    return libJson(await apiFetch(`/library/${created.id}/uploaded`, { method: "POST" }), "finishUpload");
  }
  return sendParts<LibraryAsset>(
    file,
    { part_size: created.part_size || 0, part_count: created.part_count || 1, parts: [] },
    `/library/${created.id}/parts/sign`,
    `/library/${created.id}/complete`,
    opts,
  );
}

export interface IntroOutroCard {
  enabled: boolean;
  title: string;
  duration_ms: number;
  media_key?: string | null;
  media_type?: "image" | "video" | null;
}

export interface VideoSpec {
  video_project_id: string;
  project_id: string;
  graph_version: number;
  edit_spec: EditSpec;
  source_video?: string | null;
  source_proxy?: string | null; // 540p preview copy; prefer it for playback/scrubbing
  latest_render?: RenderJob | null; // newest finished render, shown on open
}

export interface RenderJob {
  id: string;
  status: string;
  output_key: string | null;
  output_url: string | null;
  stats_json: Record<string, number | string> | null;
  error_json: Record<string, unknown> | null;
  progress?: number | null;
  message?: string | null;
}

export async function getVideo(projectId: string): Promise<VideoSpec | null> {
  const r = await apiFetch(`/projects/${projectId}/video`, { cache: "no-store" });
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`getVideo failed: ${r.status}`);
  return r.json();
}

export interface TranscriptWord {
  w: string;
  t_start: number; // seconds on the raw recording's clock (same as source_start_ms)
  t_end: number;
}

/** Whisper's word timings for the project's latest capture. Empty when the
 * capture had no speech. Lets the editor split a scene at the instant a word
 * was spoken instead of guessing by proportion. */
export async function getTranscriptWords(projectId: string): Promise<TranscriptWord[]> {
  return (await getTranscript(projectId)).words;
}

/** The same call, plus which capture the words belong to — the project's latest
 * session, i.e. the one whose recording the editor previews. `sessionId` is
 * null only for a project with no capture. */
export async function getTranscript(
  projectId: string,
): Promise<{ sessionId: string | null; words: TranscriptWord[] }> {
  const r = await apiFetch(`/projects/${projectId}/transcript`, { cache: "no-store" });
  if (!r.ok) return { sessionId: null, words: [] };
  const body = (await r.json()) as { session_id?: string | null; words?: TranscriptWord[] };
  return { sessionId: body.session_id ?? null, words: body.words ?? [] };
}

export async function patchVideo(projectId: string, editSpec: EditSpec): Promise<VideoSpec> {
  const r = await apiFetch(`/projects/${projectId}/video`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ edit_spec: editSpec }),
  });
  if (!r.ok) throw new Error(`patchVideo failed: ${r.status}`);
  return r.json();
}

/** One scene's slot on the render's OUTPUT clock — mirrors worker.pipeline.timeline.Segment.
 * `speed` = source_len / out_duration (>1 plays faster to fit; a real `hold`-free
 * scene where the voice outlasts the window instead holds its last frame, which
 * the player detects itself rather than trusting a stale flag here). */
export interface PreviewTimelineSegment {
  step_id: string;
  index: number;
  out_start_ms: number;
  out_end_ms: number;
  out_duration_ms: number;
  source_start_ms: number;
  source_end_ms: number;
  speed: number;
  hold: boolean;
}

export interface PreviewTimeline {
  total_duration_ms: number;
  segments: PreviewTimelineSegment[];
}

function _voiceRes(j: { url: string; ready: boolean; timeline_url?: string | null }) {
  return {
    url: j.url?.startsWith("/") ? `${API_BASE}${j.url}` : j.url,
    ready: !!j.ready,
    timelineUrl: j.timeline_url
      ? j.timeline_url.startsWith("/")
        ? `${API_BASE}${j.timeline_url}`
        : j.timeline_url
      : null,
  };
}

/** Kick off building the voice track (enqueues once). */
export async function startVoiceTrack(
  projectId: string,
  voiceId: string,
  speed: number,
): Promise<{ url: string; ready: boolean; timelineUrl: string | null }> {
  const r = await apiFetch(`/projects/${projectId}/voice-track`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ voice_id: voiceId, speed }),
  });
  if (!r.ok) throw new Error(`voice-track failed: ${r.status}`);
  return _voiceRes(await r.json());
}

/** Poll readiness (does not re-enqueue). */
export async function pollVoiceTrack(
  projectId: string,
  voiceId: string,
  speed: number,
): Promise<{ url: string; ready: boolean; timelineUrl: string | null }> {
  const q = `voice_id=${encodeURIComponent(voiceId)}&speed=${speed}`;
  const r = await apiFetch(`/projects/${projectId}/voice-track?${q}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`voice-track poll failed: ${r.status}`);
  return _voiceRes(await r.json());
}

/** Fetch and parse a preview timeline JSON (from `timelineUrl`). */
export async function fetchPreviewTimeline(url: string): Promise<PreviewTimeline> {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error(`preview timeline fetch failed: ${r.status}`);
  return r.json();
}

export async function renderVideo(projectId: string): Promise<RenderJob> {
  const r = await apiFetch(`/projects/${projectId}/video/render`, { method: "POST" });
  if (!r.ok) throw new Error(`renderVideo failed: ${r.status}`);
  pokeActivity();
  return r.json();
}

/** Ask a render to stop. Returns the job as it stands: "done" means it finished first. */
export async function stopRender(jobId: string): Promise<RenderJob> {
  const r = await apiFetch(`/render/${jobId}/stop`, { method: "POST" });
  if (!r.ok) throw new Error(`stopRender failed: ${r.status}`);
  pokeActivity();
  return r.json();
}

export async function getRender(jobId: string): Promise<RenderJob> {
  const r = await apiFetch(`/render/${jobId}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`getRender failed: ${r.status}`);
  return r.json();
}

// ---- admin (all routes 403 for non-admins) ----
export interface AdminUser {
  id: string;
  email: string;
  name: string;
  role: "user" | "admin" | null;
  created_at: string;
  project_count: number;
}

export async function listUsers(): Promise<AdminUser[]> {
  const r = await apiFetch(`/admin/users`, { cache: "no-store" });
  if (!r.ok) throw new Error(`listUsers failed: ${r.status}`);
  return r.json();
}

export interface UsageSummary {
  videos_generated: number;
  screens_recorded: number;
  videos_uploaded: number;
  video_duration_ms: number; // combined length of the generated videos in range
  recording_duration_ms: number; // combined length of the screen recordings in range
  upload_duration_ms: number; // combined length of the uploaded videos in range
  from_date: string | null;
  to_date: string | null;
}

/** Usage totals, optionally limited to an inclusive from/to date range (YYYY-MM-DD). */
export async function getUsageSummary(from?: string, to?: string): Promise<UsageSummary> {
  const params = new URLSearchParams();
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  const qs = params.toString();
  const r = await apiFetch(`/admin/usage${qs ? `?${qs}` : ""}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`getUsageSummary failed: ${r.status}`);
  return r.json();
}

export interface UsageCost {
  cost_usd: number; // total OpenRouter spend in the range
  request_count: number;
  tokens_total: number;
  from_date: string | null;
  to_date: string | null;
}

/** Total AI spend for the range, read live from OpenRouter. Resolves to null
 *  when cost reporting isn't configured on the server (404). */
export async function getUsageCost(from?: string, to?: string): Promise<UsageCost | null> {
  const params = new URLSearchParams();
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  const qs = params.toString();
  const r = await apiFetch(`/admin/usage/cost${qs ? `?${qs}` : ""}`, { cache: "no-store" });
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`getUsageCost failed: ${r.status}`);
  return r.json();
}

export interface UsageEventRow {
  kind: "video" | "recording" | "upload";
  user_email: string | null;
  user_name: string | null;
  duration_ms: number | null;
  created_at: string;
}

export interface UsageEventsPage {
  total: number; // events matching the range, across all pages
  events: UsageEventRow[];
}

/** One page of per-event usage detail (who did what, when), newest first. */
export async function listUsageEvents(
  from?: string,
  to?: string,
  limit = 25,
  offset = 0,
): Promise<UsageEventsPage> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  const r = await apiFetch(`/admin/usage/events?${params}`, { cache: "no-store" });
  if (!r.ok) throw new Error(`listUsageEvents failed: ${r.status}`);
  return r.json();
}

export async function setUserRole(userId: string, role: "user" | "admin"): Promise<AdminUser> {
  const r = await apiFetch(`/admin/users/${userId}/role`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role }),
  });
  if (!r.ok) {
    const detail = await r.json().then((d) => d?.detail).catch(() => null);
    throw new Error(typeof detail === "string" ? detail : `setUserRole failed: ${r.status}`);
  }
  return r.json();
}

/** Set a new password for another user (admin only). Signs all their sessions
 *  out; the admin hands the password to them out of band. */
export async function resetUserPassword(userId: string, newPassword: string): Promise<void> {
  const r = await apiFetch(`/admin/users/${userId}/password`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ new_password: newPassword }),
  });
  if (!r.ok) {
    const detail = await r.json().then((d) => d?.detail).catch(() => null);
    throw new Error(
      typeof detail === "string" ? detail : `resetUserPassword failed: ${r.status}`,
    );
  }
}
