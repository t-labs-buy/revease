/**
 * Title card templates — a port of apps/workers/worker/pipeline/titlecard.py.
 * The Media tab draws this as the card's preview; the render draws the Python one.
 * Same numbers, same line breaks: change both together.
 */

export const TITLE_TEMPLATES = ["classic", "split", "bold"] as const;
export type TitleTemplate = (typeof TITLE_TEMPLATES)[number];

const PRIMARY = "1E8F8E";
const ACCENT = "16283C";
const NAVY = "16283C";
const LIGHT_BG = "F7F8F6";
const GREY = "4B5D6C";
export const LINE = 1.2;
const GLYPH = { regular: 0.56, bold: 0.63, caps: 0.74 } as const;

export interface CardText {
  text: string;
  x: number;
  y: number;
  size: number;
  color: string;
  alpha: number;
  bold: boolean;
  align: "left" | "center";
}
export interface CardRect {
  x: number;
  y: number;
  w: number;
  h: number;
  color: string;
  alpha?: number;
}
export interface CardLayout {
  bg: { c0: string; c1: string } | { color: string };
  rects: CardRect[];
  texts: CardText[];
  logo: { x: number; y: number; h: number; anchor: "left" | "center" | "right" } | null;
}

export interface CardInput {
  template?: string;
  title?: string;
  subtitle?: string;
  label?: string;
  bg_color?: string; // the card's own background; unset = the design's
  block_color?: string; // split panel: the left block; unset = the brand's main colour
}
export interface CardBrand {
  primary_color?: string;
  accent_color?: string;
  text_color?: string;
}

export function templateOf(item: CardInput): TitleTemplate | null {
  return (TITLE_TEMPLATES as readonly string[]).includes(item.template ?? "") ? (item.template as TitleTemplate) : null;
}

function hex6(color: unknown, fallback: string): string {
  const c = String(color ?? "").replace(/^#/, "");
  return /^[0-9a-fA-F]{6}$/.test(c) ? c.toUpperCase() : fallback;
}

export function luminance(h: string): number {
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
const darkInk = (c: string) => (luminance(c) < 0.45 ? c : NAVY);
const inkOn = (bg: string) => (luminance(bg) < 0.6 ? "FFFFFF" : NAVY);

/** Python's textwrap.wrap for plain words: greedy, long words split at `width`. */
function textwrap(text: string, width: number): string[] {
  const lines: string[] = [];
  let cur = "";
  for (let word of text.split(" ")) {
    while (word.length > width) {
      // textwrap breaks an over-long word, filling the current line first
      const room = cur ? width - cur.length - 1 : width;
      if (room <= 0) {
        lines.push(cur);
        cur = "";
        continue;
      }
      const head = word.slice(0, room);
      cur = cur ? `${cur} ${head}` : head;
      lines.push(cur);
      cur = "";
      word = word.slice(room);
    }
    if (!word) continue;
    if (!cur) cur = word;
    else if (cur.length + 1 + word.length <= width) cur = `${cur} ${word}`;
    else {
      lines.push(cur);
      cur = word;
    }
  }
  if (cur) lines.push(cur);
  return lines;
}

export function wrap(text: string, size: number, availW: number, style: keyof typeof GLYPH, maxLines: number): string[] {
  let t = String(text ?? "").split(/\s+/).filter(Boolean).join(" ");
  if (style === "caps") t = t.toUpperCase();
  const chars = Math.max(4, Math.floor(availW / (size * GLYPH[style])));
  let lines = t ? textwrap(t, chars) : [];
  if (lines.length > maxLines) {
    lines = lines.slice(0, maxLines);
    const last = lines[maxLines - 1];
    lines[maxLines - 1] = (last.length < chars ? last : last.slice(0, chars - 1)).trimEnd() + "…";
  }
  return lines;
}

const block = (lines: string[], size: number) => lines.length * size * LINE;
// Python's round() is banker's rounding; half-way cases are rare enough in pixel maths
// that Math.round agrees everywhere a test looks
const r = Math.round;

export function cardLayout(
  item: CardInput,
  dims: [number, number],
  brand: CardBrand | null | undefined,
  hasLogo: boolean,
  logoRatio: number | null = null,
): CardLayout {
  const [w, h] = dims;
  const u = w / 100;
  const b = brand ?? {};
  const primary = hex6(b.primary_color, PRIMARY);
  const accent = hex6(b.accent_color, ACCENT);
  const heading = String(item.title ?? "");
  const subtitle = String(item.subtitle ?? "");
  const label = String(item.label ?? "");
  const t = templateOf(item) ?? "classic";
  const picked = hex6(item.bg_color, "") || null;
  const rects: CardRect[] = [];
  const texts: CardText[] = [];
  let logo: CardLayout["logo"] = null;
  let bg: CardLayout["bg"];

  const plate = (x: number, y: number, lh: number, anchor: "left" | "center" | "right") => {
    if (!logoRatio) return;
    const pad = 1.2 * u;
    const lw = lh * logoRatio;
    const left = { left: x, center: x - lw / 2, right: x - lw }[anchor];
    rects.push({ x: Math.max(0, r(left - pad)), y: Math.max(0, r(y - pad)), w: r(lw + 2 * pad), h: r(lh + 2 * pad), color: "FFFFFF", alpha: 0.92 });
  };
  const lightInks = (bgHex: string): [string, string] =>
    luminance(bgHex) >= 0.6 ? [darkInk(accent), GREY] : ["FFFFFF", "D5DEE5"];

  const put = (lines: string[], x: number, y: number, size: number, color: string, bold: boolean,
    align: "left" | "center", alpha = 1): number => {
    lines.forEach((line, i) =>
      texts.push({ text: line, x: r(x), y: r(y + i * size * LINE), size: r(size), color, alpha, bold, align }));
    return y + block(lines, size);
  };

  if (t === "classic") {
    bg = picked ? { color: picked } : { c0: primary, c1: accent };
    let ink = hex6(b.text_color, "FFFFFF");
    if (picked && Math.abs(luminance(ink) - luminance(picked)) < 0.4) ink = inkOn(picked);
    const hs = 5.6 * u, ss = 2.6 * u, lh = 5.5 * u;
    const hl = wrap(heading, hs, 0.84 * w, "bold", 3);
    const sl = wrap(subtitle, ss, 0.84 * w, "regular", 2);
    const parts = [block(hl, hs)];
    if (sl.length) parts.push(1.6 * u, block(sl, ss));
    if (hasLogo) parts.push(3 * u, lh);
    let y = (h - parts.reduce((a, v) => a + v, 0)) / 2;
    y = put(hl, w / 2, y, hs, ink, true, "center");
    if (sl.length) y = put(sl, w / 2, y + 1.6 * u, ss, ink, false, "center", 0.85);
    if (hasLogo) {
      const ly = y + 3 * u;
      logo = { x: r(w / 2), y: r(ly), h: r(lh), anchor: "center" };
      if (!picked || luminance(picked) < 0.6) plate(w / 2, ly, lh, "center");
    }
  } else if (t === "split") {
    const side = picked ?? LIGHT_BG;
    bg = { color: side };
    const [headInk, subInk] = lightInks(side);
    const blockColor = hex6(item.block_color, "") || primary; // the left block's own colour
    const pw = r(0.38 * w);
    rects.push({ x: 0, y: 0, w: pw, h, color: blockColor });
    if (label) {
      const ls = 7 * u;
      const ll = wrap(label, ls, pw - 8 * u, "bold", 2);
      put(ll, 4 * u, (h - block(ll, ls)) / 2, ls, inkOn(blockColor), true, "left");
    }
    const x0 = pw + 5 * u;
    const avail = w - x0 - 5 * u;
    const hs = 5 * u, ss = 2.3 * u;
    const hl = wrap(heading, hs, avail, "bold", 3);
    const sl = wrap(subtitle, ss, avail, "regular", 2);
    const barH = 0.8 * u, barGap = 2 * u;
    const total = barH + barGap + block(hl, hs) + (sl.length ? 1.4 * u + block(sl, ss) : 0);
    let y = (h - total) / 2;
    rects.push({ x: r(x0), y: r(y), w: r(8 * u), h: Math.max(2, r(barH)), color: blockColor });
    y = put(hl, x0, y + barH + barGap, hs, headInk, true, "left");
    if (sl.length) put(sl, x0, y + 1.4 * u, ss, subInk, false, "left");
    if (hasLogo) {
      const lh = 4.5 * u;
      logo = { x: r(w - 4 * u), y: r(h - 4 * u - lh), h: r(lh), anchor: "right" };
      if (luminance(side) < 0.6) plate(w - 4 * u, h - 4 * u - lh, lh, "right");
    }
  } else {
    const side = picked ?? LIGHT_BG;
    bg = { color: side };
    const [headInk, subInk] = lightInks(side);
    const m = 7 * u, foot = 5 * u;
    rects.push({ x: r(m), y: r(m), w: r(10 * u), h: Math.max(2, r(u)), color: primary });
    const ss = 2.3 * u, lh = 4.5 * u;
    const sl = wrap(subtitle, ss, (w - 2 * m) * (hasLogo ? 0.6 : 1), "regular", 2);
    const footH = Math.max(block(sl, ss), hasLogo ? lh : 0);
    const footTop = h - foot - footH;
    if (sl.length) put(sl, m, h - foot - block(sl, ss), ss, subInk, false, "left");
    if (hasLogo) {
      logo = { x: r(w - m), y: r(h - foot - lh), h: r(lh), anchor: "right" };
      if (luminance(side) < 0.6) plate(w - m, h - foot - lh, lh, "right");
    }
    const hs = 8.4 * u;
    const hl = wrap(heading, hs, w - 2 * m, "caps", 3);
    const top = m + u + 2 * u, bottom = footTop - 2 * u;
    const y = Math.max(top, top + (bottom - top - block(hl, hs)) / 2);
    put(hl, m, y, hs, headInk, true, "left");
  }
  return { bg, rects, texts, logo };
}
