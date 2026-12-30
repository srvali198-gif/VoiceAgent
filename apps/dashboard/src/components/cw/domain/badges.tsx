"use client";

import { Badge, type BadgeTone } from "@/components/cw/ui";
import type { AgentStatus } from "@/lib/query/hooks";

export function PlanBadge({ plan }: { plan?: string | null }) {
  if (plan === "premium") return <Badge tone="premium">Premium</Badge>;
  return <Badge tone="neutral">Standard</Badge>;
}

export function AgentStatusBadge({ status, active = true }: { status: AgentStatus; active?: boolean }) {
  if (status === "archived") return <Badge tone="neutral">Archived</Badge>;
  if (status === "draft") return <Badge tone="warning">Draft</Badge>;
  if (!active) return <Badge tone="neutral">Off</Badge>;
  return (
    <Badge tone="success" dot>
      Live
    </Badge>
  );
}

/** Labels come from the backend's call_outcome classifier (shield-backend/app/services/call_outcome.py). */
const OUTCOME: Record<string, { label: string; tone: BadgeTone }> = {
  interested: { label: "Interested", tone: "success" },
  callback_requested: { label: "Wants a callback", tone: "info" },
  needs_review: { label: "Needs review", tone: "warning" },
  not_interested: { label: "Not interested", tone: "neutral" },
  opted_out: { label: "Opted out", tone: "danger" },
  no_conversation: { label: "Caller silent", tone: "neutral" },
  dropped_early: { label: "Dropped early", tone: "warning" },
  no_answer: { label: "No answer", tone: "neutral" },
  busy: { label: "Busy", tone: "neutral" },
  failed: { label: "Failed", tone: "danger" },
};

export function OutcomeBadge({ outcome, status }: { outcome?: { label: string } | null; status?: string }) {
  if (status === "in_progress" || status === "ringing") {
    return (
      <Badge tone="brand" dot>
        On call
      </Badge>
    );
  }
  if (!outcome?.label) return <span className="text-xs text-cw-subtle">—</span>;
  const o = OUTCOME[outcome.label] ?? { label: outcome.label.replace(/_/g, " "), tone: "neutral" as BadgeTone };
  return <Badge tone={o.tone}>{o.label}</Badge>;
}

export function formatDuration(sec?: number | null) {
  const s = Math.max(0, Math.round(sec || 0));
  const m = Math.floor(s / 60);
  return m ? `${m}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`;
}

export function formatWhen(iso?: string | null) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

export function maskNumber(n?: string | null) {
  if (!n) return "Unknown";
  const digits = n.replace(/\D/g, "");
  return digits.length > 4 ? `••••• ${digits.slice(-4)}` : n;
}
