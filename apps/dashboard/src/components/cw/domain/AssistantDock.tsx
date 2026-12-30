"use client";

import * as React from "react";
import Link from "next/link";
import { Compass, History, Sparkles, Wallet, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/cw/ui";
import { readTourProgress, startTour, TOUR_PROGRESS_EVENT, TOUR_STEPS } from "./Tour";

/**
 * Bottom-right dock: tour progress ("2/5", resumes the tour) and a help button.
 * The AI assistant itself is not built yet, so the panel says "coming soon" and offers
 * quick links instead of pretending to answer.
 */
export function AssistantDock() {
  const [open, setOpen] = React.useState(false);
  const [progress, setProgress] = React.useState<{ done: boolean; step: number }>({ done: true, step: 0 });

  React.useEffect(() => {
    const sync = () => setProgress(readTourProgress());
    const t = window.setTimeout(sync, 0);
    window.addEventListener(TOUR_PROGRESS_EVENT, sync);
    return () => {
      window.clearTimeout(t);
      window.removeEventListener(TOUR_PROGRESS_EVENT, sync);
    };
  }, []);

  return (
    <div className="fixed bottom-4 right-4 z-40 flex flex-col items-end gap-2">
      {open && (
        <div role="dialog" aria-label="Help" className="cw-root w-72 rounded-cw-lg border border-cw-border bg-cw-surface p-4 text-cw-text shadow-cw-lg">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-cw-brand" aria-hidden />
            <p className="flex-1 text-sm font-semibold">Need a hand?</p>
            <button onClick={() => setOpen(false)} aria-label="Close help" className="rounded-cw-sm p-1 text-cw-muted hover:bg-cw-surface-2">
              <X className="h-4 w-4" />
            </button>
          </div>
          <div className="mt-2 flex items-center gap-2 rounded-cw bg-cw-surface-2 px-3 py-2 text-xs text-cw-muted">
            <span className="flex-1">Ask Callwise, our AI helper</span>
            <Badge>Coming soon</Badge>
          </div>
          <ul className="mt-3 space-y-1 text-sm">
            <li>
              <button
                className="flex w-full items-center gap-2 rounded-cw-sm px-2 py-1.5 text-left hover:bg-cw-surface-2"
                onClick={() => {
                  setOpen(false);
                  startTour();
                }}
              >
                <Compass className="h-4 w-4 text-cw-muted" aria-hidden /> Take the tour
              </button>
            </li>
            <li>
              <Link href="/dashboard/call-history" onClick={() => setOpen(false)} className="flex items-center gap-2 rounded-cw-sm px-2 py-1.5 hover:bg-cw-surface-2">
                <History className="h-4 w-4 text-cw-muted" aria-hidden /> See my calls
              </Link>
            </li>
            <li>
              <Link href="/dashboard/billing" onClick={() => setOpen(false)} className="flex items-center gap-2 rounded-cw-sm px-2 py-1.5 hover:bg-cw-surface-2">
                <Wallet className="h-4 w-4 text-cw-muted" aria-hidden /> Credits and usage
              </Link>
            </li>
          </ul>
        </div>
      )}
      <button
        onClick={() => setOpen((o) => !o)}
        aria-label="Help"
        aria-expanded={open}
        className="flex h-11 w-11 items-center justify-center rounded-full bg-cw-brand text-white shadow-cw-lg hover:bg-cw-brand-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]"
      >
        <Sparkles className="h-5 w-5" aria-hidden />
      </button>
      {!progress.done && (
        <button
          onClick={() => startTour(true)}
          aria-label={`Resume tour, step ${progress.step + 1} of ${TOUR_STEPS.length}`}
          className={cn(
            "flex h-11 w-11 items-center justify-center rounded-full border border-cw-border bg-cw-surface text-xs font-semibold tabular-nums text-cw-text shadow-cw-lg"
          )}
        >
          {progress.step + 1}/{TOUR_STEPS.length}
        </button>
      )}
    </div>
  );
}
