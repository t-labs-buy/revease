/**
 * Applying a brand package to a video. Pure, so it can be tested.
 *
 * A brand is COPIED into the video when applied, not linked: editing the package
 * later doesn't change videos already made with it until the brand is applied
 * again, so a finished video never changes unexpectedly.
 */

import type { BrandPackage, EditSpec, MediaInsert } from "./api";

export const BRAND_INTRO_ID = "brand-intro";
export const BRAND_OUTRO_ID = "brand-outro";
const BRAND_INSERTS = [BRAND_INTRO_ID, BRAND_OUTRO_ID];
const TITLE_MS = 3000;
const VIDEO_MS = 5000; // a placeholder: the renderer plays the whole clip

type Settings = Record<string, unknown>;
const str = (s: Settings, k: string) => (typeof s[k] === "string" ? (s[k] as string).trim() : "");
const color = (s: Settings, k: string, fallback: string) =>
  /^#?[0-9a-f]{6}$/i.test(str(s, k)) ? `#${str(s, k).replace("#", "")}` : fallback;

/** The brand as stored in the video. */
export function brandFromPackage(pkg: BrandPackage): NonNullable<EditSpec["brand"]> {
  const s = pkg.settings ?? {};
  return {
    package_id: pkg.id,
    name: pkg.name,
    logo_key: str(s, "logo_key") || undefined,
    logo_url: str(s, "logo_url") || undefined,
    logo_position: str(s, "logo_position") || "Top Right",
    primary_color: color(s, "primary_color", "#1E8F8E"),
    accent_color: color(s, "accent_color", "#16283C"),
    bg_color: color(s, "bg_color", "#0b0b12"),
    text_color: color(s, "text_color", "#ffffff"),
  };
}

function card(id: string, position: "start" | "end", s: Settings, which: "intro" | "outro"): MediaInsert | null {
  const video = str(s, `${which}_video_key`);
  if (video) {
    return {
      id, type: "video", media_key: video, name: which === "intro" ? "Brand intro" : "Brand outro",
      position, duration_ms: VIDEO_MS, keep_audio: true, fit: "contain",
    };
  }
  const text = str(s, which);
  return text ? { id, type: "title", title: text, position, duration_ms: TITLE_MS } : null;
}

/** The video with this brand applied: logo, colours, backdrop, intro/outro, voice.
 *  Applying again replaces the previous brand's intro and outro, never doubles them,
 *  and keeps the logo size and position the user set in this video for that package. */
export function applyBrand(spec: EditSpec, pkg: BrandPackage): EditSpec {
  const s = pkg.settings ?? {};
  const prev = spec.brand?.package_id === pkg.id ? spec.brand : undefined;
  const brand = brandFromPackage(pkg);
  if (prev?.logo_position) brand.logo_position = prev.logo_position;
  if (prev?.logo_size) brand.logo_size = prev.logo_size;
  if (typeof prev?.logo_x === "number" && typeof prev?.logo_y === "number") {
    brand.logo_x = prev.logo_x;
    brand.logo_y = prev.logo_y;
  }
  const kept = (spec.inserts ?? []).filter((i) => !BRAND_INSERTS.includes(i.id));
  const intro = card(BRAND_INTRO_ID, "start", s, "intro");
  const outro = card(BRAND_OUTRO_ID, "end", s, "outro");
  const voiceId = str(s, "voice_id");
  const speed = typeof s.voice_speed === "number" && s.voice_speed > 0 ? s.voice_speed : spec.voice.speed;
  return {
    ...spec,
    brand,
    background: { enabled: true, style: "brand" },
    inserts: [...(intro ? [intro] : []), ...kept, ...(outro ? [outro] : [])],
    voice: voiceId ? { ...spec.voice, voice_id: voiceId, speed } : spec.voice,
  };
}

/** The video without a brand: its logo, colours, backdrop and intro/outro go. The
 *  voice it set stays, since the user may have kept it on purpose. */
export function removeBrand(spec: EditSpec): EditSpec {
  const { brand: _brand, ...rest } = spec;
  return {
    ...rest,
    inserts: (spec.inserts ?? []).filter((i) => !BRAND_INSERTS.includes(i.id)),
    background:
      spec.background?.style === "brand" ? { enabled: false, style: "indigo" } : spec.background,
  };
}
