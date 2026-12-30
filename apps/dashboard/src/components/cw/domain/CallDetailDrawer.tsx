"use client";

import * as React from "react";
import { Bot, Download, FileText, ListChecks, PhoneForwarded, User } from "lucide-react";
import { cn } from "@/lib/utils";
import { callsApi } from "@/lib/api/callsApi";
import { useCall, useOrgId } from "@/lib/query/hooks";
import { Badge, Card, CardBody, CardHeader, Drawer, EmptyState, ErrorState, Skeleton, Tabs } from "@/components/cw/ui";
import { OutcomeBadge, formatDuration, formatWhen, maskNumber } from "./badges";
import type { CallDetailResponse, CallTranscriptResponse } from "@/types/backend";

const LANG: Record<string, string> = { "en-IN": "English", "hi-IN": "Hindi", "te-IN": "Telugu" };

/**
 * One call: outcome, recording, key points and the turn-by-turn transcript.
 * Data: GET /calls/{id} (useCall). Opening it also lets the backend fill a missing recording link
 * from Exotel; audio plays through the /api/backend proxy stream.
 */
export function CallDetailDrawer({ callId, onClose }: { callId: string | null; onClose: () => void }) {
  const orgId = useOrgId();
  const q = useCall(callId ?? undefined);
  const [tab, setTab] = React.useState("points");
  const c = q.data as (CallDetailResponse & { agent_spoken_name?: string | null }) | undefined;
  const agentLabel = c?.agent_spoken_name || c?.agent_name || "Agent";
  const outcome = c?.outcome ?? ((c?.metadata as Record<string, unknown> | undefined)?.outcome as { label: string; reason?: string } | undefined);

  return (
    <Drawer
      open={!!callId}
      onOpenChange={(o) => !o && onClose()}
      title={c ? `Call from ${maskNumber(c.caller_number)}` : "Call"}
      helper={c ? `${formatWhen(c.started_at || c.start_time)} · ${formatDuration(c.duration_seconds)} · ${c.agent_name ?? "No agent"}` : undefined}
    >
      {q.isLoading ? (
        <div className="space-y-3">
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-40 w-full" />
        </div>
      ) : q.isError ? (
        <ErrorState title="Couldn't load this call" error={q.error} onRetry={() => q.refetch()} />
      ) : c ? (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <OutcomeBadge outcome={outcome} status={c.status} />
            {c.language_detected && <Badge>{LANG[c.language_detected] ?? c.language_detected}</Badge>}
            {c.transferred_to_human && (
              <Badge tone="info">
                <PhoneForwarded className="h-3 w-3" aria-hidden /> Passed to a person
              </Badge>
            )}
          </div>
          {outcome?.reason && <p className="text-xs text-cw-muted">{outcome.reason}</p>}

          <Card>
            <CardHeader icon={FileText} title="Recording" helper="What the caller and agent said, as heard on the call." />
            <CardBody className="pt-0">
              {c.recording_url && orgId ? (
                <div className="flex items-center gap-2">
                  <audio controls preload="none" src={callsApi.getRecordingStreamUrl(orgId, c.id)} className="h-9 flex-1" />
                  <a
                    href={callsApi.getRecordingStreamUrl(orgId, c.id)}
                    download
                    aria-label="Download recording"
                    className="rounded-cw-sm p-2 text-cw-muted hover:bg-cw-surface-2"
                  >
                    <Download className="h-4 w-4" />
                  </a>
                </div>
              ) : (
                <p className="text-xs text-cw-muted">
                  {c.duration_seconds ? "The recording isn't ready yet. Exotel usually has it a minute after the call ends." : "No recording: the call didn't connect."}
                </p>
              )}
            </CardBody>
          </Card>

          <Tabs
            value={tab}
            onValueChange={setTab}
            tabs={[
              { value: "points", label: "Key points" },
              { value: "transcript", label: "Transcript", count: c.transcripts?.length ?? 0 },
            ]}
          />

          {tab === "points" ? (
            c.summary && (c.summary.summary || c.summary.key_topics?.length || c.summary.action_items?.length) ? (
              <div className="space-y-3 text-sm">
                {(c.summary.summary_text || c.summary.summary) && <p className="text-cw-text">{c.summary.summary_text || c.summary.summary}</p>}
                {c.summary.key_topics?.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {c.summary.key_topics.map((t) => (
                      <Badge key={t}>{t}</Badge>
                    ))}
                  </div>
                )}
                {c.summary.action_items?.length > 0 && (
                  <ul className="space-y-1">
                    {c.summary.action_items.map((a) => (
                      <li key={a} className="flex gap-2">
                        <ListChecks className="mt-0.5 h-4 w-4 shrink-0 text-cw-brand" aria-hidden />
                        {a}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            ) : (
              <EmptyState icon={ListChecks} title="No key points for this call" helper="Key points appear when the call had a real conversation. Open the transcript to read it." className="py-6" />
            )
          ) : (c.transcripts ?? []).length === 0 ? (
            <EmptyState icon={FileText} title="No transcript" helper="Nothing was said on this call, or it is still being saved." className="py-6" />
          ) : (
            <ol className="space-y-2" aria-label="Transcript">
              {[...c.transcripts].sort((a, b) => a.turn_index - b.turn_index).map((t) => (
                <Turn key={t.id} t={t} agentLabel={agentLabel} />
              ))}
            </ol>
          )}
        </div>
      ) : null}
    </Drawer>
  );
}

function Turn({ t, agentLabel }: { t: CallTranscriptResponse; agentLabel: string }) {
  const agent = t.speaker === "agent" || t.speaker === "assistant";
  return (
    <li className={cn("flex gap-2", agent ? "" : "flex-row-reverse")}>
      <span className={cn("mt-1 flex h-6 w-6 shrink-0 items-center justify-center rounded-full", agent ? "bg-cw-brand-soft text-cw-brand" : "bg-cw-surface-2 text-cw-muted")}>
        {agent ? <Bot className="h-3.5 w-3.5" aria-hidden /> : <User className="h-3.5 w-3.5" aria-hidden />}
      </span>
      <div className={cn("max-w-[80%] rounded-cw px-3 py-2 text-sm", agent ? "bg-cw-brand-soft text-cw-text" : "bg-cw-surface-2 text-cw-text")}>
        <p className="mb-0.5 text-[11px] text-cw-muted">
          {agent ? agentLabel : "Caller"}
          {t.language && ` · ${LANG[t.language] ?? t.language}`}
          {agent && typeof t.latency_ms === "number" && ` · replied in ${(t.latency_ms / 1000).toFixed(1)} s`}
        </p>
        <p lang={t.language?.slice(0, 2)}>{t.message}</p>
      </div>
    </li>
  );
}
