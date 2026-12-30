"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { BookOpen, Bot, Check, ChevronLeft, ChevronRight, PhoneCall, PhoneIncoming, Volume2, X } from "lucide-react";
import { Button } from "@/components/cw/ui";

/** Same event and storage key as PR 33's tour, so either version can start it. */
export const TOUR_EVENT = "callwise:start-tour";
const DONE_KEY = "callwise_tour_completed";

const STEP_KEY = "callwise_tour_step";
export const TOUR_PROGRESS_EVENT = "callwise:tour-progress";

/** Start (or resume) the tour. resume=true opens at the last step seen. */
export const startTour = (resume = false) => window.dispatchEvent(new CustomEvent(TOUR_EVENT, { detail: { resume } }));

export function readTourProgress(): { done: boolean; step: number } {
  try {
    return { done: !!localStorage.getItem(DONE_KEY), step: Number(localStorage.getItem(STEP_KEY) || 0) };
  } catch {
    return { done: true, step: 0 };
  }
}

export const TOUR_STEPS = [
  { icon: Bot, title: "Hire your first agent", body: "On Overview, write what the agent should do or pick a template, then press Continue.", href: "/dashboard", cta: "Go to Overview" },
  { icon: BookOpen, title: "Add what it knows", body: "Give it your real facts: fees, timings, address. You can upload a PDF too. It only answers from these.", href: "/dashboard/agents", cta: "Open AI Agents" },
  { icon: Volume2, title: "Pick a voice", body: "Play a few voices and choose one that suits your callers. You can change it later from the agent's page.", href: "/dashboard/agents", cta: "Open AI Agents" },
  { icon: PhoneCall, title: "Connect a number", body: "Phone Numbers shows each number callers dial and which agent answers it.", href: "/dashboard/numbers", cta: "Open Phone Numbers" },
  { icon: PhoneIncoming, title: "Make a test call", body: "Call the number from your phone and ask a question. The call, recording and transcript then show up in Call History.", href: "/dashboard/call-history", cta: "Open Call History" },
];

export function Tour() {
  const router = useRouter();
  const [open, setOpen] = React.useState(false);
  const [i, setI] = React.useState(0);

  React.useEffect(() => {
    const start = (e: Event) => {
      const resume = (e as CustomEvent<{ resume?: boolean }>).detail?.resume;
      setI(resume ? Math.min(readTourProgress().step, TOUR_STEPS.length - 1) : 0);
      setOpen(true);
    };
    window.addEventListener(TOUR_EVENT, start);
    // First visit: open once the page has painted.
    const t = window.setTimeout(() => {
      try {
        if (!localStorage.getItem(DONE_KEY)) setOpen(true);
      } catch {}
    }, 600);
    return () => {
      window.clearTimeout(t);
      window.removeEventListener(TOUR_EVENT, start);
    };
  }, []);

  const go = (n: number) => {
    setI(n);
    try {
      localStorage.setItem(STEP_KEY, String(n));
    } catch {}
    window.dispatchEvent(new Event(TOUR_PROGRESS_EVENT));
  };
  const finish = () => {
    setOpen(false);
    try {
      localStorage.setItem(DONE_KEY, "1");
    } catch {}
    window.dispatchEvent(new Event(TOUR_PROGRESS_EVENT));
  };

  if (!open) return null;
  const step = TOUR_STEPS[i];
  const Icon = step.icon;
  const last = i === TOUR_STEPS.length - 1;

  return (
    <div
      role="dialog"
      aria-label={`Tour, step ${i + 1} of ${TOUR_STEPS.length}`}
      className="cw-root fixed bottom-20 right-4 z-50 w-[min(360px,calc(100vw-32px))] rounded-cw-lg border border-cw-border bg-cw-surface p-4 text-cw-text shadow-cw-lg"
    >
      <div className="flex items-start gap-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-cw bg-cw-brand-soft text-cw-brand">
          <Icon className="h-4 w-4" aria-hidden />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-xs text-cw-muted">
            Step {i + 1} of {TOUR_STEPS.length}
          </p>
          <p className="text-sm font-semibold">{step.title}</p>
        </div>
        <button onClick={finish} aria-label="Close tour" className="rounded-cw-sm p-1 text-cw-muted hover:bg-cw-surface-2">
          <X className="h-4 w-4" />
        </button>
      </div>
      <p className="mt-2 text-sm text-cw-muted">{step.body}</p>
      <div className="mt-3 flex items-center gap-2">
        <Button variant="link" size="sm" onClick={() => router.push(step.href)}>
          {step.cta}
        </Button>
        <div className="ml-auto flex gap-1">
          <Button variant="ghost" size="icon" aria-label="Previous step" disabled={i === 0} onClick={() => go(i - 1)}>
            <ChevronLeft />
          </Button>
          {last ? (
            <Button size="sm" onClick={finish}>
              <Check aria-hidden /> Done
            </Button>
          ) : (
            <Button size="sm" onClick={() => go(i + 1)}>
              Next <ChevronRight aria-hidden />
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
