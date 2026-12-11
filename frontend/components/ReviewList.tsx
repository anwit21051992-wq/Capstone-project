"use client";
import { useState } from "react";
import { Loader2 } from "./icons";
import { ClientError, send } from "@/lib/client";
import { fmtDate } from "@/lib/format";
import type { ReviewRef } from "@/lib/types";

const PAGE = 50;

/** The count is a link: it opens the (redacted) reviews behind it, by id. Fetched only when opened. */
export function ReviewList({ ids, countLabel }: { ids: string[]; countLabel: string }) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<ReviewRef[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function toggle() {
    const next = !open;
    setOpen(next);
    if (next && rows === null) {
      setBusy(true);
      try {
        const res = await send<{ items: ReviewRef[] }>("GET", `reviews?ids=${encodeURIComponent(ids.slice(0, PAGE).join(","))}`);
        setRows(res.items);
      } catch (e) {
        setError(e instanceof ClientError ? "The reviews could not be loaded." : "Something went wrong.");
      }
      setBusy(false);
    }
  }

  return (
    <div>
      <button type="button" onClick={toggle} aria-expanded={open} className="font-label text-label-lg tabular-nums text-light-primary underline-offset-2 hover:underline">
        {countLabel}
      </button>
      {open && (
        <div className="mt-gutter-sm rounded border border-light-outline-variant bg-light-background p-gutter-sm">
          {busy && <Loader2 size={16} className="animate-spin" aria-label="Loading" />}
          {error && <p role="alert" className="text-light-on-error-container">{error}</p>}
          {rows && (
            <>
              <ul className="flex flex-col gap-gutter-sm">
                {rows.map((r) => (
                  <li key={r.review_id} id={`review-${r.review_id}`} className="text-body-md">
                    <span className="font-mono text-mono-sm text-light-on-surface-variant">{r.review_id.slice(0, 8)}</span>{" "}
                    <span className="font-label tabular-nums">{r.rating}/5</span>{" "}
                    <span className="text-label-md text-light-on-surface-variant">{fmtDate(r.review_date)}</span>
                    <p>{r.text}</p>
                  </li>
                ))}
              </ul>
              {ids.length > PAGE && <p className="mt-gutter-sm text-label-md text-light-on-surface-variant">Showing {PAGE} of {ids.length} reviews.</p>}
            </>
          )}
        </div>
      )}
    </div>
  );
}
