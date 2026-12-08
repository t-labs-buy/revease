/** AI Video (apps/api/app/routers/studio.py): chat → storyboard → video. Only
 *  `sendMessage` spends AI credits; everything else runs on our own servers. */
import { apiFetch, errorDetail } from "@/lib/http";

export type SceneType = "hook" | "title" | "points" | "compare" | "flow" | "stack" | "cards" | "media" | "outro" | "layout";

export interface StudioScene {
  id: string;
  type: SceneType;
  narration: string;
  title: string;
  subtitle: string;
  media?: string;
  lines?: string[];
  points?: string[];
  items?: { title: string; sub: string }[];
  left?: string;
  right?: string;
  rows?: string[][];
  inputs?: string[];
  hub?: string;
  outputs?: string[];
  cta?: string;
  /** A slide laid out to match a reference, on a 1920x1080 frame. */
  blocks?: { k: string; text?: string; x?: number; y?: number; w?: number; h?: number; r?: number; fill?: string; color?: string; glass?: boolean; size?: number; weight?: number; media?: string }[];
  bg?: string[];
  cards?: { title: string; lines: string[] }[];
}

/** Colours taken from a picture or YouTube reference (app/studio_look.py). */
export interface Palette {
  ink: string;
  mid: string;
  acc: string;
  cta: string;
  ctaInk: string;
  d: string[];
  l: string[];
}

export interface StudioPlan {
  title: string;
  theme: string;
  design?: string; // glass | editorial | bold
  theme_chosen?: boolean; // false = still to be asked
  palette?: Palette;
  voice_id: string;
  music: boolean;
  scenes: StudioScene[];
}

export interface StudioUsage {
  at: string;
  kind: "storyboard" | "change";
  model: string;
  input: number;
  output: number;
  cost: number | null; // US dollars, as billed
}

export interface Studio {
  project_id: string;
  name: string;
  status: "idle" | "queued" | "running" | "cancelling" | "ready" | "error" | "needs_login";
  progress: number | null;
  message: string | null;
  error: string | null;
  ai_available: boolean;
  ai_calls: number;
  /** Every AI call this video made. Empty for videos made before it was tracked. */
  usage: StudioUsage[];
  usage_total: { calls: number; input: number; output: number; cost: number | null };
  messages: { role: "user" | "assistant"; text: string }[];
  plan: StudioPlan | null;
  seconds: number;
  media: { id: string; kind: "picture" | "clip" | "style"; label: string; key?: string | null; palette?: Palette | null }[];
  slides: number;
  has_video: boolean;
  outdated: boolean;
  /** Set while a linked site needs a sign-in before it can be recorded. */
  login: { host: string; reason: string } | null;
}

export interface StudioSummary {
  project_id: string;
  name: string;
  status: Studio["status"];
  scenes: number;
  cost: number | null;
  updated_at: string;
}

export const isBusy = (s: Studio | null) => !!s && ["queued", "running", "cancelling"].includes(s.status);

/** Small amounts need their decimals: $0.034, not $0.03. */
export const money = (usd: number) => (usd > 0 && usd < 0.001 ? "under $0.001" : `$${usd.toFixed(usd < 1 ? 3 : 2)}`);

async function call<T>(path: string, fallback: string, init?: RequestInit): Promise<T> {
  const r = await apiFetch(path, { cache: "no-store", ...init });
  if (!r.ok) throw new Error(await errorDetail(r, fallback));
  return r.json();
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body ?? {}),
});

export const listStudios = () => call<StudioSummary[]>("/studio", "Could not load your AI videos.");
export const createStudio = () => call<Studio>("/studio", "Could not start a new AI video.", json("POST"));
export const getStudio = (id: string) => call<Studio>(`/studio/${id}`, "Could not load this AI video.");

/** Whether a project was made with AI Video (the editor shows a link back to it). */
export async function hasStudio(id: string): Promise<boolean> {
  return (await apiFetch(`/studio/${id}`, { cache: "no-store" })).ok;
}

export const sendMessage = (id: string, text: string, minutes: number) =>
  call<Studio>(`/studio/${id}/messages`, "The AI could not answer. Please try again.", json("POST", { text, minutes }));
export const savePlan = (id: string, plan: StudioPlan) =>
  call<Studio>(`/studio/${id}/plan`, "Could not save the storyboard.", json("PUT", { plan }));
export const attachRecording = (id: string, projectId: string) =>
  call<Studio>(`/studio/${id}/recording`, "Could not use that recording.", json("POST", { project_id: projectId }));
export const generateStudio = (id: string) =>
  call<Studio>(`/studio/${id}/generate`, "Could not start generating.", json("POST"));
/** The sign-in a linked site needs: used once to record it, never saved. */
export const giveLogin = (id: string, username: string, password: string) =>
  call<Studio>(`/studio/${id}/login`, "Could not sign in. Please try again.", json("POST", { username, password }));
export const skipLogin = (id: string) => call<Studio>(`/studio/${id}/login/skip`, "Could not continue.", json("POST"));
export const cancelStudio = (id: string) => call<Studio>(`/studio/${id}/cancel`, "Could not cancel.", json("POST"));

export function attachFile(id: string, file: File): Promise<Studio> {
  const body = new FormData();
  body.append("file", file);
  return call<Studio>(`/studio/${id}/files`, "Could not read that file.", { method: "POST", body });
}
