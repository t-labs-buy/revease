"use client";

/**
 * A designed title card drawn from lib/titleCard (the port of the render's layout),
 * so the Media tab shows what the generated video will. Laid out at the export's
 * pixel size, then scaled down to fit.
 */

import { useEffect, useRef, useState } from "react";
import { cardLayout, LINE, type CardBrand, type CardInput } from "@/lib/titleCard";

/** Pixel size the card is laid out at: 1080 on the short side, the video's shape. */
export function cardDims(aspect?: string): [number, number] {
  if (aspect === "9:16") return [1080, 1920];
  if (aspect === "1:1") return [1080, 1080];
  return [1920, 1080];
}

export function TitleCardPreview({
  item,
  brand,
  logoSrc,
  aspect,
}: {
  item: CardInput;
  brand?: CardBrand | null;
  logoSrc?: string | null;
  aspect?: string;
}) {
  const [W, H] = cardDims(aspect);
  const box = useRef<HTMLDivElement | null>(null);
  const [scale, setScale] = useState(0);
  const [ratio, setRatio] = useState<number | null>(null);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const fit = () => setScale(el.clientWidth / W);
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, [W]);
  useEffect(() => setRatio(null), [logoSrc]);

  const card = cardLayout(item, [W, H], brand, !!logoSrc, ratio);
  const bg = "c0" in card.bg
    ? `linear-gradient(to bottom right, #${card.bg.c0}, #${card.bg.c1})`
    : `#${card.bg.color}`;
  const shift = { left: "0", center: "-50%", right: "-100%" } as const;

  return (
    <div
      ref={box}
      className="relative w-full overflow-hidden rounded-md ring-1 ring-[var(--border)]"
      style={{ aspectRatio: `${W} / ${H}` }}
      aria-label="Title card preview"
    >
      <div
        className="absolute left-0 top-0 origin-top-left"
        style={{ width: W, height: H, background: bg, transform: `scale(${scale})`, fontFamily: '"DejaVu Sans", Verdana, sans-serif' }}
      >
        {card.rects.map((r, i) => (
          <div
            key={i}
            className="absolute"
            style={{ left: r.x, top: r.y, width: r.w, height: r.h, background: `#${r.color}`, opacity: r.alpha ?? 1 }}
          />
        ))}
        {logoSrc && card.logo && (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={logoSrc}
            alt=""
            draggable={false}
            onLoad={(e) => {
              const i = e.currentTarget;
              if (i.naturalHeight) setRatio(i.naturalWidth / i.naturalHeight);
            }}
            className="absolute max-w-none"
            style={{ left: card.logo.x, top: card.logo.y, height: card.logo.h, width: "auto", transform: `translateX(${shift[card.logo.anchor]})` }}
          />
        )}
        {card.texts.map((t, i) => (
          <div
            key={i}
            className="absolute whitespace-nowrap"
            style={{
              left: t.x,
              top: t.y,
              fontSize: t.size,
              lineHeight: LINE,
              fontWeight: t.bold ? 700 : 400,
              color: `#${t.color}`,
              opacity: t.alpha,
              transform: t.align === "center" ? "translateX(-50%)" : undefined,
            }}
          >
            {t.text}
          </div>
        ))}
      </div>
    </div>
  );
}
