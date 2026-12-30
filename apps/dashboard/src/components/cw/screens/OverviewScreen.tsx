"use client";

import {isLiveCall} from "@/lib/liveCall";
import * as React from "react";
import Link from "next/link";
import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { Bot, Clock, Hash, IndianRupee, PhoneCall, PhoneIncoming, ShieldCheck, Lock } from "lucide-react";
import { CreateAgentWizard } from "@/components/cw/domain/CreateAgentWizard";
import { HireAgentBox, type HirePrefill } from "@/components/cw/domain/HireAgentBox";
import { Badge, Button, Card, CardBody, CardHeader, DataTable, EmptyState, ErrorState, Skeleton, Stat, type Column } from "@/components/cw/ui";
import { AgentStatusBadge, OutcomeBadge, PlanBadge, formatDuration, formatWhen, maskNumber } from "@/components/cw/domain/badges";
import { agentStatus, qk, useAgents, useCalls, useCredits, useNumbers, useOrg, useOutboundStatus, useUsage } from "@/lib/query/hooks";
import type { CallResponse } from "@/types/backend";

function monthRange() {
  const now = new Date();
  const from = new Date(now.getFullYear(), now.getMonth(), 1);
  const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  return { from: iso(from), to: iso(now) };
}

const inr = (n?: number) => `₹${(n ?? 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;

export default function OverviewScreen() {
  const router = useRouter();
  const { orgId, orgName } = useOrg();
  const qc = useQueryClient();
  const [prefill, setPrefill] = React.useState<HirePrefill | null>(null);
  const [modalKey, setModalKey] = React.useState(0);
  const openWizard = (p: HirePrefill) => {
    setModalKey((k) => k + 1);
    setPrefill(p);
  };

  // Sidebar "Hire an agent" lands here with ?hire=1: put the cursor in the box.
  React.useEffect(() => {
    if (new URLSearchParams(window.location.search).get("hire") === "1") {
      document.getElementById("hire-box-text")?.focus();
    }
  }, []);
  const { from, to } = monthRange();
  const usage = useUsage(from, to);
  const outbound = useOutboundStatus();
  const credits = useCredits();
  const agents = useAgents();
  const numbers = useNumbers();
  const calls = useCalls({ page: 1, pageSize: 8 }, { refetchMs: 15_000 });

  const liveAgents = (agents.data ?? []).filter((a) => agentStatus(a) === "published" && a.is_active);
  const visibleAgents = (agents.data ?? []).filter((a) => agentStatus(a) !== "archived");
  const agentName = new Map((agents.data ?? []).map((a) => [a.id, a.name]));
  const onCall = (calls.data?.items ?? []).filter((c) => isLiveCall(c)).length;

  const columns: Column<CallResponse>[] = [
    { key: "when", header: "When", cell: (c) => <span className="text-cw-muted">{formatWhen(c.started_at || c.start_time)}</span> },
    { key: "caller", header: "Caller", cell: (c) => <span className="tabular-nums">{maskNumber(c.caller_number)}</span> },
    { key: "agent", header: "Agent", cell: (c) => c.agent_name || (c.agent_id && agentName.get(c.agent_id)) || <span className="text-cw-subtle">—</span> },
    { key: "dur", header: "Length", cell: (c) => <span className="tabular-nums">{formatDuration(c.duration_seconds)}</span> },
    { key: "out", header: "Outcome", cell: (c) => <OutcomeBadge outcome={c.outcome} status={c.status} /> },
  ];

  return (
    <div>
      <h1 className="sr-only">Overview{orgName ? ` for ${orgName}` : ""}</h1>

      <div className="mb-14 pt-4">
        <HireAgentBox onContinue={openWizard} outboundBlocked={outbound.data ? !outbound.data.outbound_enabled : true} />
      </div>

      <div className="mb-3 flex items-end gap-2">
        <h2 className="text-lg font-semibold text-cw-text">This month</h2>
        <span className="pb-0.5 text-xs text-cw-muted">How your phone agents are doing.</span>
      </div>

      {/* Metrics: usage/summary (this month) + credits/summary */}
      {usage.isError ? (
        <Card className="mb-6">
          <ErrorState title="Couldn't load this month's numbers" error={usage.error} onRetry={() => usage.refetch()} />
        </Card>
      ) : (
        <div className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
          <Stat icon={PhoneIncoming} label="Calls this month" value={usage.data?.total_calls_count ?? 0} loading={usage.isLoading} helper="Every call your agents answered." />
          <Stat icon={Clock} label="Minutes talked" value={Math.round(usage.data?.total_voice_minutes ?? 0)} loading={usage.isLoading} helper="Billed voice minutes." />
          <Stat icon={IndianRupee} label="Spent this month" value={inr(usage.data?.total_cost_inr)} loading={usage.isLoading} helper="Taken from your credits." />
          <Stat
            icon={IndianRupee}
            label="Credits left"
            loading={credits.isLoading}
            value={credits.isError ? "—" : inr(credits.data?.balance_rupees)}
            helper={
              credits.data
                ? credits.data.is_negative
                  ? "Below zero. Top up so calls keep connecting."
                  : `About ${Math.floor(credits.data.minutes_left)} minutes left.`
                : credits.isError
                  ? "Couldn't load credits."
                  : undefined
            }
          />
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        {/* Recent calls */}
        <Card className="lg:col-span-2">
          <CardHeader
            icon={PhoneCall}
            title="Recent calls"
            helper="The latest calls, newest first. Refreshes every 15 seconds."
            badge={onCall > 0 ? <Badge tone="brand" dot>{onCall} on call now</Badge> : undefined}
            action={
              <Button asChild variant="ghost" size="sm">
                <Link href="/dashboard/call-history">See all</Link>
              </Button>
            }
          />
          {calls.isError ? (
            <ErrorState title="Couldn't load calls" error={calls.error} onRetry={() => calls.refetch()} />
          ) : (
            <DataTable
              columns={columns}
              rows={calls.data?.items}
              rowKey={(c) => c.id}
              loading={calls.isLoading}
              onRowClick={(c) => router.push(`/dashboard/call-history?id=${c.id}`)}
              empty={
                <EmptyState
                  icon={PhoneIncoming}
                  title="No calls yet"
                  helper="When someone calls one of your numbers, the call shows up here with what was said and how it ended. Make a test call to your number to see it."
                  action={
                    <Button asChild variant="secondary" size="sm">
                      <Link href="/dashboard/numbers">See your numbers</Link>
                    </Button>
                  }
                />
              }
            />
          )}
        </Card>

        <div className="space-y-4">
          {/* Agents */}
          <Card>
            <CardHeader
              icon={Bot}
              title="Your agents"
              helper="Agents that answer your calls."
              badge={agents.data ? <Badge tone="success">{liveAgents.length} live</Badge> : undefined}
              action={
                <Button asChild variant="ghost" size="sm">
                  <Link href="/dashboard/agents">Manage</Link>
                </Button>
              }
            />
            <CardBody>
              {agents.isLoading ? (
                <div className="space-y-2">
                  <Skeleton className="h-9 w-full" />
                  <Skeleton className="h-9 w-full" />
                </div>
              ) : agents.isError ? (
                <ErrorState title="Couldn't load agents" error={agents.error} onRetry={() => agents.refetch()} className="py-4" />
              ) : visibleAgents.length === 0 ? (
                <EmptyState
                  icon={Bot}
                  title="No agents yet"
                  helper="Use the box at the top: write what your agent should do or pick a template, then press Continue."
                  action={
                    <Button size="sm" onClick={() => document.getElementById("hire-box-text")?.focus()}>
                      Hire an agent
                    </Button>
                  }
                  className="py-4"
                />
              ) : (
                <ul className="divide-y divide-cw-border">
                  {visibleAgents.slice(0, 5).map((a) => (
                    <li key={a.id} className="flex items-center gap-2 py-2">
                      <Link href={`/dashboard/agents?agent=${a.id}`} className="min-w-0 flex-1 truncate text-sm font-medium text-cw-text hover:underline">
                        {a.name}
                      </Link>
                      <PlanBadge plan={(a.config?.custom_settings?.plan as string) || credits.data?.plan} />
                      <AgentStatusBadge status={agentStatus(a)} active={a.is_active} />
                    </li>
                  ))}
                </ul>
              )}
            </CardBody>
          </Card>

          {/* Numbers */}
          <Card>
            <CardHeader
              icon={Hash}
              title="Phone numbers"
              helper="Numbers callers dial, and the agent that answers each."
              action={
                <Button asChild variant="ghost" size="sm">
                  <Link href="/dashboard/numbers">Manage</Link>
                </Button>
              }
            />
            <CardBody>
              {numbers.isLoading ? (
                <Skeleton className="h-9 w-full" />
              ) : numbers.isError ? (
                <ErrorState title="Couldn't load numbers" error={numbers.error} onRetry={() => numbers.refetch()} className="py-4" />
              ) : (numbers.data ?? []).length === 0 ? (
                <EmptyState icon={Hash} title="No numbers yet" helper="Add a phone number and pick which agent answers it." className="py-4" />
              ) : (
                <ul className="divide-y divide-cw-border">
                  {numbers.data!.map((n) => (
                    <li key={n.phone_id} className="flex items-center gap-2 py-2 text-sm">
                      <span className="tabular-nums text-cw-text">{n.number}</span>
                      <span className="min-w-0 flex-1 truncate text-cw-muted">{n.agent_name ?? "No agent"}</span>
                      <PlanBadge plan={n.plan} />
                    </li>
                  ))}
                </ul>
              )}
            </CardBody>
          </Card>

          {/* Always on (protected): only what is actually enforced */}
          <Card>
            <CardHeader icon={ShieldCheck} title="Always on (protected)" helper="Safety settings that can't be switched off here." />
            <CardBody>
              <ul className="space-y-2 text-sm">
                <li className="flex items-center gap-2">
                  <Lock className="h-3.5 w-3.5 text-cw-subtle" aria-hidden />
                  <span className="flex-1">Outbound calling</span>
                  {outbound.isLoading ? (
                    <Skeleton className="h-5 w-16" />
                  ) : outbound.data && !outbound.data.outbound_enabled ? (
                    <Badge tone="success">Blocked</Badge>
                  ) : outbound.data ? (
                    <Badge tone="danger">Check settings</Badge>
                  ) : (
                    <Badge tone="neutral">Unknown</Badge>
                  )}
                </li>
                <li className="flex items-center gap-2">
                  <Lock className="h-3.5 w-3.5 text-cw-subtle" aria-hidden />
                  <span className="flex-1">Credit metering</span>
                  {credits.isLoading ? (
                    <Skeleton className="h-5 w-16" />
                  ) : credits.data?.enforcement_enabled ? (
                    <Badge tone="success">Enforced</Badge>
                  ) : (
                    <Badge tone="warning">Tracking only</Badge>
                  )}
                </li>
                <li className="flex items-center gap-2">
                  <Lock className="h-3.5 w-3.5 text-cw-subtle" aria-hidden />
                  <span className="flex-1">Phone account KYC</span>
                  {outbound.data?.exotel_kyc_status?.toLowerCase() === "verified" ? (
                    <Badge tone="success">Verified</Badge>
                  ) : (
                    <Badge tone="neutral">Coming soon</Badge>
                  )}
                </li>
              </ul>
            </CardBody>
          </Card>
        </div>
      </div>

      <CreateAgentWizard key={modalKey} open={!!prefill} prefill={prefill} onClose={() => setPrefill(null)} />
    </div>
  );
}
