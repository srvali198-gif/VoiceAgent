"use client";

import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarCheck, CalendarClock, Clock, Lock, PhoneIncoming } from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import { Badge, Button, Card, CardBody, CardHeader, DataTable, EmptyState, ErrorState, Pagination, Select, Stat, toast, type BadgeTone, type Column } from "@/components/cw/ui";
import { formatWhen, maskNumber } from "@/components/cw/domain/badges";
import { callbacksApi, type CallbackItem } from "@/lib/api/callbacksApi";
import { useOrgId } from "@/lib/query/hooks";

const STATUS: Record<string, { tone: BadgeTone; label: string }> = {
  scheduled: { tone: "warning", label: "Waiting" },
  in_progress: { tone: "info", label: "Calling" },
  completed: { tone: "success", label: "Done" },
  exhausted: { tone: "danger", label: "Couldn't reach" },
  canceled: { tone: "neutral", label: "Cancelled" },
};
const REASON: Record<string, string> = { customer_requested: "Caller asked", missed_call: "Missed call" };
const PAGE = 20;

/**
 * Callbacks. Data: GET /organizations/{id}/callbacks + callback-stats, POST callbacks/{id}/cancel.
 * The AI dialling the callback is outbound, so it stays blocked; the list is still real.
 */
export default function CallbacksScreen() {
  const orgId = useOrgId();
  const qc = useQueryClient();
  const [status, setStatus] = React.useState("all");
  const [page, setPage] = React.useState(1);
  const list = useQuery({ queryKey: ["callbacks", orgId, status, page], queryFn: () => callbacksApi.list(orgId!, { page, pageSize: PAGE, status }), enabled: !!orgId });
  const stats = useQuery({ queryKey: ["callback-stats", orgId], queryFn: () => callbacksApi.stats(orgId!), enabled: !!orgId });
  const cancel = useMutation({
    mutationFn: (id: string) => callbacksApi.cancel(orgId!, id),
    onSuccess: () => (toast.success("Callback cancelled"), qc.invalidateQueries({ queryKey: ["callbacks", orgId] }), qc.invalidateQueries({ queryKey: ["callback-stats", orgId] })),
    onError: (e: Error) => toast.error(e.message || "Couldn't cancel"),
  });

  const columns: Column<CallbackItem>[] = [
    { key: "p", header: "Call back", cell: (c) => <span className="tabular-nums">{maskNumber(c.destination_phone)}</span> },
    { key: "r", header: "Why", cell: (c) => REASON[c.callback_reason] ?? c.callback_reason.replace(/_/g, " ") },
    { key: "w", header: "When", cell: (c) => <span className="text-cw-muted">{formatWhen(c.requested_time || c.next_attempt_at)}</span> },
    { key: "s", header: "Status", cell: (c) => <Badge tone={STATUS[c.status]?.tone ?? "neutral"}>{STATUS[c.status]?.label ?? c.status}</Badge> },
    { key: "t", header: "Tries", cell: (c) => `${c.attempt_count}/${c.max_attempts}` },
    {
      key: "x",
      header: "",
      cell: (c) =>
        c.status === "scheduled" ? (
          <Button variant="ghost" size="sm" onClick={() => cancel.mutate(c.id)} loading={cancel.isPending && cancel.variables === c.id}>Cancel</Button>
        ) : null,
    },
  ];

  return (
    <div>
      <PageHeader title="Callbacks" helper="People who asked to be called back, and when." badge={<Badge tone="danger"><Lock className="mr-1 h-3 w-3" aria-hidden />AI dialling blocked</Badge>} />

      <div className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat icon={CalendarClock} label="Waiting" value={stats.data?.total_scheduled ?? 0} loading={stats.isLoading} helper="Not called back yet." />
        <Stat icon={Clock} label="Due now" value={stats.data?.pending_due ?? 0} loading={stats.isLoading} helper="Past their time." />
        <Stat icon={CalendarCheck} label="Done" value={stats.data?.total_completed ?? 0} loading={stats.isLoading} helper="Reached." />
        <Stat icon={PhoneIncoming} label="Asked by caller" value={stats.data?.customer_requested ?? 0} loading={stats.isLoading} helper="From a call." />
      </div>

      <Card className="mb-6">
        <CardBody className="flex gap-3 text-sm text-cw-muted">
          <CalendarClock className="mt-0.5 h-4 w-4 shrink-0 text-cw-brand" aria-hidden />
          <p>The agent won&apos;t ring anyone back while outbound calling is off. Your team can call these people from their own phones; calls the agent marks as &quot;Wants a callback&quot; are also in Call History.</p>
        </CardBody>
      </Card>

      <Card>
        <CardHeader
          icon={CalendarClock}
          title="Callback list"
          helper="Newest due first."
          action={
            <div className="w-40">
              <Select value={status} onValueChange={(v) => (setStatus(v), setPage(1))} ariaLabel="Status" options={[{ value: "all", label: "Any status" }, ...Object.entries(STATUS).map(([value, s]) => ({ value, label: s.label }))]} />
            </div>
          }
        />
        {list.isError ? (
          <ErrorState title="Couldn't load callbacks" error={list.error} onRetry={() => list.refetch()} />
        ) : (
          <>
            <DataTable columns={columns} rows={list.data?.items} rowKey={(c) => c.id} loading={list.isLoading} empty={<EmptyState icon={CalendarClock} title="No callbacks" helper="When a caller asks to be called back later, it is saved here with the time they picked." />} />
            <Pagination page={page} pageSize={PAGE} total={list.data?.total ?? 0} onPageChange={setPage} />
          </>
        )}
      </Card>
    </div>
  );
}
