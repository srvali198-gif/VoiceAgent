"use client";

import {isLiveCall} from "@/lib/liveCall";
import * as React from "react";
import { PhoneCall, Radio } from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import { Badge, Card, CardHeader, DataTable, EmptyState, ErrorState, Skeleton, type Column } from "@/components/cw/ui";
import { OutcomeBadge, formatDuration, formatWhen, maskNumber } from "@/components/cw/domain/badges";
import { CallDetailDrawer } from "@/components/cw/domain/CallDetailDrawer";
import { useCalls } from "@/lib/query/hooks";
import type { CallResponse } from "@/types/backend";

function useNow(ms: number) {
  const [now, setNow] = React.useState(() => Date.now());
  React.useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(t);
  }, [ms]);
  return now;
}

/** Live Calling. Data: GET /calls?status=in_progress every 5 s, and the latest calls every 15 s. Inbound only. */
export default function LiveCallingScreen() {
  const live = useCalls({ page: 1, pageSize: 50, status: "in_progress", direction: "all" }, { refetchMs: 5_000 });
  const latest = useCalls({ page: 1, pageSize: 10, direction: "all" }, { refetchMs: 15_000 });
  const [open, setOpen] = React.useState<string | null>(null);
  const now = useNow(1000);
  const onCall = (live.data?.items ?? []).filter((c) => isLiveCall(c, now));

  const columns: Column<CallResponse>[] = [
    { key: "when", header: "When", cell: (c) => <span className="text-cw-muted">{formatWhen(c.ended_at || c.end_time || c.started_at)}</span> },
    { key: "caller", header: "Caller", cell: (c) => maskNumber(c.caller_number) },
    {key:"direction", header:"Type",cell:c=>c.direction},
    { key: "agent", header: "Agent", cell: (c) => c.agent_name ?? "—" },
    { key: "len", header: "Length", cell: (c) => formatDuration(c.duration_seconds) },
    { key: "out", header: "Outcome", cell: (c) => c.status==="in_progress" ? "Status unconfirmed" : <OutcomeBadge outcome={c.outcome} status={c.status} /> },
  ];

  return (
    <div>
      <PageHeader
        title="Live calling"
        actions={<><a className="rounded-full bg-white border px-4 py-2 text-xs" href="/dashboard/phone-numbers">Test your agent</a><a className="rounded-full bg-slate-800 text-white px-4 py-2 text-xs" href="/dashboard/campaigns">New calling list</a></>}
        helper="Calls happening right now. Click one to follow the transcript as it is said."
        badge={
          live.data ? (
            <Badge tone={onCall.length ? "brand" : "neutral"} dot>
              {onCall.length} on call
            </Badge>
          ) : undefined
        }
      />

      <Card className="mb-6">
        <CardHeader icon={Radio} title="On call now" helper="Refreshes every 5 seconds." />
        {live.isLoading ? (
          <div className="grid gap-3 p-4 pt-0 sm:grid-cols-2 lg:grid-cols-3">
            <Skeleton className="h-20 w-full" />
            <Skeleton className="h-20 w-full" />
          </div>
        ) : live.isError ? (
          <ErrorState title="Couldn't check live calls" error={live.error} onRetry={() => live.refetch()} />
        ) : onCall.length === 0 ? (
          <EmptyState icon={PhoneCall} title="No one is on a call right now" helper="When a caller rings your number, the call appears here within a few seconds, with a running timer." />
        ) : (
          <div className="grid gap-3 p-4 pt-0 sm:grid-cols-2 lg:grid-cols-3">
            {onCall.map((c) => {
              const start = new Date(c.answered_at || c.started_at || c.start_time || now).getTime();
              return (
                <button
                  key={c.id}
                  onClick={() => setOpen(c.id)}
                  className="rounded-cw-lg border border-cw-border bg-cw-surface p-4 text-left hover:shadow-cw-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]"
                >
                  <div className="flex items-center gap-2">
                    <span className="h-2 w-2 animate-pulse rounded-full bg-cw-success" aria-hidden />
                    <span className="text-sm font-medium">{maskNumber(c.caller_number)}</span>
                    <span className="ml-auto tabular-nums text-sm text-cw-muted">{formatDuration((now - start) / 1000)}</span>
                  </div>
                  <p className="mt-1 text-xs text-cw-muted">{c.agent_name ?? "Agent"} is talking</p>
                </button>
              );
            })}
          </div>
        )}
      </Card>

      <Card>
        <CardHeader icon={PhoneCall} title="Just finished" helper="The last 10 calls." />
        {latest.isError ? (
          <ErrorState title="Couldn't load calls" error={latest.error} onRetry={() => latest.refetch()} />
        ) : (
          <DataTable
            columns={columns}
            rows={(latest.data?.items ?? []).filter((c) => !isLiveCall(c,now))}
            rowKey={(c) => c.id}
            loading={latest.isLoading}
            onRowClick={(c) => setOpen(c.id)}
            empty={<EmptyState icon={PhoneCall} title="No calls yet" helper="Finished calls show up here, newest first." />}
          />
        )}
      </Card>

      <CallDetailDrawer callId={open} onClose={() => setOpen(null)} />
    </div>
  );
}
