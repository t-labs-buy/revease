"use client";

/** The account avatar (top bar on small screens, sidebar foot from md up).
 *  Click it for who you're signed in as, a link to Account, and Sign out.
 *  `placement="side"` opens the menu to the right of the trigger, upward, for
 *  the bottom of the sidebar; `showName` puts the name beside the avatar. */

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useAuth } from "@/contexts/AuthContext";

/** Initials for the avatar — from the name, else the email local part. */
function initials(name: string, email: string): string {
  const source = name.trim() || email.split("@")[0] || "?";
  const parts = source.split(/[\s._-]+/).filter(Boolean);
  return (parts.length > 1 ? parts[0][0] + parts[1][0] : source.slice(0, 2)).toUpperCase();
}

export function UserMenu({
  placement = "below",
  showName = false,
}: { placement?: "below" | "side"; showName?: boolean } = {}) {
  const { user, isAdmin, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  // Close on an outside click or Escape — the usual expectations for a menu.
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  if (!user) return null;

  return (
    <div ref={rootRef} className="relative">
      {placement === "side" ? (
        <button
          onClick={() => setOpen((v) => !v)}
          aria-haspopup="menu"
          aria-expanded={open}
          title={user.email}
          className={`flex w-full items-center gap-2.5 rounded-lg text-left transition-colors hover:bg-white/[0.07] ${showName ? "px-2 py-1.5" : "justify-center py-1.5"}`}
        >
          <span className="flex h-8 w-8 flex-none items-center justify-center rounded-full bg-gradient-to-br from-[#1E8F8E] to-[#2ba5a4] text-xs font-semibold text-white ring-1 ring-white/20">
            {initials(user.name, user.email)}
          </span>
          {showName && (
            <span className="min-w-0">
              <span className="block truncate text-[13px] font-medium leading-tight text-white">
                {user.name || user.email.split("@")[0]}
              </span>
              <span className="block truncate text-[11px] leading-tight text-white/45">{user.email}</span>
            </span>
          )}
        </button>
      ) : (
        <button
          onClick={() => setOpen((v) => !v)}
          aria-haspopup="menu"
          aria-expanded={open}
          title={user.email}
          className="flex h-10 w-10 items-center justify-center rounded-full bg-gradient-to-br from-[#1E8F8E] to-[#16283C] text-sm font-semibold text-white transition-transform hover:scale-105"
        >
          {initials(user.name, user.email)}
        </button>
      )}

      {open && (
        <div
          role="menu"
          className={`absolute z-50 w-60 overflow-hidden ${placement === "side" ? "bottom-0 left-full ml-3" : "right-0 top-full mt-2"} rounded-2xl border border-[var(--border)] bg-[var(--card)] shadow-2xl shadow-black/20`}
        >
          <div className="flex items-center gap-2.5 border-b border-[var(--border)] px-3.5 py-3">
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-[#1E8F8E] to-[#16283C] text-xs font-semibold text-white">
              {initials(user.name, user.email)}
            </span>
            <span className="min-w-0">
              <span className="block truncate text-[13px] font-semibold leading-tight text-[var(--text)]">
                {user.name || user.email.split("@")[0]}
              </span>
              <span className="block truncate text-[11px] leading-tight text-[var(--text-3)]">
                {user.email}
              </span>
              {isAdmin && (
                <span className="mt-0.5 inline-block rounded-md bg-[#1E8F8E]/15 px-1.5 py-px text-[10px] font-semibold uppercase tracking-wide text-[var(--brand-2)]">
                  Admin
                </span>
              )}
            </span>
          </div>

          <div className="p-1.5">
            <Link
              href="/account"
              role="menuitem"
              onClick={() => setOpen(false)}
              className="block rounded-xl px-3 py-2 text-[13px] text-[var(--text-2)] transition-colors hover:bg-[var(--hover)] hover:text-[var(--text)]"
            >
              Account settings
            </Link>
            {isAdmin && (
              <Link
                href="/admin/users"
                role="menuitem"
                onClick={() => setOpen(false)}
                className="block rounded-xl px-3 py-2 text-[13px] text-[var(--text-2)] transition-colors hover:bg-[var(--hover)] hover:text-[var(--text)]"
              >
                Manage users
              </Link>
            )}
            <button
              role="menuitem"
              onClick={() => {
                setOpen(false);
                logout();
              }}
              className="block w-full rounded-xl px-3 py-2 text-left text-[13px] text-red-500 transition-colors hover:bg-red-500/10"
            >
              Sign out
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
