"use client";

import { useEffect, useRef, useState } from "react";

/** A title that turns into an input on click (or its ✎ button): Enter / blur
 *  saves, Escape cancels. Safe inside a <Link> card — its clicks never navigate.
 *  `onSave` gets the trimmed new name and rejects to put the old one back. */
export function EditableTitle({
  value,
  onSave,
  className = "",
  inputClassName = "",
  clickToEdit = true,
  label = "Rename",
}: {
  value: string;
  onSave: (name: string) => Promise<unknown>;
  className?: string;
  inputClassName?: string;
  clickToEdit?: boolean; // false: only the ✎ button starts editing (e.g. on a card)
  label?: string;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const [shown, setShown] = useState(value);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => setShown(value), [value]);
  useEffect(() => {
    if (editing) inputRef.current?.select();
  }, [editing]);

  const start = (e?: React.MouseEvent) => {
    e?.preventDefault();
    e?.stopPropagation();
    setDraft(shown);
    setEditing(true);
  };

  const commit = async () => {
    const name = draft.trim().replace(/\s+/g, " ");
    setEditing(false);
    if (!name || name === shown) return;
    const prev = shown;
    setShown(name); // optimistic
    setBusy(true);
    try {
      await onSave(name);
    } catch {
      setShown(prev);
    } finally {
      setBusy(false);
    }
  };

  if (editing) {
    return (
      <input
        ref={inputRef}
        value={draft}
        maxLength={200}
        aria-label={label}
        onChange={(e) => setDraft(e.target.value)}
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
        }}
        onKeyDown={(e) => {
          e.stopPropagation();
          if (e.key === "Enter") void commit();
          if (e.key === "Escape") setEditing(false);
        }}
        onBlur={() => void commit()}
        className={`w-full min-w-0 rounded-md border border-[var(--border)] bg-[var(--card)] px-1.5 outline-none focus:ring-2 focus:ring-[#1E8F8E] ${className} ${inputClassName}`}
      />
    );
  }

  return (
    <span className={`group/title inline-flex min-w-0 max-w-full items-center gap-1.5 ${busy ? "opacity-60" : ""}`}>
      <span
        className={`truncate ${clickToEdit ? "cursor-text" : ""} ${className}`}
        onClick={clickToEdit ? start : undefined}
        title={clickToEdit ? "Click to rename" : shown}
      >
        {shown}
      </span>
      <button
        type="button"
        onClick={start}
        title={label}
        aria-label={label}
        className="shrink-0 rounded-md px-1 text-sm text-[var(--text-3)] opacity-60 hover:bg-[var(--hover)] hover:text-[var(--text)] group-hover/title:opacity-100"
      >
        ✎
      </button>
    </span>
  );
}
