"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { History, PhoneIncoming, Search } from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import { Button, Card, DataTable, EmptyState, ErrorState, Input, Pagination, Select, type Column } from "@/components/cw/ui";
import { OutcomeBadge, formatDuration, formatWhen, maskNumber } from "@/components/cw/domain/badges";
import { CallDetailDrawer } from "@/components/cw/domain/CallDetailDrawer";
import { useAgents, useCalls } from "@/lib/query/hooks";
import type { CallResponse } from "@/types/backend";

const PAGE_SIZE = 20;
const STATUS = [
  { value: "all", label: "Any status" },
  { value: "completed", label: "Completed" },
  { value: "in_progress", label: "On call now" },
  { value: "no_answer", label: "No answer" },
  { value: "failed", label: "Failed" },
];

/** Call History & Transcripts. Data: GET /calls (useCalls, server paging + status/agent filters), GET /calls/{id}. */
export default function CallHistoryScreen() {
  const router = useRouter();
  const params = useSearchParams();
  const [page, setPage] = React.useState(1);
  const [status, setStatus] = React.useState("all");
  const [agentId, setAgentId] = React.useState("all");
  const [search, setSearch] = React.useState(params?.get("search") ?? "");
  const openId = params?.get("id") ?? null;

  const agents = useAgents();
  const calls = useCalls({ page, pageSize: PAGE_SIZE, status, agentId, direction: "inbound" }, { refetchMs: 30_000 });
  const agentName = new Map((agents.data ?? []).map((a) => [a.id, a.name]));

  // Search narrows the page you're on (the calls endpoint has no text search).
  const digits = search.replace(/\D/g, "");
  const rows = (calls.data?.items ?? []).filter((c) => !digits || (c.caller_number ?? "").replace(/\D/g, "").includes(digits));

  const setOpen = (id: string | null) => {
    const q = new URLSearchParams(params?.toString());
    if (id) q.set("id", id);
    else q.delete("id");
    router.replace(`/dashboard/call-history${q.toString() ? `?${q}` : ""}`, { scroll: false });
  };

  const columns: Column<CallResponse>[] = [
    { key: "when", header: "When", cell: (c) => <span className="text-cw-muted">{formatWhen(c.started_at || c.start_time)}</span> },
    { key: "caller", header: "Caller", cell: (c) => <span className="tabular-nums">{maskNumber(c.caller_number)}</span> },
    { key: "agent", header: "Agent", cell: (c) => c.agent_name || (c.agent_id && agentName.get(c.agent_id)) || <span className="text-cw-subtle">—</span> },
    { key: "len", header: "Length", cell: (c) => <span className="tabular-nums">{formatDuration(c.duration_seconds)}</span> },
    { key: "out", header: "Outcome", cell: (c) => <OutcomeBadge outcome={c.outcome} status={c.status} /> },
  ];

  const filtered = status !== "all" || agentId !== "all" || !!digits;

  return (
    <div>
      <PageHeader title="Call History" helper="Every call your agents took, with the recording, key points and what was said. Click a call to open it." />

      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-cw-border p-3">
          <div className="relative w-full max-w-xs">
            <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-cw-subtle" aria-hidden />
            <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Find a caller's number" aria-label="Find a caller's number" className="pl-9" />
          </div>
          <div className="w-40">
            <Select value={status} onValueChange={(v) => (setStatus(v), setPage(1))} options={STATUS} ariaLabel="Status" />
          </div>
          <div className="w-52">
            <Select
              value={agentId}
              onValueChange={(v) => (setAgentId(v), setPage(1))}
              options={[{ value: "all", label: "Any agent" }, ...(agents.data ?? []).map((a) => ({ value: a.id, label: a.name }))]}
              ariaLabel="Agent"
            />
          </div>
          {calls.data && <span className="ml-auto text-xs text-cw-muted">{(calls.data.total ?? 0).toLocaleString("en-IN")} calls</span>}
        </div>

        {calls.isError ? (
          <ErrorState title="Couldn't load calls" error={calls.error} onRetry={() => calls.refetch()} />
        ) : (
          <>
            <DataTable
              columns={columns}
              rows={rows}
              rowKey={(c) => c.id}
              loading={calls.isLoading}
              onRowClick={(c) => setOpen(c.id)}
              skeletonRows={8}
              empty={
                filtered ? (
                  <EmptyState icon={History} title="No calls match" helper="Try another status or agent, or clear the number search." />
                ) : (
                  <EmptyState
                    icon={PhoneIncoming}
                    title="No calls yet"
                    helper="When someone rings one of your numbers, the call shows up here a few seconds after it ends. Make a test call from your phone to see it."
                    action={
                      <Button asChild variant="secondary" size="sm">
                        <Link href="/dashboard/numbers">See your numbers</Link>
                      </Button>
                    }
                  />
                )
              }
            />
            <Pagination page={page} pageSize={PAGE_SIZE} total={calls.data?.total ?? 0} onPageChange={setPage} />
          </>
        )}
      </Card>

      <CallDetailDrawer callId={openId} onClose={() => setOpen(null)} />
    </div>
  );
}
