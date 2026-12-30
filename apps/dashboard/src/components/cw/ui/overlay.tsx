"use client";

import * as React from "react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { X, CheckCircle2, AlertTriangle, Info } from "lucide-react";
import { create } from "zustand";
import { cn } from "@/lib/utils";

/* ── Dialog + Drawer (same Radix primitive, two layouts) ───────────── */

function Shell({
  open,
  onOpenChange,
  title,
  helper,
  children,
  footer,
  variant,
  wide = false,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  title: string;
  helper?: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
  variant: "dialog" | "drawer";
  wide?: boolean;
}) {
  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-40 bg-cw-overlay" />
        <DialogPrimitive.Content
          className={cn(
            "cw-root fixed z-50 flex flex-col border-cw-border bg-cw-surface text-cw-text shadow-cw-lg focus:outline-none",
            variant === "dialog"
              ? `left-1/2 top-1/2 max-h-[85vh] ${wide ? "w-[min(760px,calc(100vw-32px))]" : "w-[min(560px,calc(100vw-32px))]"} -translate-x-1/2 -translate-y-1/2 rounded-cw-lg border`
              : "inset-y-0 right-0 w-[min(520px,100vw)] border-l"
          )}
        >
          <div className="flex items-start gap-3 border-b border-cw-border p-4">
            <div className="min-w-0 flex-1">
              <DialogPrimitive.Title className="text-base font-semibold">{title}</DialogPrimitive.Title>
              {helper ? (
                <DialogPrimitive.Description className="mt-0.5 text-xs text-cw-muted">{helper}</DialogPrimitive.Description>
              ) : (
                <DialogPrimitive.Description className="sr-only">{title}</DialogPrimitive.Description>
              )}
            </div>
            <DialogPrimitive.Close
              aria-label="Close"
              className="rounded-cw-sm p-1 text-cw-muted hover:bg-cw-surface-2 hover:text-cw-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]"
            >
              <X className="h-4 w-4" />
            </DialogPrimitive.Close>
          </div>
          <div className="flex-1 overflow-y-auto p-4">{children}</div>
          {footer && <div className="flex justify-end gap-2 border-t border-cw-border p-3">{footer}</div>}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

export function Dialog(props: Omit<React.ComponentProps<typeof Shell>, "variant">) {
  return <Shell {...props} variant="dialog" />;
}

export function Drawer(props: Omit<React.ComponentProps<typeof Shell>, "variant">) {
  return <Shell {...props} variant="drawer" />;
}

/* ── Toast (Zustand UI store) ──────────────────────────────────────── */

type ToastTone = "success" | "error" | "info";
interface ToastItem {
  id: number;
  tone: ToastTone;
  message: string;
}
interface ToastStore {
  toasts: ToastItem[];
  push: (tone: ToastTone, message: string) => void;
  dismiss: (id: number) => void;
}

let nextId = 1;
export const useToastStore = create<ToastStore>((set) => ({
  toasts: [],
  push: (tone, message) => {
    const id = nextId++;
    set((s) => ({ toasts: [...s.toasts, { id, tone, message }] }));
    setTimeout(() => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })), 5000);
  },
  dismiss: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
}));

export const toast = {
  success: (m: string) => useToastStore.getState().push("success", m),
  error: (m: string) => useToastStore.getState().push("error", m),
  info: (m: string) => useToastStore.getState().push("info", m),
};

const toastIcon = { success: CheckCircle2, error: AlertTriangle, info: Info };
const toastTone = { success: "text-cw-success", error: "text-cw-danger", info: "text-cw-info" };

export function Toaster() {
  const { toasts, dismiss } = useToastStore();
  return (
    <div aria-live="polite" className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[min(380px,calc(100vw-32px))] flex-col gap-2">
      {toasts.map((t) => {
        const Icon = toastIcon[t.tone];
        return (
          <div
            key={t.id}
            role={t.tone === "error" ? "alert" : "status"}
            className="cw-root pointer-events-auto flex items-start gap-2 rounded-cw border border-cw-border bg-cw-surface p-3 text-sm shadow-cw-lg"
          >
            <Icon className={cn("mt-0.5 h-4 w-4 shrink-0", toastTone[t.tone])} aria-hidden />
            <p className="flex-1 text-cw-text">{t.message}</p>
            <button aria-label="Dismiss" onClick={() => dismiss(t.id)} className="text-cw-subtle hover:text-cw-text">
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
