"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

export type MenuItem =
  | { label: string; hint?: string; icon?: ReactNode; onClick: () => void; disabled?: boolean; danger?: boolean }
  | "divider";

/** A small dropdown: the trigger toggles it, a click outside or Escape closes it,
 *  and picking an item closes it before running the item. The list is placed
 *  `fixed` from the trigger's box, so a scrolling toolbar can't clip it. */
export function Menu({
  trigger,
  items,
  align = "left",
  title,
  className = "",
  disabled,
}: {
  trigger: ReactNode;
  items: MenuItem[];
  align?: "left" | "right";
  title?: string;
  className?: string;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ top: number; left?: number; right?: number }>({ top: 0 });
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    // a fixed list would float away from its trigger (scrolling the list itself is fine)
    const close = (e: Event) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", close);
    document.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", close);
      document.removeEventListener("scroll", close, true);
    };
  }, [open]);

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        title={title}
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={disabled}
        onClick={(e) => {
          e.stopPropagation();
          const r = e.currentTarget.getBoundingClientRect();
          setPos(
            align === "right"
              ? { top: r.bottom + 4, right: window.innerWidth - r.right }
              : { top: r.bottom + 4, left: r.left },
          );
          setOpen((o) => !o);
        }}
        className={className}
      >
        {trigger}
      </button>
      {open && (
        <div
          role="menu"
          style={pos}
          className="fixed z-50 max-h-[70vh] min-w-[220px] overflow-y-auto rounded-xl border border-[var(--border)] bg-[var(--card)] p-1 shadow-xl"
        >
          {items.map((it, i) =>
            it === "divider" ? (
              <div key={i} className="my-1 h-px bg-[var(--border)]" />
            ) : (
              <button
                key={i}
                type="button"
                role="menuitem"
                disabled={it.disabled}
                onClick={(e) => {
                  e.stopPropagation();
                  setOpen(false);
                  it.onClick();
                }}
                className={`flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm disabled:cursor-not-allowed disabled:opacity-40 ${it.danger ? "text-red-500 hover:bg-red-500/10" : "text-[var(--text)] hover:bg-[var(--hover)]"}`}
              >
                {it.icon && <span className="mt-px w-4 shrink-0 text-center text-[var(--text-2)]">{it.icon}</span>}
                <span className="min-w-0">
                  <span className="block">{it.label}</span>
                  {it.hint && <span className="block text-[11px] text-[var(--text-3)]">{it.hint}</span>}
                </span>
              </button>
            ),
          )}
        </div>
      )}
    </div>
  );
}
