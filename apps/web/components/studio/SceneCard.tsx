"use client";

/**
 * One box of the AI Video storyboard: a small preview of the slide in the video's
 * colours (with its screenshot or picture), the visual to show, and its words.
 *
 * The preview is a sketch drawn in the browser, not a render: it shows what is on
 * the slide and where, without costing anything. The video itself is drawn by
 * worker/pipeline/studio_assets/scene.html.
 */

import { useState, type CSSProperties } from "react";
import { mediaUrl } from "@/lib/api";
import type { Studio, StudioPlan, StudioScene } from "@/lib/studio";
import { IconArrowDown, IconArrowUp, IconTrash, IconUpload } from "@/components/icons";

export const THEMES = [
  { id: "tarento", name: "Tarento", colors: ["#17283C", "#1E8F8E", "#F0A500"] },
  { id: "midnight", name: "Midnight blue", colors: ["#071046", "#1f6bff", "#22c8ee"] },
  { id: "violet", name: "Violet", colors: ["#170b33", "#a855f7", "#f472b6"] },
  { id: "blossom", name: "Pink blossom (matte)", colors: ["#7A2E45", "#C9728A", "#FBE9E8"] },
];

const TYPE_LABEL: Record<StudioScene["type"], string> = {
  hook: "Big words",
  title: "Title",
  points: "Key points",
  compare: "Comparison",
  flow: "How it works",
  stack: "Building blocks",
  cards: "Card stack",
  layout: "Matched design",
  media: "Screen",
  outro: "Closing",
};

/** The on-screen words of a scene as editable lines, for the layouts that are a plain list. */
const LIST_FIELD: Partial<Record<StudioScene["type"], "lines" | "points">> = { hook: "lines", points: "points", media: "points" };

type Look = { ink: string; acc: string; cta: string; bg: string; fg: string; panel: string; panelInk: string };

function lookOf(plan: StudioPlan): Look {
  const preset = THEMES.find((t) => t.id === plan.theme) ?? THEMES[0];
  const [ink, acc, cta] = plan.theme === "custom" && plan.palette ? [plan.palette.ink, plan.palette.acc, plan.palette.cta] : preset.colors;
  const dark = plan.theme === "custom" && plan.palette ? plan.palette.d[0] : ink;
  if (plan.theme === "blossom") return { ink, acc, cta: acc, bg: "#B25A72", fg: "#fff", panel: "#FFF8F4", panelInk: ink };
  if (plan.design === "bold") return { ink, acc, cta: acc, bg: "#F6F7F9", fg: ink, panel: "#fff", panelInk: ink };
  if (plan.design === "editorial") return { ink, acc, cta, bg: dark, fg: "#fff", panel: "#EEF1F3", panelInk: ink };
  const glow = `radial-gradient(circle at 15% 90%, ${acc}88, transparent 55%), radial-gradient(circle at 88% 10%, ${cta}55, transparent 45%), ${dark}`;
  return { ink, acc, cta, bg: glow, fg: "#fff", panel: "rgba(255,255,255,.14)", panelInk: "#fff" };
}

/** The slide, sketched at the size of the box. Sizes are in cqw: % of its width. */
function Preview({ scene, look, picture }: { scene: StudioScene; look: Look; picture?: string | null }) {
  const panel: CSSProperties = { background: look.panel, color: look.panelInk, borderRadius: "2cqw", padding: "2cqw 2.6cqw" };
  const head = (text: string, size = 7) => (
    <p className="font-extrabold leading-tight tracking-tight" style={{ fontSize: `${size}cqw` }}>
      {text}
    </p>
  );
  const list = (items: string[]) => (
    <ul style={{ fontSize: "3.3cqw" }}>
      {items.map((p, i) => (
        <li key={i} className="flex items-center gap-[1.4cqw] truncate py-[.5cqw]">
          <span className="flex-none rounded-full" style={{ width: "1.8cqw", height: "1.8cqw", background: look.acc }} />
          <span className="truncate">{p}</span>
        </li>
      ))}
    </ul>
  );
  const img = (cls: string) =>
    // eslint-disable-next-line @next/next/no-img-element
    picture ? <img src={mediaUrl(picture)} alt="" loading="lazy" className={cls} /> : null;

  let body;
  if (scene.type === "layout") {
    const tone = (c?: string) => (c ? ({ ink: look.ink, mid: look.ink, acc: look.acc, cta: look.cta, white: "#fff", black: "#0b0d10" }[c] ?? c) : undefined);
    body = (scene.blocks ?? []).map((b, i) => (
      <div
        key={i}
        className="absolute flex items-center justify-center overflow-hidden text-center leading-tight"
        style={{
          left: `${(b.x ?? 0) / 19.2}%`,
          top: `${(b.y ?? 0) / 10.8}%`,
          width: `${(b.w ?? 0) / 19.2}%`,
          height: `${(b.h ?? 0) / 10.8}%`,
          borderRadius: b.k === "circle" ? "50%" : b.k === "pill" ? 999 : `${(b.r ?? 0) / 19.2}cqw`,
          background: tone(b.fill) ?? (b.glass ? "#ffffff24" : undefined),
          color: tone(b.color) ?? "#fff",
          fontSize: `${(b.size ?? 36) / 19.2}cqw`,
          fontWeight: b.weight ?? 500,
        }}
      >
        {b.text}
      </div>
    ));
  } else if (scene.type === "media") {
    const words = scene.title || scene.points?.length;
    body = (
      <div className="flex h-full items-center gap-[3cqw] p-[4cqw]">
        {words ? (
          <div className="w-[34%] flex-none" style={panel}>
            {head(scene.title, 4)}
            {list((scene.points ?? []).slice(0, 3))}
          </div>
        ) : null}
        <div className="min-w-0 flex-1 overflow-hidden rounded-[1.6cqw] shadow-2xl ring-[.6cqw] ring-white/20">
          {img("aspect-video w-full object-cover object-top")}
        </div>
      </div>
    );
  } else if (scene.type === "hook") {
    body = <div className="flex h-full items-center justify-center p-[6cqw] text-center">{head(scene.lines?.[0] ?? scene.title, 9)}</div>;
  } else if (scene.type === "title" || scene.type === "outro") {
    body = (
      <div className="flex h-full flex-col items-center justify-center gap-[2cqw] p-[6cqw] text-center">
        {head(scene.title, 8)}
        {scene.subtitle && <p className="opacity-80" style={{ fontSize: "3.6cqw" }}>{scene.subtitle}</p>}
        {scene.cta && (
          <span className="rounded-full px-[3.5cqw] py-[1.2cqw] font-bold" style={{ background: look.cta, color: "#0b1620", fontSize: "3.2cqw" }}>
            {scene.cta}
          </span>
        )}
      </div>
    );
  } else if (scene.type === "compare") {
    body = (
      <div className="flex h-full flex-col justify-center gap-[1.4cqw] p-[5cqw] text-center" style={{ fontSize: "3.2cqw" }}>
        <div className="grid grid-cols-2 gap-[1.4cqw] font-extrabold" style={{ fontSize: "4.4cqw" }}>
          <span className="opacity-70">{scene.left}</span>
          <span>{scene.right}</span>
        </div>
        {scene.rows?.slice(0, 4).map((r, i) => (
          <div key={i} className="grid grid-cols-2 gap-[1.4cqw]">
            <span className="truncate" style={panel}>{r[1]}</span>
            <span className="truncate font-bold text-white" style={{ ...panel, background: look.acc, color: "#fff" }}>{r[2]}</span>
          </div>
        ))}
      </div>
    );
  } else if (scene.type === "flow") {
    const column = (items: string[]) => (
      <div className="flex min-w-0 flex-1 flex-col gap-[1.6cqw]">
        {items.map((x, i) => (
          <span key={i} className="truncate bg-white text-center font-bold" style={{ color: look.ink, borderRadius: "1.6cqw", padding: "2cqw 1cqw" }}>{x}</span>
        ))}
      </div>
    );
    body = (
      <div className="flex h-full flex-col justify-center gap-[3cqw] p-[5cqw]" style={{ fontSize: "3cqw" }}>
        <div className="text-center">{head(scene.title, 4.6)}</div>
        <div className="flex items-center gap-[3cqw]">
          {column(scene.inputs ?? [])}
          <span className="flex-none text-center font-extrabold text-white" style={{ background: look.acc, borderRadius: "3cqw", padding: "5cqw 3cqw" }}>{scene.hub || scene.title}</span>
          {column(scene.outputs ?? [])}
        </div>
      </div>
    );
  } else if (scene.type === "stack") {
    body = (
      <div className="flex h-full flex-col justify-center gap-[1.4cqw] px-[12cqw]">
        {scene.items?.map((x, i) => (
          <div key={i} className="flex items-baseline gap-[2cqw] text-white" style={{ background: look.acc, borderRadius: "1.6cqw", padding: "1.4cqw 3cqw", marginLeft: `${i * 3}cqw` }}>
            <span className="font-extrabold" style={{ fontSize: "4.2cqw" }}>{x.title}</span>
            <span className="truncate opacity-85" style={{ fontSize: "3cqw" }}>{x.sub}</span>
          </div>
        ))}
      </div>
    );
  } else if (scene.type === "cards") {
    body = (
      <div className="flex h-full flex-col items-center gap-[3cqw] p-[5cqw]">
        {head(scene.title, 6.5)}
        <div className="flex justify-center">
          {scene.cards?.map((c, i) => (
            <span key={i} className="-mx-[1.5cqw] w-[24cqw] bg-white shadow-xl" style={{ color: "#0d1a22", borderRadius: "2cqw", padding: "2.4cqw", height: "30cqw", transform: `rotate(${[-7, 4, -3, 6, -2][i % 5]}deg)`, fontSize: "2.8cqw" }}>
              <b className="block truncate">{c.title}</b>
              <span className="opacity-70">{c.lines?.[0]}</span>
            </span>
          ))}
        </div>
      </div>
    );
  } else {
    body = (
      <div className="flex h-full items-center justify-center p-[6cqw]">
        <div className="w-[78%]" style={panel}>
          {head(scene.title, 5.4)}
          {list(scene.points ?? [])}
        </div>
      </div>
    );
  }
  const bg = scene.type === "layout" && scene.bg?.length ? `radial-gradient(circle at 18% 80%, ${scene.bg[1] ?? scene.bg[0]}, transparent 55%), ${scene.bg[0]}` : look.bg;
  return (
    <div className="relative aspect-video w-full overflow-hidden" style={{ background: bg, color: look.fg, containerType: "inline-size" }}>
      {body}
    </div>
  );
}

export function SceneCard({
  scene,
  index,
  count,
  plan,
  media,
  disabled,
  onChange,
  onMove,
  onDelete,
  onUpload,
}: {
  scene: StudioScene;
  index: number;
  count: number;
  plan: StudioPlan;
  media: Studio["media"];
  disabled: boolean;
  onChange: (s: StudioScene) => void;
  onMove: (by: number) => void;
  onDelete: () => void;
  onUpload: () => void;
}) {
  const [picking, setPicking] = useState(false);
  const list = LIST_FIELD[scene.type];
  const shown = media.find((m) => m.id === scene.media);
  const visuals = media.filter((m) => m.kind !== "style" && m.key);
  // A designed slide places its own pictures, so its visual isn't picked here.
  const canPick = scene.type !== "layout";
  const summary =
    scene.type === "compare"
      ? scene.rows?.map((r) => `${r[0]}: ${r[1]} → ${r[2]}`)
      : scene.type === "flow"
        ? [`${scene.inputs?.join(", ")} → ${scene.hub || scene.title} → ${scene.outputs?.join(", ")}`]
        : scene.type === "stack"
          ? scene.items?.map((i) => `${i.title}: ${i.sub}`)
          : scene.type === "cards"
            ? scene.cards?.map((c) => [c.title, ...c.lines].join(" · "))
            : scene.type === "layout"
              ? [(scene.blocks ?? []).map((b) => b.text).filter(Boolean).join(" · ")]
              : undefined;

  const show = (id: string | null) => {
    setPicking(false);
    const points = scene.points ?? scene.lines?.slice(0, 3) ?? [];
    onChange(id ? { ...scene, type: "media", media: id, points } : { ...scene, type: "points", media: undefined, points });
  };
  const iconBtn = "rounded-md p-1.5 text-[var(--text-3)] hover:bg-[var(--hover)] hover:text-[var(--text)] disabled:opacity-30";
  const field = "input !rounded-xl";

  return (
    <li className="card group flex flex-col overflow-hidden !rounded-2xl p-0 transition-shadow hover:shadow-xl">
      <div className="relative">
        <Preview scene={scene} look={lookOf(plan)} picture={shown?.key} />
        <span className="absolute left-2.5 top-2.5 flex items-center gap-1.5 rounded-full bg-black/55 py-1 pl-1 pr-2.5 text-[11px] font-semibold text-white backdrop-blur">
          <span className="flex h-5 w-5 items-center justify-center rounded-full bg-white text-[11px] text-black">{index + 1}</span>
          {TYPE_LABEL[scene.type]}
        </span>
      </div>

      <div className="flex items-center gap-1 border-b border-[var(--border)] px-2.5 py-1.5">
        {canPick && (
          <button className="btn btn-ghost btn-sm flex-none whitespace-nowrap" disabled={disabled} aria-expanded={picking} onClick={() => setPicking(!picking)}>
            {shown ? "Change visual" : "Add visual"}
          </button>
        )}
        {shown && <span className="min-w-0 truncate text-xs text-[var(--text-3)]">{shown.label}</span>}
        <span className="ml-auto flex flex-none">
          <button className={iconBtn} disabled={disabled || index === 0} onClick={() => onMove(-1)} aria-label="Move scene earlier" title="Move earlier">
            <IconArrowUp width={14} height={14} />
          </button>
          <button className={iconBtn} disabled={disabled || index === count - 1} onClick={() => onMove(1)} aria-label="Move scene later" title="Move later">
            <IconArrowDown width={14} height={14} />
          </button>
          <button className={iconBtn} disabled={disabled || count === 1} onClick={onDelete} aria-label="Delete scene" title="Delete scene">
            <IconTrash width={14} height={14} />
          </button>
        </span>
      </div>

      {picking && (
        <div className="grid max-h-48 grid-cols-4 gap-2 overflow-y-auto border-b border-[var(--border)] bg-[var(--hover)] p-2.5">
          <button className="aspect-video rounded-lg border border-[var(--border)] bg-[var(--card)] text-[11px]" onClick={() => show(null)}>
            Text only
          </button>
          {visuals.map((m) => (
            <button key={m.id} title={m.label} aria-label={`Show ${m.label}`} aria-pressed={m.id === scene.media} onClick={() => show(m.id)}
              className={`overflow-hidden rounded-lg border-2 ${m.id === scene.media ? "border-[var(--brand)]" : "border-transparent"}`}>
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={mediaUrl(m.key!)} alt="" loading="lazy" className="aspect-video w-full object-cover object-top" />
            </button>
          ))}
          <button className="flex aspect-video flex-col items-center justify-center rounded-lg border border-dashed border-[var(--border-strong)] bg-[var(--card)] text-[11px]" onClick={onUpload}>
            <IconUpload width={13} height={13} /> Upload
          </button>
        </div>
      )}

      <div className="flex-1 space-y-2 p-3">
        {scene.type !== "hook" && scene.type !== "stack" && scene.type !== "compare" && scene.type !== "layout" && (
          <input className={`${field} font-semibold`} aria-label={`Scene ${index + 1} title`} placeholder="Title on screen" maxLength={60}
            value={scene.title} disabled={disabled} onChange={(e) => onChange({ ...scene, title: e.target.value })} />
        )}
        {list && (
          <textarea className={`${field} resize-none`} aria-label={`Scene ${index + 1} words on screen`} placeholder="Words on screen, one per line"
            rows={Math.max(1, scene[list]?.length ?? 1)} value={(scene[list] ?? []).join("\n")} disabled={disabled}
            onChange={(e) => onChange({ ...scene, [list]: e.target.value.split("\n").slice(0, 4) })} />
        )}
        {summary && (
          <ul className="space-y-0.5 text-[12.5px] text-[var(--text-2)]">
            {summary.map((line, i) => (
              <li key={i} className="line-clamp-2">{line}</li>
            ))}
          </ul>
        )}
        <label className="block">
          <span className="eyebrow">Voice-over</span>
          <textarea className={`${field} mt-1 resize-none text-[var(--text-2)]`} aria-label={`Scene ${index + 1} narration`}
            placeholder="What the voice says (leave empty for a silent scene)" rows={Math.min(10, Math.max(2, Math.ceil(scene.narration.length / 32)))}
            maxLength={600} value={scene.narration} disabled={disabled} onChange={(e) => onChange({ ...scene, narration: e.target.value })} />
        </label>
      </div>
    </li>
  );
}
